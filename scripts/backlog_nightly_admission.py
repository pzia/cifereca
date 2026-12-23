"""Bound the reconciled nightly FLUX host, without touching either cursor."""
import datetime as dt
import re
from zoneinfo import ZoneInfo

from . import backlog_compaction as core

KEY = "nightly-flux-admission-v1"
SWITCH = "BACKLOG_NIGHTLY_REDUNDANT_ENABLED"
CRON = "BACKLOG_NIGHTLY_SCHEDULE_CRON"
LEGACY_CRON = "24 * * * *"
EXTRA_CRONS = ("7,47 3,4 * * *", "7,27 5 * * *")
ZONE = ZoneInfo("Europe/Paris")
LIMIT = 3
# Activation is a separately reviewed code/workflow change, never a variable alone.
ACTIVATION_ALLOWED = False


def enabled(env):
    active = ACTIVATION_ALLOWED is True and env.get(SWITCH) == "true"
    cron = env.get(CRON)
    core.require(cron in (LEGACY_CRON, *EXTRA_CRONS) if active else
                 cron in (None, LEGACY_CRON), "invalid nightly schedule admission")
    return active


def night(now):
    core.require(now.tzinfo is not None and now.utcoffset() is not None,
                 "nightly admission clock must be timezone aware")
    local = now.astimezone(ZONE)
    core.require(180 <= local.hour * 60 + local.minute < 340,
                 "nightly admission outside window")
    return local.date().isoformat()


def run_id(value):
    core.require(type(value) is str and bool(re.fullmatch(r"[1-9][0-9]{0,19}", value)),
                 "invalid nightly run identity")
    return value


def decode(raw, pilot):
    core.require(type(raw) is bytes and 0 < len(raw) <= 4096,
                 "invalid nightly admission size")
    state = core.strict_json(raw)
    core.exact_keys(state, ("version", "repository", "pilot_sha", "day", "sealed", "runs"))
    core.require(raw == core.encode(state) and type(state["version"]) is int
                 and state["version"] == 1 and state["repository"] == core.REPO
                 and state["pilot_sha"] == core.checked_sha(pilot)
                 and type(state["day"]) is str
                 and dt.date.fromisoformat(state["day"]).isoformat() == state["day"]
                 and type(state["sealed"]) is bool and type(state["runs"]) is list
                 and len(state["runs"]) <= LIMIT, "invalid nightly admission state")
    ids = [run_id(value) for value in state["runs"]]
    core.require(len(ids) == len(set(ids)) and
                 (not ids if state["sealed"] else bool(ids)),
                 "invalid nightly admission claims")
    return state


def prepare(stage, pilot, now, identity):
    """No writes. A missing receipt seals the first night (including mid-night enable)."""
    day = night(now)
    identity = run_id(identity)
    pilot = core.checked_sha(pilot)
    previous = stage.remote_head(KEY)
    if previous is None:
        state = {"version": 1, "repository": core.REPO, "pilot_sha": pilot,
                 "day": day, "sealed": True, "runs": []}
    else:
        core.checked_sha(previous)
        state = decode(stage.read_remote(KEY, previous), pilot)
        core.require(day >= state["day"], "nightly admission clock regressed")
        if day > state["day"]:
            state = {**state, "day": day, "sealed": False, "runs": [identity]}
        else:
            if state["sealed"] or identity in state["runs"] or len(state["runs"]) >= LIMIT:
                return None
            state = {**state, "runs": [*state["runs"], identity]}
    return previous, core.encode(state)


def commit(stage, pilot, proposal, clock):
    """Lease before FLUX. Ambiguous writes/refusals never retry or refund a slot."""
    previous, raw = proposal
    state = decode(raw, pilot)
    core.require(night(clock()) == state["day"], "nightly admission day changed")
    revision = core.checked_sha(stage.replace_nightly_flux_admission(previous, raw))
    core.require(stage.read_remote(KEY, revision) == raw and stage.remote_head(KEY) == revision,
                 "nightly admission verification failed")
    core.require(night(clock()) == state["day"], "nightly admission day changed")
    return revision, state
