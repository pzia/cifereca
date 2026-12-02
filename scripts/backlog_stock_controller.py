"""Owner-side STOCK controller. No new writer or workflow token authority.

Only immutable, non-triggering #8564 root comments are dispatched.
Each returned run ID is verified and received before any further dispatch.
"""
import argparse
import json
import re
import subprocess
import sys
import time

from . import backlog_compaction as core
from . import backlog_delegation as delegation

REPO = core.REPO
BASE = "repos/" + REPO
WORKFLOW = ".github/workflows/backlog-compaction.yml"
STEP = "Reconcile exact delegated scope (shared writer)"


def gh(*args, payload=None):
    cmd = ["gh", *args]
    try:
        proc = subprocess.run(cmd, input=None if payload is None else
                              json.dumps(payload, ensure_ascii=False),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8", check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise core.Refusal("gh transport unavailable; reconcile any submitted run before retry") from None
    core.require(proc.returncode == 0,
                 "gh request failed; do not retry an uncertain dispatch")
    return proc.stdout


def api(path, payload=None):
    args = ["api", "--hostname", "github.com", "-H", "X-GitHub-Api-Version: 2026-03-10"]
    if payload is not None:
        args += ["--method", "POST", "--input", "-"]
    return core.strict_json(gh(*args, path, payload=payload))


def owner_guard():
    core.require(delegation.owner(api("user")), "gh principal is not pzia")


def main_guard(expected):
    ref = api(BASE + "/git/ref/heads/main")
    core.require(ref.get("ref") == "refs/heads/main"
                 and ref.get("object", {}).get("sha") == expected, "main changed")


def root_comment(number, current):
    core.number(number)
    issue = api(BASE + "/issues/8564")
    core.require(issue.get("number") == 8564 and issue.get("state") == "closed"
                 and "pull_request" not in issue, "invalid root control issue")
    comment = api(BASE + "/issues/comments/" + str(number))
    core.require(comment.get("id") == number and delegation.owner(comment.get("user"))
                 and comment.get("issue_url") == core.API + "/issues/8564"
                 and core.timestamp(comment["created_at"]) == core.timestamp(comment["updated_at"])
                 and type(comment.get("body")) is str, "invalid root comment provenance")
    body = comment["body"]
    mode, normalized = delegation.normalize_command({}, current, body, delegation.ROOT_PREFIX)
    core.require(mode in ("stock-cycle", "stock-purge"), "invalid stock root mode")
    raw = normalized["BACKLOG_STOCK_POLICY" if mode == "stock-cycle" else "BACKLOG_STOCK_REVIEW"]
    request = core.strict_json(raw)
    if mode == "stock-cycle":
        policy, approvals = core.stock_policy(raw)
        campaign = core.sha256(core.encode({"cutoff": policy["cutoff"], "category": policy["category"],
                                          "predecessor": policy.get("predecessor"),
                                          "approvals": [approvals[n] for n in sorted(approvals)]}))
    else:
        core.exact_keys(request, ("action", "number", "generation", "stage_sha", "manifest_sha256",
                                  "main_sha", "reviewed", "reason", "evidence"))
        core.require(request["action"] == "purge" and request["reviewed"] is True
                     and request["main_sha"] == current and core.number(request["number"]) not in
                     core.STOCK_PROTECTED | {8564}, "invalid stock purge root")
        campaign = None
    return {"id": number, "digest": core.sha256(body.encode("utf-8")), "mode": mode,
            "main": current, "request": request, "campaign": campaign}


def dispatch(root):
    owner_guard()
    main_guard(root["main"])
    core.require(root_comment(root["id"], root["main"]) == root, "root command drift")
    result = api(BASE + "/actions/workflows/backlog-compaction.yml/dispatches", {
        "ref": "main", "inputs": {"mode": root["mode"],
                                  "stock_root_comment_id": str(root["id"]),
                                  "stock_root_sha256": root["digest"]}})
    run_id = result.get("workflow_run_id")
    core.require(type(run_id) is int and run_id > 0
                 and result.get("run_url") == core.API + "/actions/runs/" + str(run_id),
                 "dispatch has no exact run receipt; reconcile before retry")
    print("DISPATCH", run_id, "root", root["id"], flush=True)
    return run_id


def receive_log(log, root):
    matches = []
    for line in log.splitlines():
        # gh run view includes job/step metadata before the actual output.
        if STEP not in line:
            continue
        i = line.find('{"')
        if i < 0:
            continue
        try:
            row = core.strict_json(line[i:])
        except (ValueError, core.Refusal):
            continue
        if not isinstance(row, dict) or row.get("root_comment_id") != root["id"]:
            continue
        core.require(row.get("root_sha256") == root["digest"]
                     and row.get("main_sha") == root["main"], "root receipt drift")
        authority = row.get("delegated_authority", {})
        core.require(authority.get("id") == core.OWNER_ID and authority.get("login") == "pzia"
                     and authority.get("mode") == root["mode"], "root receipt authority drift")
        matches.append(row)
    core.require(len(matches) == 1, "missing or ambiguous exact root receipt")
    return matches[0]


def receive(run_id, root):
    deadline = time.monotonic() + 30 * 60
    while True:
        run = api(BASE + "/actions/runs/" + str(run_id))
        core.require(run.get("id") == run_id and run.get("head_sha") == root["main"]
                     and run.get("head_branch") == "main" and run.get("event") == "workflow_dispatch"
                     and run.get("path") == WORKFLOW and run.get("run_attempt") == 1
                     and delegation.owner(run.get("actor"))
                     and delegation.owner(run.get("triggering_actor")), "workflow provenance drift")
        if run.get("status") == "completed":
            core.require(run.get("conclusion") == "success", "writer not successful; no automatic retry")
            break
        core.require(time.monotonic() < deadline, "run receipt timeout; reconcile before retry")
        time.sleep(15)
    jobs = api(BASE + "/actions/runs/" + str(run_id) + "/jobs?per_page=100")
    core.require(type(jobs.get("jobs")) is list and jobs.get("total_count") == len(jobs["jobs"]),
                 "incomplete job inventory")
    found = [j for j in jobs["jobs"] if j.get("name") == "delegated"]
    core.require(len(found) == 1 and found[0].get("conclusion") == "success"
                 and found[0].get("run_id") == run_id, "writer job missing or not successful")
    job = core.number(found[0]["id"])
    return receive_log(gh("run", "view", "-R", "github.com/" + REPO, "--job", str(job), "--log"), root)


def wait_reset(receipt, previous_reset):
    reset = receipt.get("rate_reset_at")
    now = int(time.time())
    core.require(type(reset) is int and now - 60 <= reset <= now + 3660
                 and (previous_reset is None or reset > previous_reset),
                 "unknown, stale or repeated quota reset")
    print("RATE_DEFERRED", reset, flush=True)
    time.sleep(max(15, reset - now + 5))
    return reset


def progress(receipt, root, previous):
    core.require(receipt.get("campaign") == root["campaign"], "campaign receipt drift")
    page = receipt.get("page")
    next_page = receipt.get("next_page")
    approvals = root["request"]["approvals"]
    count = len(approvals)
    if receipt["status"] == "STOCK_DONE" and "results" not in receipt:
        core.require(next_page == count + 1 and previous is None, "invalid terminal replay")
        return
    rows = receipt.get("results")
    core.require(type(rows) is list and len(rows) == 1
                 and type(page) is int and type(next_page) is int
                 and 1 <= page <= count, "invalid lot receipt")
    row = rows[0]
    # The native writer sorts approvals by number.
    approval = sorted(approvals, key=lambda a: a["number"])[page - 1]
    core.require(row.get("number") == approval["number"]
                 and row.get("manifest_sha256") == approval["manifest_sha256"]
                 and type(row.get("applied")) is int and row["applied"] >= 0
                 and type(row.get("pending")) is int and row["pending"] >= 0
                 and row.get("status") in ("UNIT_DONE", "UNIT_PARTIAL")
                 and next_page == page + int(row["status"] == "UNIT_DONE")
                 and (row["status"] != "UNIT_DONE" or row["pending"] == 0)
                 and (receipt["status"] == "STOCK_DONE") == (next_page == count + 1),
                 "lot receipt scope drift")
    core.checked_sha(row["stage_sha"])
    if previous is not None:
        prior = previous["results"][0]
        core.require(page >= previous["next_page"]
                     and (page > previous["page"] or
                          (row["stage_sha"] == prior["stage_sha"]
                           and (row["applied"] > prior["applied"] or
                                (row["applied"] == prior["applied"] and
                                 row["status"] == "UNIT_DONE" and prior["status"] == "UNIT_PARTIAL")))),
                     "no verified progress across runs")


def execute(root):
    previous = None
    last_reset = None
    consecutive_deferrals = 0
    while True:
        receipt = receive(dispatch(root), root)
        status = receipt.get("status")
        if status == "STOCK_RATE_DEFERRED":
            consecutive_deferrals += 1
            core.require(consecutive_deferrals <= 2, "quota unavailable across successive resets")
            last_reset = wait_reset(receipt, last_reset)
            continue
        consecutive_deferrals = 0
        if root["mode"] == "stock-purge":
            core.require(status == "UNIT_PURGED"
                         and receipt.get("number") == root["request"]["number"]
                         and receipt.get("physical_erasure_proven") is False,
                         "invalid purge receipt")
            print(json.dumps(receipt, ensure_ascii=False, sort_keys=True), flush=True)
            return receipt
        core.require(status in ("STOCK_PROGRESS", "STOCK_DONE"), "unexpected campaign receipt")
        progress(receipt, root, previous)
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True), flush=True)
        if status == "STOCK_DONE":
            return receipt
        previous = receipt
        if "continuation_deferred" in receipt:
            last_reset = wait_reset(receipt, last_reset)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", required=True, help="exact current main SHA")
    parser.add_argument("--stock-command", type=int, help="non-triggering root comment ID")
    parser.add_argument("--purge-command", type=int, action="append", default=[],
                        help="individually reviewed purge root ID; repeat for a group")
    args = parser.parse_args(argv)
    try:
        core.checked_sha(args.main)
        core.require(args.stock_command is not None or args.purge_command, "no root command")
        core.require(len(args.purge_command) <= 20
                     and len(set(args.purge_command)) == len(args.purge_command), "invalid purge group")
        owner_guard()
        main_guard(args.main)
        stock = root_comment(args.stock_command, args.main) if args.stock_command is not None else None
        purges = [root_comment(n, args.main) for n in args.purge_command]
        core.require(stock is None or stock["mode"] == "stock-cycle", "invalid stock root")
        core.require(all(p["mode"] == "stock-purge" for p in purges), "invalid purge root group")
        numbers = [p["request"]["number"] for p in purges]
        core.require(len(set(numbers)) == len(numbers), "duplicate purge number")
        if stock is not None:
            admitted = {a["number"]: a["manifest_sha256"] for a in stock["request"]["approvals"]}
            core.require(all(admitted.get(p["request"]["number"]) == p["request"]["manifest_sha256"]
                             for p in purges), "purge review outside stock root")
            execute(stock)
        for purge in purges:
            execute(purge)
        return 0
    except (core.Refusal, KeyError, TypeError, ValueError, UnicodeError, OSError) as exc:
        # Never echo arbitrary response or comment content.
        print("REFUSED: " + (str(exc) if isinstance(exc, core.Refusal)
                             else "malformed controller input or response"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
