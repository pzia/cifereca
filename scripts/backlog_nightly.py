"""One guarded nightly host for the existing FLUX and delegated STOCK writers.

No dispatch, PAT, alternate corpus writer or inferred review. Owner plans are
immutable comments on the protected control issue. Only the exact native
cursor/journals and a small leased queue cursor carry progress across ticks.
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

from . import backlog_compaction as core
from . import backlog_delegation as delegation
from . import backlog_flow as flow
from . import backlog_nightly_admission as admission
from . import backlog_stock_controller as controller

PREFIX = "BACKLOG-NIGHTLY-PLAN v1\n"
CURSOR = "nightly-cursor-v1"
SWITCH = "BACKLOG_NIGHTLY_ENABLED"
PROBE_SWITCH = "BACKLOG_NIGHTLY_PROBE_ENABLED"
MODE = "BACKLOG_NIGHTLY_MODE"
RECONCILED_PILOT_SHA = "BACKLOG_NIGHTLY_RECONCILED_PILOT_SHA"
PILOT_PREFIX = "BACKLOG-NIGHTLY-PILOT v1\n"
PILOT_REASON = "pilot-flux-one-shot"
PILOT_FORBIDDEN = ("BACKLOG_FLOW_PURGE_ENABLED", "BACKLOG_STOCK_ENABLED",
                   "BACKLOG_STOCK_PURGE_ENABLED")
PROBE_PREFIX = "BACKLOG-NIGHTLY-PROBE v1\n"
PROBE_V2_PREFIX = "BACKLOG-NIGHTLY-PROBE v2\n"
PROBE_SCOPE = "read-only-current-main"
ZONE = ZoneInfo("Europe/Paris")
MAX_COMMANDS = 21
MAX_LOTS = 3
MAX_ATTEMPTS = 3
DEADLINE_SECONDS = 12 * 60
TRANSIENT = frozenset({"active reference pagination drift",
                       "active reference observation drift",
                       "active relation pagination drift"})
ORDER = {"flow-purge": 0, "stock-cycle": 1, "stock-purge": 2}
REQUEST_KEYS = {"flow-purge": "BACKLOG_FLOW_REVIEW",
                "stock-cycle": "BACKLOG_STOCK_POLICY",
                "stock-purge": "BACKLOG_STOCK_REVIEW"}


def in_window(now):
    core.require(now.tzinfo is not None and now.utcoffset() is not None,
                 "nightly clock must be timezone aware")
    local = now.astimezone(ZONE)
    # Leave at least 20 minutes for a lot already admitted; never abort a
    # native writer in the middle of reconciliation solely for wall time.
    return 3 * 60 <= local.hour * 60 + local.minute < 5 * 60 + 40


def schedule_context(env, current):
    core.checked_sha(current)
    core.require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": current,
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "schedule",
        "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
    }.items()), "invalid nightly workflow context")
    core.require(all(env.get(k) != "true" for k in (
        "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED",
        "BACKLOG_FLOW_V1_8542_ENABLED")), "conflicting nightly admission")
    core.require(env.get("BACKLOG_FLOW_CURSOR_ENABLED") == "true" and
                 env.get("BACKLOG_FLOW_COMPACTION_ENABLED") == "true",
                 "nightly FLUX priority not activated")
    flow.nominal_policy(env, core)


def context(env, current):
    core.require(env.get(SWITCH) == "true" and env.get(PROBE_SWITCH) != "true",
                 "nightly host not activated or probe active")
    schedule_context(env, current)


def probe_context(env, current):
    core.require(env.get(PROBE_SWITCH) == "true" and env.get(SWITCH) != "true",
                 "nightly probe not activated or writer active")
    schedule_context(env, current)


def immutable_owner_comment(comment, prefix):
    core.require(type(comment) is dict and delegation.owner(comment.get("user"))
                 and comment.get("author_association") == "OWNER"
                 and comment.get("issue_url") == core.API + "/issues/" + str(delegation.CONTROL_ISSUE)
                 and core.timestamp(comment["created_at"]) == core.timestamp(comment["updated_at"]),
                 "invalid nightly plan provenance")
    core.number(comment["id"])
    body = comment.get("body")
    core.require(type(body) is str and body.startswith(prefix)
                 and len(body.encode("utf-8")) <= 65536, "invalid nightly comment body")
    return body


def parse_plan(comment):
    body = immutable_owner_comment(comment, PREFIX)
    plan = core.strict_json(body[len(PREFIX):])
    core.exact_keys(plan, ("main_sha", "predecessor", "commands"))
    core.checked_sha(plan["main_sha"])
    if plan["predecessor"] is not None:
        core.checked_sha(plan["predecessor"])
    commands = plan["commands"]
    core.require(type(commands) is list and 1 <= len(commands) <= MAX_COMMANDS,
                 "invalid nightly command count")
    modes, purges = [], set()
    for command in commands:
        mode, _ = delegation.normalize_command({}, plan["main_sha"],
            delegation.ROOT_PREFIX + core.encode(command).decode(), delegation.ROOT_PREFIX)
        core.require(mode in ORDER, "invalid nightly command mode")
        modes.append(mode)
        if mode != "stock-cycle":
            n = core.number(command["request"].get("number"))
            core.require(n not in purges, "duplicate nightly purge")
            purges.add(n)
    core.require(modes == sorted(modes, key=ORDER.get)
                 and modes.count("stock-cycle") <= 1 and len(purges) <= 20,
                 "invalid nightly command order or scope")
    return plan, core.sha256(body.encode("utf-8"))


def authorize_command(env, current, mode, scheduled):
    """Separate scheduled context; no synthetic actor or dispatch event."""
    context(env, current)
    core.require(env.get(MODE) == "queue", "nightly delegated mode not selected")
    core.require(in_window(dt.datetime.now(dt.timezone.utc)), "outside nightly window")
    comment, index = scheduled
    plan, _ = parse_plan(comment)
    core.require(plan["main_sha"] == current and type(index) is int
                 and 0 <= index < len(plan["commands"]), "nightly plan main or index drift")
    command = plan["commands"][index]
    core.require(mode == command["mode"] and
                 env.get(REQUEST_KEYS[mode]) == core.encode(command["request"]).decode(),
                 "nightly command binding drift")


def latest_plan(api):
    snap = core.snapshot(api, delegation.CONTROL_ISSUE)
    candidates = [c for c in snap["comments"] if delegation.owner(c.get("user"))
                  and c["body"].startswith(PREFIX)]
    if not candidates:
        return None
    # Never fall back to an older plan if the latest owner's plan is invalid.
    comment = max(candidates, key=lambda c: c["id"])
    plan, digest = parse_plan(comment)
    return comment, plan, digest


def latest_probe(api, current):
    snap = core.snapshot(api, delegation.CONTROL_ISSUE)
    candidates = [c for c in snap["comments"] if delegation.owner(c.get("user"))
                  and c["body"].startswith((PROBE_PREFIX, PROBE_V2_PREFIX))]
    core.require(bool(candidates), "nightly probe comment missing")
    # Newest owner request wins across both versions; never fall back on refusal.
    comment = max(candidates, key=lambda c: c["id"])
    prefix = PROBE_V2_PREFIX if comment["body"].startswith(PROBE_V2_PREFIX) else PROBE_PREFIX
    body = immutable_owner_comment(comment, prefix)
    request = core.strict_json(body[len(prefix):])
    if prefix == PROBE_PREFIX:
        core.exact_keys(request, ("main_sha",))
        core.require(request["main_sha"] == current, "nightly probe main drift")
    else:
        core.exact_keys(request, ("scope",))
        core.require(request["scope"] == PROBE_SCOPE, "invalid nightly probe scope")
    return comment, core.sha256(body.encode("utf-8"))


def probe(env, current, *, token, clock=lambda: dt.datetime.now(dt.timezone.utc)):
    """Actual schedule and owner channel, no writer, GitStage or cursor CAS."""
    probe_context(env, current)
    core.require(env.get(admission.CRON) in (None, admission.LEGACY_CRON),
                 "invalid nightly probe schedule")
    now = clock()
    if not in_window(now):
        emit("NIGHTLY_PROBE_OUTSIDE_WINDOW", main_sha=current,
             local_time=now.astimezone(ZONE).isoformat(), destruction_enabled=False)
        return
    api = core.ReadOnlyAPI(token)
    core.main_guard(api, current)
    delegation.public_repository(api)
    selected = latest_probe(api, current)
    core.require(latest_probe(api, current) == selected, "nightly probe selection drift")
    comment, digest = selected
    delegation.verify_comment(api, comment)
    core.main_guard(api, current)
    core.require(in_window(clock()), "nightly probe window elapsed")
    emit("NIGHTLY_READ_ONLY_PROBE", main_sha=current, comment_id=comment["id"],
         comment_sha256=digest, local_time=now.astimezone(ZONE).isoformat(),
         probe_version=2 if comment["body"].startswith(PROBE_V2_PREFIX) else 1,
         authorization_verified=False, destruction_enabled=False,
         **cost(api, core.MAX_API_REQUESTS))


def decode_state(raw):
    state = core.strict_json(raw)
    core.exact_keys(state, ("version", "repository", "plan_id", "plan_sha256",
                             "main_sha", "index", "attempts", "phase", "last", "reason"))
    core.require(raw == core.encode(state) and type(state["version"]) is int
                 and state["version"] == 1 and state["repository"] == core.REPO
                 and type(state["index"]) is int and 0 <= state["index"] <= MAX_COMMANDS
                 and type(state["attempts"]) is int and 0 <= state["attempts"] <= MAX_ATTEMPTS
                 and state["phase"] in ("ready", "running", "deferred", "blocked", "done")
                 and type(state["plan_sha256"]) is str
                 and bool(re.fullmatch(r"[0-9a-f]{64}", state["plan_sha256"])),
                 "invalid nightly cursor")
    core.require(state["reason"] is None or (type(state["reason"]) is str and
                 0 < len(state["reason"]) <= 200), "invalid nightly refusal")
    if state["last"] is not None:
        last = state["last"]
        core.exact_keys(last, ("index", "mode", "receipt", "api_requests", "rate_remaining", "rate_reset_at"))
        core.require(type(last["index"]) is int and 0 <= last["index"] <= state["index"]
                     and last["mode"] in ORDER and type(last["receipt"]) is dict
                     and last["receipt"].get("status") in ("STOCK_PROGRESS", "STOCK_DONE", "UNIT_PURGED")
                     and type(last["api_requests"]) is int and 0 <= last["api_requests"] <= core.MAX_API_REQUESTS,
                     "invalid nightly receipt")
    core.checked_sha(state["main_sha"])
    core.number(state["plan_id"])
    return state


def save(stage, previous, state):
    raw = core.encode(state)
    decode_state(raw)
    revision = core.checked_sha(stage.replace_nightly_cursor(previous, raw))
    core.require(stage.read_remote(CURSOR, revision) == raw, "nightly cursor verification failed")
    return revision


def adopt(stage, selection, current):
    revision = stage.remote_head(CURSOR)
    state = decode_state(stage.read_remote(CURSOR, revision)) if revision is not None else None
    if selection is None:
        core.require(state is None, "nightly plan missing")
        return None, None
    comment, plan, digest = selection
    # A stale plan never authorizes a new mutation. Owner can replace it
    # with a newly reviewed plan bound to this exact cursor revision.
    if plan["main_sha"] != current:
        return revision, None
    if state is not None and state["plan_id"] == comment["id"]:
        core.require(state["plan_sha256"] == digest and state["main_sha"] == current
                     and state["index"] <= len(plan["commands"])
                     and (state["phase"] == "done") == (state["index"] == len(plan["commands"])),
                     "nightly cursor plan drift")
        return revision, state
    core.require(plan["predecessor"] == revision and
                 (state is None or (comment["id"] > state["plan_id"] and
                   (state["phase"] in ("done", "blocked", "running") or state["main_sha"] != current))),
                 "nightly predecessor or unfinished queue drift")
    state = {"version": 1, "repository": core.REPO, "plan_id": comment["id"],
             "plan_sha256": digest, "main_sha": current, "index": 0,
             "attempts": 0, "phase": "ready", "last": None, "reason": None}
    return save(stage, revision, state), state


def emit(status, **fields):
    print(json.dumps({"status": status, **fields}, ensure_ascii=False, sort_keys=True), flush=True)


def cost(api, limit):
    return {"api_requests": limit - api.remaining,
            "rate_remaining": api.rate_remaining, "rate_reset_at": api.rate_reset_at}


def enough(api, limit):
    return type(api.rate_remaining) is int and api.rate_remaining >= limit + delegation.STOCK_RATE_RESERVE


def latest_pilot(api):
    snap = core.snapshot(api, delegation.CONTROL_ISSUE)
    candidates = [c for c in snap["comments"] if delegation.owner(c.get("user"))
                  and c["body"].startswith(PILOT_PREFIX)]
    core.require(bool(candidates), "nightly pilot comment missing")
    # Never admit a delegated plan in pilot mode, even if stale or malformed.
    core.require(not any(delegation.owner(c.get("user")) and c["body"].startswith(PREFIX)
                         for c in snap["comments"]), "nightly pilot conflicts with plan")
    comment = max(candidates, key=lambda c: c["id"])
    body = immutable_owner_comment(comment, PILOT_PREFIX)
    request = core.strict_json(body[len(PILOT_PREFIX):])
    core.exact_keys(request, ("main_sha", "date"))
    core.checked_sha(request["main_sha"])
    day = dt.date.fromisoformat(request["date"])
    core.require(day.isoformat() == request["date"], "invalid nightly pilot date")
    return comment, request, core.sha256(body.encode("utf-8"))


def run_pilot(env, current, *, token, stage, clock, now):
    """First and only pilot attempt; a leased cursor is consumed before FLUX."""
    core.require(all(env.get(k) == "false" for k in PILOT_FORBIDDEN),
                 "nightly pilot requires purge and stock switches false")
    # Any existing queue/pilot cursor blocks this inaugural pilot. Never clear,
    # replace or adopt an existing cursor in order to retry an uncertain tick.
    if stage.remote_head(CURSOR) is not None:
        emit("NIGHTLY_PILOT_CONSUMED")
        return
    read = core.ReadOnlyAPI(token)
    core.main_guard(read, current)
    delegation.public_repository(read)
    selection = latest_pilot(read)
    comment, request, digest = selection
    if request["date"] != now.astimezone(ZONE).date().isoformat():
        emit("NIGHTLY_PILOT_DATE_CLOSED", **cost(read, core.MAX_API_REQUESTS))
        return
    core.require(request["main_sha"] == current, "nightly pilot main drift")

    def require_window():
        moment = clock()
        core.require(in_window(moment) and moment.astimezone(ZONE).date().isoformat() == request["date"],
                     "nightly pilot window elapsed")

    def verify():
        core.require(latest_pilot(read) == selection, "nightly pilot selection drift")
        delegation.verify_comment(read, comment)
        core.main_guard(read, current)
        require_window()

    verify()
    if not enough(read, flow.FLOW_STANDING_MAX_API_REQUESTS):
        emit("NIGHTLY_RATE_DEFERRED", **cost(read, core.MAX_API_REQUESTS))
        return
    state = {"version": 1, "repository": core.REPO, "plan_id": comment["id"],
             "plan_sha256": digest, "main_sha": current, "index": 0, "attempts": 1,
             "phase": "running", "last": None, "reason": PILOT_REASON}
    revision = save(stage, None, state)
    # A lost CAS acknowledgement or any subsequent failure consumes the pilot.
    emit("NIGHTLY_PILOT_CLAIMED", plan_id=comment["id"], plan_sha256=digest,
         main_sha=current, cursor_sha=revision, **cost(read, core.MAX_API_REQUESTS))
    verify()
    core.require(stage.remote_head(CURSOR) == revision, "nightly pilot cursor drift")
    core.require(enough(read, flow.FLOW_STANDING_MAX_API_REQUESTS),
                 "nightly pilot quota insufficient after claim")
    # The final remote ref observation may itself cross the closing boundary.
    require_window()
    fapi = core.WriteAPI(token)

    def accept(rows):
        emit("NIGHTLY_FLOW_OBSERVATIONS", results=rows)
        return True

    # No new remote operation between the final admission check and FLUX.
    require_window()
    result = flow.run_flow(env, current, now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           engine=core, api=fapi, stage=stage, accept=accept)
    core.require(result["status"] in ("FLOW_CURSOR_PROPOSAL", "FLOW_BUDGET_DEFERRED")
                 and result["destruction_enabled"] is False, "unexpected nightly pilot receipt")
    emit("NIGHTLY_FLOW", receipt={k: v for k, v in result.items() if k != "results"},
         **cost(fapi, flow.FLOW_STANDING_MAX_API_REQUESTS))
    revision = save(stage, revision, {**state, "phase": "done", "index": 1, "attempts": 0})
    emit("NIGHTLY_PILOT_DONE", plan_id=comment["id"], plan_sha256=digest,
         main_sha=current, cursor_sha=revision, flow_status=result["status"],
         **cost(read, core.MAX_API_REQUESTS))


def queue_pilot_receipt(env, stage):
    """Bind the owner's FLUX-only reconciliation to the unchanged pilot cursor."""
    revision = stage.remote_head(CURSOR)
    expected = env.get(RECONCILED_PILOT_SHA)
    if expected:
        core.require(revision == core.checked_sha(expected), "reconciled nightly pilot cursor drift")
    if revision is None:
        return None
    state = decode_state(stage.read_remote(CURSOR, revision))
    if not expected:
        core.require(state["reason"] != PILOT_REASON,
                     "nightly pilot cursor requires explicit reconciliation")
        return None
    core.require(state["reason"] == PILOT_REASON and state["phase"] == "done"
                 and state["index"] == 1 and state["attempts"] == 0 and state["last"] is None,
                 "reconciliation requires a completed nightly pilot")
    core.require(all(env.get(k) == "false" for k in PILOT_FORBIDDEN),
                 "reconciled nightly FLUX requires purge and stock switches false")
    return revision, state


def run(env, current, *, token, stage, clock=lambda: dt.datetime.now(dt.timezone.utc)):
    context(env, current)
    redundant = admission.enabled(env)
    extra_tick = env.get(admission.CRON) in admission.EXTRA_CRONS
    now = clock()
    if not in_window(now):
        emit("NIGHTLY_OUTSIDE_WINDOW")
        return
    core.require(env.get(MODE) in ("pilot", "queue"), "explicit nightly mode required")
    if env[MODE] == "pilot":
        core.require(not extra_tick, "extra tick requires reconciled nightly FLUX")
        return run_pilot(env, current, token=token, stage=stage, clock=clock, now=now)
    pilot_receipt = queue_pilot_receipt(env, stage)
    core.require(not extra_tick or pilot_receipt is not None,
                 "extra tick requires reconciled nightly FLUX")
    deadline = time.monotonic() + DEADLINE_SECONDS
    # This API only observes the plan; all native writers get a fresh bounded
    # port, whose own guards and actual quota remain authoritative.
    read = core.ReadOnlyAPI(token)
    core.main_guard(read, current)
    delegation.public_repository(read)
    if pilot_receipt is not None:
        pilot_revision, pilot_state = pilot_receipt
        comment, request, digest = latest_pilot(read)
        core.require(comment["id"] == pilot_state["plan_id"] and digest == pilot_state["plan_sha256"]
                     and request["main_sha"] == pilot_state["main_sha"], "reconciled nightly pilot receipt drift")
        delegation.verify_comment(read, comment)
        core.main_guard(read, current)
        core.require(stage.remote_head(CURSOR) == pilot_revision, "reconciled nightly pilot cursor drift")
        core.require(in_window(clock()), "reconciled nightly FLUX window elapsed")
    if not enough(read, flow.FLOW_STANDING_MAX_API_REQUESTS):
        emit("NIGHTLY_RATE_DEFERRED", **cost(read, core.MAX_API_REQUESTS))
        return
    # Once armed, the quota also applies to legacy ticks when extra ticks
    # are disabled. Never silently fall back to an unmetered same-night path.
    admission_state = None
    admission_revision = stage.remote_head(admission.KEY) if pilot_receipt is not None else None
    if admission.ACTIVATION_ALLOWED is not True:
        # A closed delivery must not initialize a lease or bypass an existing one.
        core.require(admission_revision is None, "nightly admission exists while activation locked")
    if pilot_receipt is not None and (redundant or admission_revision is not None):
        proposal = admission.prepare(stage, pilot_revision, clock(), env.get("GITHUB_RUN_ID"))
        if proposal is None:
            emit("NIGHTLY_ADMISSION_DEFERRED")
            return
        revision, admission_state = admission.commit(stage, pilot_revision, proposal, clock)
        if admission_state["sealed"]:
            emit("NIGHTLY_ADMISSION_SEALED", day=admission_state["day"], cursor_sha=revision)
            return
        emit("NIGHTLY_ADMISSION_CLAIMED", day=admission_state["day"], cursor_sha=revision,
             admitted=len(admission_state["runs"]))
        # A lost acknowledgement or drift after claim consumes the slot.
        core.require(latest_pilot(read) == (comment, request, digest), "reconciled nightly pilot receipt drift")
        delegation.verify_comment(read, comment)
        core.main_guard(read, current)
        core.require(stage.remote_head(CURSOR) == pilot_revision, "reconciled nightly pilot cursor drift")
        core.require(stage.remote_head(admission.KEY) == revision, "nightly admission cursor drift")
        if not enough(read, flow.FLOW_STANDING_MAX_API_REQUESTS):
            emit("NIGHTLY_RATE_DEFERRED", **cost(read, core.MAX_API_REQUESTS))
            return
    fapi = core.WriteAPI(token)
    def accept(rows):
        emit("NIGHTLY_FLOW_OBSERVATIONS", results=rows)
        return True

    if pilot_receipt is not None:
        core.require(in_window(clock()), "reconciled nightly FLUX window elapsed")
        if admission_state is not None:
            core.require(admission.night(clock()) == admission_state["day"], "nightly admission day changed")
    result = flow.run_flow(env, current, now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           engine=core, api=fapi, stage=stage, accept=accept)
    if pilot_receipt is not None:
        core.require(result["status"] in ("FLOW_CURSOR_PROPOSAL", "FLOW_BUDGET_DEFERRED")
                     and result["destruction_enabled"] is False, "unexpected reconciled nightly FLUX receipt")
        emit("NIGHTLY_RECONCILED_PILOT_VERIFIED", pilot_cursor_sha=pilot_revision, pilot_comment_id=comment["id"],
             main_sha=current, **cost(read, core.MAX_API_REQUESTS))
    emit("NIGHTLY_FLOW", receipt={k: v for k, v in result.items() if k != "results"},
         **cost(fapi, flow.FLOW_STANDING_MAX_API_REQUESTS))
    if pilot_receipt is not None or result["status"] != "FLOW_CURSOR_PROPOSAL":
        return
    selection = latest_plan(read)
    emit("NIGHTLY_PLAN_OBSERVATION", **cost(read, core.MAX_API_REQUESTS))
    if selection is None:
        adopt(stage, selection, current)
        emit("NIGHTLY_NO_PLAN")
        return
    comment, plan, digest = selection
    if not in_window(clock()) or time.monotonic() >= deadline:
        emit("NIGHTLY_WINDOW_DEFERRED")
        return
    core.main_guard(read, current)
    core.require(latest_plan(read) == selection, "nightly plan selection drift")
    delegation.verify_comment(read, comment)
    revision, state = adopt(stage, selection, current)
    if state is None:
        emit("NIGHTLY_PLAN_STALE", plan_id=comment["id"])
        return
    if state["phase"] in ("running", "blocked", "done"):
        emit("NIGHTLY_QUEUE_" + state["phase"].upper(), plan_id=comment["id"], index=state["index"])
        return
    for _ in range(MAX_LOTS):
        if not in_window(clock()) or time.monotonic() >= deadline:
            emit("NIGHTLY_WINDOW_DEFERRED")
            return
        index = state["index"]
        command = plan["commands"][index]
        mode, normalized = delegation.normalize_command(env, current,
            delegation.ROOT_PREFIX + core.encode(command).decode(), delegation.ROOT_PREFIX)
        binding = (comment, index)
        # Re-read the complete latest selection, not just the previously selected
        # comment: a newer immutable owner plan may have arrived in this tick.
        api = core.WriteAPI(token)
        core.main_guard(api, current)
        observed = latest_plan(api)
        core.require(observed == selection, "nightly plan selection drift")
        delegation.verify_comment(api, comment)
        # The same per-mode switches, authority limits and review parser apply.
        if mode == "flow-purge":
            delegation.flow_purge_request(normalized, current, scheduled=binding)
        else:
            delegation.stock_request(normalized, current, mode, scheduled=binding)
        # Account for the already-used plan verification requests, conservatively.
        if not enough(api, api.remaining):
            emit("NIGHTLY_RATE_DEFERRED", **cost(api, core.MAX_API_REQUESTS))
            return
        state = {**state, "phase": "running", "attempts": state["attempts"] + 1, "reason": None}
        revision = save(stage, revision, state)
        try:
            if mode == "flow-purge":
                result = delegation.run_flow_purge(normalized, current, api=api,
                                                   stage=stage, scheduled=binding)
            else:
                result = delegation.run_stock(normalized, current, mode, api=api,
                                              stage=stage, scheduled=binding)
            if mode == "stock-cycle":
                policy, approvals = core.stock_policy(core.encode(command["request"]))
                campaign = core.sha256(core.encode({"cutoff": policy["cutoff"],
                    "category": policy["category"], "predecessor": policy.get("predecessor"),
                    "approvals": [approvals[n] for n in sorted(approvals)]}))
                last = state["last"]
                previous = last["receipt"] if last is not None and last["index"] == index else None
                core.require(result["status"] in ("STOCK_PROGRESS", "STOCK_DONE"),
                             "unexpected nightly stock receipt")
                controller.progress(result, {"campaign": campaign, "request": command["request"]}, previous)
                terminal = result["status"] == "STOCK_DONE"
            else:
                core.require(result["status"] == "UNIT_PURGED"
                             and result["number"] == command["request"]["number"]
                             and result["physical_erasure_proven"] is False,
                             "unexpected nightly purge receipt")
                terminal = True
        except core.Refusal as exc:
            # Only known pre-writer inventory drift is eligible for a later
            # scheduled retry. Never retry a transport/unknown mutation error.
            transient = str(exc) in TRANSIENT and state["attempts"] < MAX_ATTEMPTS
            state = {**state, "phase": "deferred" if transient else "blocked", "reason": str(exc)}
            save(stage, revision, state)
            emit("NIGHTLY_REFERENCE_DEFERRED" if transient else "NIGHTLY_BLOCKED",
                 plan_id=comment["id"], index=index, reason=str(exc),
                 **cost(api, core.MAX_API_REQUESTS))
            return
        # Durable native journal/cursor precedes this acknowledgement. A lost
        # queue-CAS acknowledgement leaves running state for explicit review.
        last = {"index": index, "mode": mode, "receipt": result, **cost(api, core.MAX_API_REQUESTS)}
        index += int(terminal)
        state = {**state, "index": index, "attempts": 0, "last": last, "reason": None,
                 "phase": "done" if index == len(plan["commands"]) else "ready"}
        revision = save(stage, revision, state)
        emit("NIGHTLY_RECEIPT", plan_id=comment["id"], plan_sha256=digest, main_sha=current,
             index=index, cursor_sha=revision, receipt=result, **cost(api, core.MAX_API_REQUESTS))
        if state["phase"] == "done":
            return


def main():
    try:
        env = os.environ
        current = core.head()
        if sys.argv[1:] == ["--probe"]:
            probe(env, current, token=env.get("GITHUB_TOKEN", ""))
            return 0
        core.require(len(sys.argv) == 1, "invalid nightly mode")
        context(env, current)
        if not in_window(dt.datetime.now(dt.timezone.utc)):
            emit("NIGHTLY_OUTSIDE_WINDOW")
            return 0
        token = env.get("GITHUB_TOKEN", "")
        with tempfile.TemporaryDirectory(prefix="backlog-nightly-") as directory:
            run(env, current, token=token, stage=core.GitStage(directory, token))
        return 0
    except core.Refusal as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError, RecursionError, OSError):
        print("REFUSED: malformed nightly request or response", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
