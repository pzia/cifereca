"""Shared delegated authority for #8564; no alternate corpus writer.

The trusted main workflow supplies the permanent policy from a repository
setting, not from a request. Agents operate under authenticated pzia authority.
STOCK cycle and reviewed purges require explicit permanent authority and their runtime switches.
"""
import json
import os
import re
import sys
import tempfile
import time

from . import backlog_compaction as core


DELEGATED_REQUESTS_ENABLED = True
DELEGATED_PURGES_ENABLED = True
MODES = frozenset(("flow-purge", "stock-cycle", "stock-purge"))
READ_ONLY_MODES = frozenset(("probe", "unit-preview", "reference-inventory"))
PREVIEW_NUMBER = 8542
POLICY_KEY = "BACKLOG_DELEGATED_AUTHORITY"
CONTROL_ISSUE = 8564
COMMAND_PREFIX = "BACKLOG-DELEGATED v1\n"
# Stored authorization only: the issue_comment job does not match this prefix.
ROOT_PREFIX = "BACKLOG-DELEGATED-ROOT v1\n"
# Each lot retains the common 300-request safety envelope. At most three
# independently revalidated lots may run in a single delegated job.
STOCK_JOB_MAX_LOTS = 3
STOCK_JOB_CONTINUE_SECONDS = 12 * 60
STOCK_RATE_RESERVE = 20


def owner(user):
    return type(user) is dict and user.get("login") == "pzia" and user.get("id") == core.OWNER_ID


def trusted_context(env, current):
    core.checked_sha(current)
    core.require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": current,
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
    }.items()), "invalid delegated workflow context")
    core.require(env.get("GITHUB_EVENT_NAME") in ("workflow_dispatch", "issue_comment"),
                 "invalid delegated workflow context")
    core.require(env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == "pzia"
                 and env.get("GITHUB_ACTOR_ID") == str(core.OWNER_ID),
                 "unauthenticated delegated principal")


def authorize(env, current, mode, *, scheduled=None):
    """Authenticate pzia and separately enforce the permanent delegation."""
    core.require(DELEGATED_REQUESTS_ENABLED, "delegated requests not activated")
    core.require(mode in MODES, "invalid delegated mode")
    core.require(mode == "stock-cycle" or DELEGATED_PURGES_ENABLED, "delegated purges not activated")
    if scheduled is None:
        trusted_context(env, current)
    else:
        from . import backlog_nightly as nightly
        nightly.authorize_command(env, current, mode, scheduled)
    core.require(env.get("BACKLOG_FLOW_V1_8542_ENABLED") != "true", "conflicting named V1 admission")
    raw = env.get(POLICY_KEY, "")
    core.require(type(raw) is str and 0 < len(raw.encode("utf-8")) <= 4096,
                 "missing or oversized delegated authority")
    policy = core.strict_json(raw)
    keys = ("version", "repository", "principal", "modes")
    core.exact_keys(policy, keys + ("stock_limits",) if "stock_limits" in policy else keys)
    core.require(type(policy["version"]) is int and policy["version"] == 1
                 and policy["repository"] == core.REPO, "invalid delegated policy identity")
    principal = policy["principal"]
    core.exact_keys(principal, ("login", "id"))
    actor_id = core.number(principal["id"])
    login = principal["login"]
    core.require(login == "pzia" and actor_id == core.OWNER_ID, "invalid delegated principal")
    modes = policy["modes"]
    core.require(type(modes) is list and 0 < len(modes) <= len(MODES)
                 and all(type(m) is str and m in MODES for m in modes)
                 and len(set(modes)) == len(modes) and mode in modes,
                 "delegated mode not authorized")
    authority = {"login": login, "id": actor_id, "mode": mode}
    if mode.startswith("stock-"):
        limits = policy.get("stock_limits")
        core.require(type(limits) is dict, "missing delegated stock limits")
        core.exact_keys(limits, ("max_issues", "categories", "cutoff"))
        categories = limits["categories"]
        core.require(type(limits["max_issues"]) is int and 1 <= limits["max_issues"] <= 100
                     and type(categories) is list and 0 < len(categories) <= len(core.STOCK_CATEGORIES)
                     and all(type(x) is str and x in core.STOCK_CATEGORIES for x in categories)
                     and len(set(categories)) == len(categories)
                     and core.timestamp(limits["cutoff"]) <= core.timestamp(core.STOCK_CUTOFF),
                     "invalid delegated stock limits")
        authority["stock_limits"] = limits
    return authority


def comment_request(env, current):
    """Parse only the authentic Actions creation event, never shell arguments."""
    trusted_context(env, current)
    core.require(env.get("GITHUB_EVENT_NAME") == "issue_comment", "invalid comment event")
    with open(env.get("GITHUB_EVENT_PATH", ""), "rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    core.require(len(raw) <= 1024 * 1024, "oversized comment event")
    event = core.strict_json(raw)
    issue, comment = event["issue"], event["comment"]
    core.require(event["action"] == "created" and event["repository"]["full_name"] == core.REPO
                 and issue["number"] == CONTROL_ISSUE and issue["state"] == "closed"
                 and "pull_request" not in issue and owner(event["sender"])
                 and owner(comment["user"]), "invalid delegated comment provenance")
    core.number(comment["id"])
    core.require(comment["issue_url"] == core.API + "/issues/" + str(CONTROL_ISSUE)
                 and core.timestamp(comment["created_at"]) == core.timestamp(comment["updated_at"]),
                 "invalid delegated comment identity")
    mode, normalized = normalize_command(env, current, comment["body"], COMMAND_PREFIX)
    return mode, normalized, comment


def normalize_command(env, current, body, prefix):
    core.require(type(body) is str and len(body.encode("utf-8")) <= 65536
                 and body.startswith(prefix), "invalid delegated comment body")
    command = core.strict_json(body[len(prefix):])
    core.exact_keys(command, ("mode", "main_sha", "request"))
    mode = command["mode"]
    core.require(type(mode) is str and mode in MODES | READ_ONLY_MODES
                 and command["main_sha"] == current and type(command["request"]) is dict,
                 "invalid delegated comment scope")
    normalized = dict(env)
    if mode == "probe":
        core.require(command["request"] == {}, "probe request must be empty")
    elif mode in ("unit-preview", "reference-inventory"):
        core.exact_keys(command["request"], ("number",))
        core.require(core.number(command["request"]["number"]) == PREVIEW_NUMBER,
                     "outside named preview scope")
    else:
        key = {"flow-purge": "BACKLOG_FLOW_REVIEW", "stock-cycle": "BACKLOG_STOCK_POLICY",
               "stock-purge": "BACKLOG_STOCK_REVIEW"}[mode]
        normalized[key] = core.encode(command["request"]).decode("utf-8")
    return mode, normalized


def dispatch_root_request(env, current, mode, api):
    """Owner dispatch bound to a non-triggering, immutable control comment."""
    trusted_context(env, current)
    core.require(env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
                 and mode in ("stock-cycle", "stock-purge"), "invalid stock root dispatch")
    root_id = env.get("STOCK_ROOT_COMMENT_ID", "")
    digest = env.get("STOCK_ROOT_SHA256", "")
    core.require(type(root_id) is str and re.fullmatch(r"[1-9][0-9]{0,18}", root_id)
                 and type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest)
                 and not env.get("BACKLOG_STOCK_POLICY") and not env.get("BACKLOG_STOCK_REVIEW"),
                 "invalid stock root selector")
    root_id = core.number(int(root_id))
    core.main_guard(api, current)
    issue = api.get("/issues/" + str(CONTROL_ISSUE))
    core.require(issue.get("number") == CONTROL_ISSUE and issue.get("state") == "closed"
                 and "pull_request" not in issue, "invalid stock root control issue")
    for page in range(1, core.MAX_PAGES + 1):
        rows = api.get("/issues/%d/comments?per_page=100&page=%d" % (CONTROL_ISSUE, page))
        core.require(type(rows) is list and len(rows) <= 100, "invalid stock root comment page")
        found = [row for row in rows if row.get("id") == root_id]
        if found:
            core.require(len(found) == 1, "duplicate stock root comment")
            comment = found[0]
            core.require(owner(comment.get("user"))
                         and comment.get("issue_url") == core.API + "/issues/" + str(CONTROL_ISSUE)
                         and core.timestamp(comment["created_at"]) == core.timestamp(comment["updated_at"])
                         and type(comment.get("body")) is str
                         and core.sha256(comment["body"].encode("utf-8")) == digest,
                         "stock root provenance or digest drift")
            selected, normalized = normalize_command(env, current, comment["body"], ROOT_PREFIX)
            core.require(selected == mode, "stock root mode mismatch")
            core.main_guard(api, current)
            return normalized, comment
        if len(rows) < 100:
            break
    raise core.Refusal("stock root comment missing")


def verify_comment(api, expected):
    """Reread by exact ID within the existing bounded read-only API."""
    for page in range(1, core.MAX_PAGES + 1):
        rows = api.get("/issues/%d/comments?per_page=100&page=%d" % (CONTROL_ISSUE, page))
        core.require(type(rows) is list and len(rows) <= 100, "invalid comment page")
        matches = [row for row in rows if row.get("id") == expected["id"]]
        if matches:
            core.require(len(matches) == 1 and owner(matches[0].get("user"))
                         and all(matches[0].get(k) == expected[k] for k in
                                 ("body", "issue_url", "created_at", "updated_at")),
                         "delegated comment drift")
            return
        if len(rows) < 100:
            break
    raise core.Refusal("delegated comment missing")


def probe(api, current, comment):
    core.main_guard(api, current)
    verify_comment(api, comment)
    return {"status": "DELEGATION_CHANNEL_VERIFIED", "comment_id": comment["id"],
            "main_sha": current, "destruction_enabled": False}


def named_preview(api, stage, current, comment):
    """Same native preview and legacy exclusions as the manual audit job."""
    core.main_guard(api, current)
    verify_comment(api, comment)
    excluded = core.unit_legacy_exclusions(api, stage)
    result = core.unit_preview(api, PREVIEW_NUMBER, excluded)
    core.require(result["status"] == "UNIT_READ_ONLY_PREVIEW"
                 and result["number"] == PREVIEW_NUMBER
                 and result["destruction_enabled"] is False
                 and result["authorization_verified"] is False,
                 "unexpected named preview receipt")
    verify_comment(api, comment)
    core.main_guard(api, current)
    return {**result, "comment_id": comment["id"], "main_sha": current}


def named_reference_inventory(api, current, comment):
    """Reuse the exact writer scanner, but never construct a writer or Git stage."""
    core.main_guard(api, current)
    verify_comment(api, comment)
    public_repository(api)
    result = core.active_reference_inventory(api, PREVIEW_NUMBER, reserve=2)
    verify_comment(api, comment)
    core.main_guard(api, current)
    return {**result, "status": "ACTIVE_REFERENCE_INVENTORY", "number": PREVIEW_NUMBER,
            "main_sha": current, "comment_id": comment["id"],
            "authorization_verified": False, "destruction_enabled": False}


def flow_purge_request(env, current, *, scheduled=None):
    """Validate authority and request envelope before constructing remote ports."""
    authority = authorize(env, current, "flow-purge", scheduled=scheduled)
    core.require(env.get("BACKLOG_FLOW_PURGE_ENABLED") == "true"
                 and all(env.get(k) != "true" for k in (
                     "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED")),
                 "flow purge switch closed or conflicting")
    raw = env.get("BACKLOG_FLOW_REVIEW", "")
    core.require(type(raw) is str and 0 < len(raw.encode("utf-8")) <= 65536,
                 "invalid flow review size")
    review = core.strict_json(raw)
    keys = ("action", "number", "generation", "stage_sha",
            "manifest_sha256", "main_sha", "reviewed", "reason", "evidence")
    reviewed_refs = isinstance(review, dict) and "reference_review" in review
    core.exact_keys(review, keys + ("reference_review",) if reviewed_refs else keys)
    if reviewed_refs:
        refs = review["reference_review"]
        core.exact_keys(refs, ("main_sha", "reviewed", "references", "evidence"))
        core.require(refs["main_sha"] == review["main_sha"]
                     and refs["reviewed"] is True
                     and type(refs["references"]) is list and bool(refs["references"])
                     and refs["evidence"] == review["evidence"],
                     "invalid flow reference review binding")
    n = core.number(review["number"])
    core.require(n not in core.STOCK_PROTECTED and n not in core.UNIT_EXCLUDED
                 and n != CONTROL_ISSUE
                 and core.timestamp(review["generation"]) > core.timestamp(core.STOCK_CUTOFF)
                 and review["action"] == "purge" and review["reviewed"] is True
                 , "outside delegated flow review scope")
    core.checked_sha(review["main_sha"])
    return authority, review


def public_repository(api):
    repository = api.get("")
    core.require(repository.get("full_name") == core.REPO
                 and repository.get("private") is False
                 and repository.get("visibility") == "public",
                 "flow public repository not attested")


def run_flow_purge(env, current, *, api, stage, scheduled=None):
    """Delegate exactly one reviewed FLUX generation to the existing unit_purge."""
    authority, review = flow_purge_request(env, current, scheduled=scheduled)
    core.require(isinstance(api, core.WriteAPI), "flow purge writer port required")
    core.main_guard(api, current)
    public_repository(api)
    excluded = set(core.stock_exclusions(api, stage)) | {CONTROL_ISSUE}
    core.require(review["number"] not in excluded, "protected issue")
    reserve = 6 * (2 + core.MAX_PAGES)
    if "reference_review" in review:
        # Keep the original request intact for authenticated START binding.
        refs = review["reference_review"]
        # Revalidate the original evidence and source hashes on current main.
        # Only the observation binding is refreshed; the journal keeps the
        # exact original request. unit_purge refuses a prior-main request
        # without its matching authenticated START (or terminal receipt).
        core.active_reference_guard(api, review["number"], reserve=reserve,
                                    review={**refs, "main_sha": current}, current=current)
        base_review = {k: v for k, v in review.items() if k != "reference_review"}
        result = core.unit_purge(api, stage, base_review, current, core.STOCK_PROTECTED | excluded,
                                 reference_review=refs)
    else:
        core.active_reference_guard(api, review["number"], reserve=reserve)
        result = core.unit_purge(api, stage, review, current, core.STOCK_PROTECTED | excluded)
    core.require(result["status"] == "UNIT_PURGED"
                 and result["number"] == review["number"], "unexpected flow purge receipt")
    return {**result, "delegated_authority": authority}


def stock_request(env, current, mode, *, scheduled=None):
    authority = authorize(env, current, mode, scheduled=scheduled)
    core.require(mode in ("stock-cycle", "stock-purge"), "invalid stock mode")
    writing = mode == "stock-cycle"
    core.require((core.STOCK_WRITES_ENABLED if writing else core.STOCK_PURGE_ENABLED)
                 and env.get("BACKLOG_STOCK_ENABLED" if writing else "BACKLOG_STOCK_PURGE_ENABLED") == "true"
                 and all(env.get(k) != "true" for k in (
                     "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED")), "stock switch closed or conflicting")
    raw = env.get("BACKLOG_STOCK_POLICY" if writing else "BACKLOG_STOCK_REVIEW", "")
    core.require(type(raw) is str and 0 < len(raw.encode("utf-8")) <= 65536,
                 "invalid delegated stock request size")
    limits = authority["stock_limits"]
    if writing:
        policy, approvals = core.stock_policy(raw)
        core.require(len(approvals) <= limits["max_issues"]
                     and CONTROL_ISSUE not in approvals
                     and policy["category"] in limits["categories"]
                     and core.timestamp(policy["cutoff"]) <= core.timestamp(limits["cutoff"]),
                     "outside delegated stock limits")
        return authority, (policy, approvals)
    review = core.strict_json(raw)
    core.exact_keys(review, ("action", "number", "generation", "stage_sha",
                             "manifest_sha256", "main_sha", "reviewed", "reason", "evidence"))
    core.require(core.number(review["number"]) not in core.STOCK_PROTECTED
                 and review["number"] not in core.UNIT_EXCLUDED
                 and review["number"] != CONTROL_ISSUE
                 and core.timestamp(review["generation"]) <= core.timestamp(limits["cutoff"])
                 and review["action"] == "purge" and review["reviewed"] is True
                 , "outside delegated stock review scope")
    core.checked_sha(review["main_sha"])
    return authority, review


def run_stock(env, current, mode, *, api, stage, scheduled=None):
    authority, request = stock_request(env, current, mode, scheduled=scheduled)
    core.require(isinstance(api, core.WriteAPI), "stock writer port required")
    core.main_guard(api, current)
    public_repository(api)
    excluded = set(core.stock_exclusions(api, stage)) | {CONTROL_ISSUE}
    if mode == "stock-cycle":
        policy, approvals = request
        result = core.unit_cycle(api, stage, approvals, excluded,
                                 stock=(policy["cutoff"], policy["category"], policy.get("predecessor")),
                                 current=current)
    else:
        result = core.stock_purge(api, stage, request, current, excluded)
    return {**result, "delegated_authority": authority}


def quota_deferral(api, authority):
    """A read-only receipt permits waiting for the real GitHub reset, not retrying writes."""
    available = api.rate_remaining
    core.require(type(available) is int and available >= 0, "stock rate budget unknown")
    if available >= api.remaining + STOCK_RATE_RESERVE:
        return None
    reset = api.rate_reset_at
    now = int(time.time())
    core.require(type(reset) is int and now - 60 <= reset <= now + 3660,
                 "stock rate reset unknown or implausible")
    return {"status": "STOCK_RATE_DEFERRED", "rate_reset_at": reset,
            "delegated_authority": authority}


def run_stock_campaign(env, current, *, token, stage, comment=None, rooted=False):
    """Continue the exact authenticated campaign within one bounded job.

    A fresh bounded API port per lot preserves the shared writer's reserve.
    No retry on refusal, no new authority, no automatic purge. The cursor
    remains the only durable continuation state; each lot repeats every guard.
    """
    authority, _ = stock_request(env, current, "stock-cycle")
    deadline = time.monotonic() + STOCK_JOB_CONTINUE_SECONDS
    previous = None
    for _ in range(STOCK_JOB_MAX_LOTS):
        api = core.WriteAPI(token)
        core.main_guard(api, current)
        if comment is not None:
            verify_comment(api, comment)
        # GITHUB_TOKEN's rate limit is repository-wide, not per API object.
        # Never begin another mutation lot on an unknown/insufficient quota.
        available = api.rate_remaining
        if rooted:
            deferred = quota_deferral(api, authority)
            if deferred is not None:
                if previous is None:
                    return deferred
                return {**previous, "continuation_deferred": "stock rate budget insufficient",
                        "rate_reset_at": deferred["rate_reset_at"]}
        elif type(available) is not int or available < api.remaining + STOCK_RATE_RESERVE:
            core.require(previous is not None, "stock rate budget insufficient or unknown")
            return {**previous, "continuation_deferred": "stock rate budget insufficient or unknown"}
        result = run_stock(env, current, "stock-cycle", api=api, stage=stage)
        status = result["status"]
        core.require(status in ("STOCK_PROGRESS", "STOCK_DONE"),
                     "unexpected stock campaign receipt")
        if previous is not None:
            core.require(result["campaign"] == previous["campaign"],
                         "stock campaign receipt drift")
        if status == "STOCK_DONE" and "results" not in result:
            core.require(previous is None, "unexpected stock terminal replay")
            return result
        rows = result["results"]
        core.require(type(rows) is list and len(rows) == 1, "invalid stock lot receipt")
        row = rows[0]
        core.require(type(row["applied"]) is int and type(row["pending"]) is int
                     and row["applied"] >= 0 and row["pending"] >= 0
                     and row["status"] in ("UNIT_PARTIAL", "UNIT_DONE"),
                     "invalid stock lot receipt")
        if previous is not None:
            prior = previous["results"][0]
            core.require(result["page"] == previous["next_page"]
                         and (result["page"] != previous["page"] or
                              (row["number"] == prior["number"]
                               and row["stage_sha"] == prior["stage_sha"]
                               and row["manifest_sha256"] == prior["manifest_sha256"]
                               and (row["applied"] > prior["applied"] or
                                    (prior["status"] == "UNIT_PARTIAL" and row["status"] == "UNIT_DONE")))),
                         "stock continuation made no verified progress")
        if status == "STOCK_DONE":
            core.require(row["status"] == "UNIT_DONE" and row["pending"] == 0,
                         "stock terminal lot incomplete")
            return result
        if _ + 1 == STOCK_JOB_MAX_LOTS or time.monotonic() >= deadline:
            return result
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
        previous = result


def main():
    try:
        core.require(len(sys.argv) == 2, "invalid delegated mode")
        mode = sys.argv[1]
        current = core.head()
        env = os.environ
        comment = None
        rooted = False
        if env.get("GITHUB_EVENT_NAME") == "issue_comment":
            mode, env, comment = comment_request(env, current)
            selector = sys.argv[1]
            core.require((mode in READ_ONLY_MODES and
                          (selector == "read-only" or selector == mode == "probe"))
                         or (mode in MODES and selector not in READ_ONLY_MODES | {"read-only"}),
                         "delegated job mode mismatch")
        elif env.get("STOCK_ROOT_COMMENT_ID") or env.get("STOCK_ROOT_SHA256"):
            core.require(mode in ("stock-cycle", "stock-purge"), "invalid stock root mode")
            env, comment = dispatch_root_request(
                env, current, mode, core.ReadOnlyAPI(env.get("GITHUB_TOKEN", "")))
            rooted = True
        if mode == "probe":
            core.require(comment is not None, "probe requires comment event")
            result = probe(core.ReadOnlyAPI(env.get("GITHUB_TOKEN", "")), current, comment)
        elif mode == "reference-inventory":
            core.require(comment is not None, "inventory requires comment event")
            result = named_reference_inventory(core.ReadOnlyAPI(env.get("GITHUB_TOKEN", "")), current, comment)
        elif mode == "unit-preview":
            core.require(comment is not None, "preview requires comment event")
            token = env.get("GITHUB_TOKEN", "")
            with tempfile.TemporaryDirectory(prefix="backlog-delegated-preview-") as directory:
                result = named_preview(core.ReadOnlyAPI(token), core.GitStage(directory, token),
                                       current, comment)
        else:
            core.require(mode in MODES, "invalid delegated mode")
            if mode == "flow-purge":
                flow_purge_request(env, current)
            else:
                stock_request(env, current, mode)
            token = env.get("GITHUB_TOKEN", "")
            with tempfile.TemporaryDirectory(prefix="backlog-delegated-") as directory:
                if mode == "stock-cycle":
                    stage = core.GitStage(directory, token)
                    result = run_stock_campaign(env, current, token=token, stage=stage,
                                                comment=comment, rooted=rooted)
                else:
                    api = core.WriteAPI(token)
                    if comment is not None:
                        core.main_guard(api, current)
                        verify_comment(api, comment)
                    stage = core.GitStage(directory, token)
                    deferred = None
                    if rooted:
                        authority, _ = stock_request(env, current, mode)
                        deferred = quota_deferral(api, authority)
                    result = (deferred if deferred is not None else
                              run_flow_purge(env, current, api=api, stage=stage)
                              if mode == "flow-purge" else run_stock(env, current, mode, api=api, stage=stage))
        if rooted:
            result = {**result, "root_comment_id": comment["id"],
                      "root_sha256": env["STOCK_ROOT_SHA256"], "main_sha": current}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except core.Refusal as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError, RecursionError, OSError):
        print("REFUSED: malformed delegated request or response", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
