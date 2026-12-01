"""Finite historical-stock preview on targeted main push or catch-up cron."""
import os
import re
import tempfile

from scripts import backlog_compaction as core


CAMPAIGN = "diagnostics-20261013-v1"
COHORT = (
    (1010, "2026-10-13T03:15:05Z",
     "0dac1d259e665eac2dcd2d0543eb40e3bdc649960ca7ada03ee8fe3f0338e8da"),
    (1012, "2026-10-13T03:06:09Z",
     "6d91de6d5a03096158363e546aedf8b82ad8f0295491750c824e4758d9eb6818"),
)
# Two snapshots per preview; three scans per snapshot, each with two issue
# reads and at most MAX_PAGES comment pages. Reserve both main guards too.
# A category drift can require the full scan, so do not budget from the
# expected (small) comment count.
PREVIEW_REST_COST = 2 * 3 * (2 + core.MAX_PAGES) + 2
PREFIX = "refs/heads/staging/backlog/stock-preview-v1-"
SWITCHES = ("BACKLOG_STOCK_ENABLED", "BACKLOG_STOCK_PURGE_ENABLED",
            "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED")


def candidate(n):
    core.require(type(n) is int, "invalid preview number")
    for item in COHORT:
        if item[0] == n:
            return item
    raise core.Refusal("outside preview cohort")


def receipt_ref(n):
    return PREFIX + str(candidate(n)[0])


def validate_receipt(receipt, n):
    _, generation, reconstruction = candidate(n)
    core.exact_keys(receipt, ("version", "repository", "campaign", "source_sha",
                              "run_id", "matches_reconstruction", "preview"))
    core.require(type(receipt["version"]) is int and receipt["version"] == 1
                 and receipt["repository"] == core.REPO
                 and receipt["campaign"] == CAMPAIGN, "invalid preview receipt identity")
    core.checked_sha(receipt["source_sha"])
    core.require(type(receipt["run_id"]) is str
                 and bool(re.fullmatch(r"[1-9]\d*", receipt["run_id"])),
                 "invalid preview run")
    p = receipt["preview"]
    core.exact_keys(p, ("status", "number", "manifest_sha256", "before", "after",
                        "pending", "applied", "stage_bytes", "destruction_enabled",
                        "authorization_verified", "stock_cutoff", "stock_category",
                        "generation"))
    core.require(p["status"] == "UNIT_READ_ONLY_PREVIEW"
                 and type(p["number"]) is int and p["number"] == n
                 and p["generation"] == generation
                 and p["stock_cutoff"] == core.STOCK_CUTOFF
                 and p["stock_category"] == "diffuse"
                 and p["destruction_enabled"] is False
                 and p["authorization_verified"] is False, "invalid preview scope")
    digest = p["manifest_sha256"]
    core.require(type(digest) is str and bool(re.fullmatch(r"[0-9a-f]{64}", digest)),
                 "invalid preview digest")
    core.require(receipt["matches_reconstruction"] is (digest == reconstruction),
                 "invalid preview comparison")
    core.require(type(p["pending"]) is int and 0 < p["pending"] <= 50
                 and type(p["applied"]) is int and p["applied"] == 0
                 and type(p["stage_bytes"]) is int
                 and 0 < p["stage_bytes"] <= core.STAGE_LIMIT, "invalid preview counts")
    for metrics in (p["before"], p["after"]):
        core.exact_keys(metrics, ("bytes", "characters", "tokens_estimated"))
        core.require(all(type(v) is int and v >= 0 for v in metrics.values())
                     and metrics["characters"] <= metrics["bytes"] <= core.STAGE_LIMIT
                     and metrics["tokens_estimated"] == (metrics["bytes"] + 3) // 4,
                     "invalid preview metrics")
    core.require(all(p["before"][k] - p["after"][k] > 560
                     for k in ("bytes", "characters")), "no preview gain")
    return receipt


class ReceiptStore:
    """Fixed refs only; creation lease, no update/delete and no raw issue text."""

    def __init__(self, stage):
        self.stage = stage

    def remote_head(self, n):
        ref = receipt_ref(n)
        lines = self.stage.run("ls-remote", "--refs", self.stage.remote, ref).splitlines()
        if not lines:
            return None
        core.require(len(lines) == 1, "ambiguous preview receipt")
        fields = lines[0].decode("ascii").split("\t")
        core.require(len(fields) == 2 and fields[1] == ref, "wrong preview ref")
        return core.checked_sha(fields[0])

    def read(self, n):
        commit = self.remote_head(n)
        if commit is None:
            return None
        self.stage.run("fetch", "--no-tags", self.stage.remote, receipt_ref(n))
        core.require(self.stage.run("rev-parse", "FETCH_HEAD").decode().strip() == commit
                     and self.remote_head(n) == commit, "preview receipt ref drift")
        raw = self.stage.read_commit(commit)
        core.require(len(raw) <= 8192, "preview receipt too large")
        receipt = validate_receipt(core.strict_json(raw), n)
        core.require(core.encode(receipt) == raw, "noncanonical preview receipt")
        return receipt

    def publish(self, n, receipt):
        raw = core.encode(validate_receipt(receipt, n))
        core.require(len(raw) <= 8192, "preview receipt too large")
        ref = receipt_ref(n)
        core.require(self.remote_head(n) is None, "preview receipt already exists")
        commit = self.stage.make_commit(raw)
        self.stage.run("push", "--force-with-lease=" + ref + ":",
                       self.stage.remote, commit + ":" + ref)
        core.require(self.read(n) == receipt, "preview receipt verification failed")


def context(env, current):
    core.checked_sha(current)
    core.require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": current,
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
    }.items()), "invalid stock preview context")
    core.require(env.get("GITHUB_EVENT_NAME") in ("push", "schedule"),
                 "invalid stock preview event")
    core.require(all(env.get(k) != "true" for k in SWITCHES), "conflicting mutation switch")
    run_id = env.get("GITHUB_RUN_ID", "")
    core.require(bool(re.fullmatch(r"[1-9]\d*", run_id)), "invalid preview run")
    return run_id


def cycle(api, stage, store, current, run_id, *,
          exclusions=core.stock_exclusions, preview=core.unit_preview):
    # Existing immutable receipts are the cursor. A hole is a refusal, not a rescan.
    received = [store.read(n) for n, _, _ in COHORT]
    pending = [i for i, receipt in enumerate(received) if receipt is None]
    count = len(COHORT) - len(pending)
    result = {"status": "STOCK_PREVIEW_PROGRESS" if pending else "STOCK_PREVIEW_DONE",
              "campaign": CAMPAIGN, "received": count, "new": 0}
    if not pending:
        return result
    core.require(all(r is None for r in received[pending[0]:]), "preview receipt cursor hole")

    def main_guard():
        ref = api.get("/git/ref/heads/main")
        core.require(ref.get("ref") == "refs/heads/main"
                     and ref.get("object", {}).get("sha") == current, "preview main drift")

    # Read the protected inventory once per read-only batch, then account for
    # its actual REST cost. No new observation starts without full reserve.
    if api.remaining < PREVIEW_REST_COST:
        return result
    excluded = exclusions(api, stage)
    new = []
    for index in pending:
        if api.remaining < PREVIEW_REST_COST:
            break
        main_guard()
        n, _, reconstruction = COHORT[index]
        p = preview(api, n, excluded, stock=(core.STOCK_CUTOFF, "diffuse"))
        receipt = {"version": 1, "repository": core.REPO, "campaign": CAMPAIGN,
                   "source_sha": current, "run_id": run_id, "preview": p,
                   "matches_reconstruction": p["manifest_sha256"] == reconstruction}
        validate_receipt(receipt, n)
        main_guard()
        # Persist every candidate before moving on. Any refusal/timeout leaves
        # the previous immutable receipts usable by the next passage.
        store.publish(n, receipt)
        new.append(receipt)
    count += len(new)
    return {"status": "STOCK_PREVIEW_DONE" if count == len(COHORT)
            else "STOCK_PREVIEW_PROGRESS", "campaign": CAMPAIGN,
            "received": count, "new": len(new),
            **({"receipts": new} if new else {})}


def main():
    current = core.head()
    run_id = context(os.environ, current)
    token = os.environ.get("GITHUB_TOKEN", "")
    api = core.ReadOnlyAPI(token)
    with tempfile.TemporaryDirectory(prefix="backlog-stock-preview-") as directory:
        stage = core.GitStage(directory, token)
        result = cycle(api, stage, ReceiptStore(stage), current, run_id)
    print(core.encode(result).decode("utf-8"))


if __name__ == "__main__":
    try:
        main()
    except core.Refusal as exc:
        raise SystemExit(str(exc)) from None
