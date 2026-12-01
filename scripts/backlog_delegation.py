"""Shared delegated authority for #8564; no alternate corpus writer.

The trusted main workflow must supply the authority from a repository setting
(not a request input). A distinct GitHub principal is required. The pzia login
and owner ID never constitute delegated authority. Runtime remains closed.
"""
import json
import os
import sys
import tempfile

from . import backlog_compaction as core


DELEGATED_REQUESTS_ENABLED = False
MODES = frozenset(("flow-purge", "stock-cycle", "stock-purge"))
POLICY_KEY = "BACKLOG_DELEGATED_AUTHORITY"


def authorize(env, current, mode):
    """Authenticate an explicitly configured delegate on the first main dispatch."""
    core.require(DELEGATED_REQUESTS_ENABLED, "delegated requests not activated")
    core.require(mode in MODES, "invalid delegated mode")
    core.checked_sha(current)
    core.require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": current,
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
    }.items()), "invalid delegated workflow context")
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
    core.require(type(login) is str and 0 < len(login) <= 64
                 and login == login.strip() and login.casefold() != "pzia"
                 and actor_id != core.OWNER_ID, "owner is not a delegated principal")
    modes = policy["modes"]
    core.require(type(modes) is list and 0 < len(modes) <= len(MODES)
                 and all(type(m) is str and m in MODES for m in modes)
                 and len(set(modes)) == len(modes) and mode in modes,
                 "delegated mode not authorized")
    core.require(env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == login
                 and env.get("GITHUB_ACTOR_ID") == str(actor_id),
                 "unauthenticated delegated principal")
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


def flow_purge_request(env, current):
    """Validate authority and request envelope before constructing remote ports."""
    authority = authorize(env, current, "flow-purge")
    core.require(env.get("BACKLOG_FLOW_PURGE_ENABLED") == "true"
                 and all(env.get(k) != "true" for k in (
                     "BACKLOG_STOCK_ENABLED", "BACKLOG_STOCK_PURGE_ENABLED",
                     "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED")),
                 "flow purge switch closed or conflicting")
    raw = env.get("BACKLOG_FLOW_REVIEW", "")
    core.require(type(raw) is str and 0 < len(raw.encode("utf-8")) <= 65536,
                 "invalid flow review size")
    review = core.strict_json(raw)
    core.exact_keys(review, ("action", "number", "generation", "stage_sha",
                             "manifest_sha256", "main_sha", "reviewed", "reason", "evidence"))
    n = core.number(review["number"])
    core.require(n not in core.STOCK_PROTECTED and n not in core.UNIT_EXCLUDED
                 and core.timestamp(review["generation"]) > core.timestamp(core.STOCK_CUTOFF)
                 and review["action"] == "purge" and review["reviewed"] is True
                 and review["main_sha"] == current, "outside delegated flow review scope")
    return authority, review


def public_repository(api):
    repository = api.get("")
    core.require(repository.get("full_name") == core.REPO
                 and repository.get("private") is False
                 and repository.get("visibility") == "public",
                 "flow public repository not attested")


def run_flow_purge(env, current, *, api, stage):
    """Delegate exactly one reviewed FLUX generation to the existing unit_purge.

    The host must serialize this call in the common backlog-compaction group.
    The existing writer verifies canonical evidence, authenticated DONE, exact
    generation and manifest, ref lease, drift and terminal recovery.
    """
    authority, review = flow_purge_request(env, current)
    core.require(isinstance(api, core.WriteAPI), "flow purge writer port required")
    core.main_guard(api, current)
    public_repository(api)
    excluded = core.stock_exclusions(api, stage)
    core.require(review["number"] not in excluded, "protected issue")
    result = core.unit_purge(api, stage, review, current, core.STOCK_PROTECTED | set(excluded))
    core.require(result["status"] == "UNIT_PURGED"
                 and result["number"] == review["number"], "unexpected flow purge receipt")
    return {**result, "delegated_authority": authority}


def stock_request(env, current, mode):
    authority = authorize(env, current, mode)
    core.require(mode in ("stock-cycle", "stock-purge"), "invalid stock mode")
    writing = mode == "stock-cycle"
    core.require((core.STOCK_WRITES_ENABLED if writing else core.STOCK_PURGE_ENABLED)
                 and env.get("BACKLOG_STOCK_ENABLED" if writing else "BACKLOG_STOCK_PURGE_ENABLED") == "true"
                 and all(env.get(k) != "true" for k in (
                     "BACKLOG_STOCK_PURGE_ENABLED" if writing else "BACKLOG_STOCK_ENABLED",
                     "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED",
                     "BACKLOG_FLOW_PURGE_ENABLED")), "stock switch closed or conflicting")
    raw = env.get("BACKLOG_STOCK_POLICY" if writing else "BACKLOG_STOCK_REVIEW", "")
    core.require(type(raw) is str and 0 < len(raw.encode("utf-8")) <= 65536,
                 "invalid delegated stock request size")
    limits = authority["stock_limits"]
    if writing:
        policy, approvals = core.stock_policy(raw)
        core.require(len(approvals) <= limits["max_issues"]
                     and policy["category"] in limits["categories"]
                     and core.timestamp(policy["cutoff"]) <= core.timestamp(limits["cutoff"]),
                     "outside delegated stock limits")
        return authority, (policy, approvals)
    review = core.strict_json(raw)
    core.exact_keys(review, ("action", "number", "generation", "stage_sha",
                             "manifest_sha256", "main_sha", "reviewed", "reason", "evidence"))
    core.require(core.number(review["number"]) not in core.STOCK_PROTECTED
                 and review["number"] not in core.UNIT_EXCLUDED
                 and core.timestamp(review["generation"]) <= core.timestamp(limits["cutoff"])
                 and review["action"] == "purge" and review["reviewed"] is True
                 and review["main_sha"] == current, "outside delegated stock review scope")
    return authority, review


def run_stock(env, current, mode, *, api, stage):
    authority, request = stock_request(env, current, mode)
    core.require(isinstance(api, core.WriteAPI), "stock writer port required")
    core.main_guard(api, current)
    public_repository(api)
    excluded = core.stock_exclusions(api, stage)
    if mode == "stock-cycle":
        policy, approvals = request
        result = core.unit_cycle(api, stage, approvals, excluded,
                                 stock=(policy["cutoff"], policy["category"], policy.get("predecessor")))
    else:
        result = core.stock_purge(api, stage, request, current, excluded)
    return {**result, "delegated_authority": authority}


def main():
    try:
        core.require(len(sys.argv) == 2 and sys.argv[1] in MODES, "invalid delegated mode")
        mode = sys.argv[1]
        current = core.head()
        env = os.environ
        # Reject unqualified requests before opening any remote-capable port.
        if mode == "flow-purge":
            flow_purge_request(env, current)
        else:
            stock_request(env, current, mode)
        token = env.get("GITHUB_TOKEN", "")
        with tempfile.TemporaryDirectory(prefix="backlog-delegated-") as directory:
            api, stage = core.WriteAPI(token), core.GitStage(directory, token)
            result = (run_flow_purge(env, current, api=api, stage=stage)
                      if mode == "flow-purge" else run_stock(env, current, mode, api=api, stage=stage))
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
