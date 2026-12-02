"""#2433: per-plan wall times for the three canonical Sync presence passes.

Only Core's scoped Sync caller enables the trace. Counts describe expected
placement sizes, not measured disk throughput; no paths, hashes or account
coordinates are emitted. This telemetry is not admission or a proof cache.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import logging
import re
from time import monotonic_ns

from .public_provider_diagnostics import registered_public_provider_id
from ..diagnostic_task_context import diagnostic_task_reference

_LOG = logging.getLogger("cifereca")
_PHASES = frozenset({"observation", "offer_preflight", "execution"})
_FIELDS = frozenset({"total_ms", "sql_read_ms", "origin_projection_ms",
                     "placement_verification_ms", "sql_recheck_ms", "decision_ms"})
_PHASE = ContextVar("canonical_presence_phase", default=None)
_SAMPLES = ContextVar("canonical_presence_samples", default=None)


@contextmanager
def presence_phase(service, account, phase):
    """Set the attribution only for this exact synchronous Core phase."""
    if phase not in _PHASES:
        yield
        return
    try:
        provider = registered_public_provider_id(service.registry, account.provider_id)
        task = diagnostic_task_reference()
        context = {"phase": phase, "provider_id": provider}
        if type(task) is str and re.fullmatch(r"[0-9a-f]{12}", task):
            context["task_ref"] = task
    except Exception:
        yield
        return
    token = _PHASE.set(context)
    try:
        yield
    finally:
        _PHASE.reset(token)


@contextmanager
def measure_presence(field):
    samples = _SAMPLES.get()
    if samples is None or field not in _FIELDS:
        yield
        return
    try:
        started = monotonic_ns()
    except Exception:
        yield
        return
    try:
        yield
    finally:
        try:
            elapsed = (monotonic_ns() - started) // 1_000_000
            if 0 <= elapsed <= 86_400_000:
                samples[field] = elapsed
        except Exception:
            pass


def record_placement_counts(placements, *, unexamined=0):
    samples = _SAMPLES.get()
    if samples is None:
        return
    try:
        checked = len(placements)
        verified = sum(p.verified for p in placements)
        expected = sum(p.size for p in placements)
        verified_bytes = sum(p.size for p in placements if p.verified)
        if (type(unexamined) is int and unexamined >= 0
                and 0 <= verified <= checked <= checked + unexamined <= 100_000
                and 0 <= verified_bytes <= expected <= 2**63 - 1):
            samples.update(checked_placements=checked, verified_placements=verified,
                           expected_bytes=expected, verified_bytes=verified_bytes,
                           unexamined_placements=unexamined)
    except Exception:
        pass


def timed_presence_plan(function):
    """One event per planner invocation, even when a phase runs it repeatedly."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        context = _PHASE.get()
        if context is None:
            return function(*args, **kwargs)
        samples = {}
        token = _SAMPLES.set(samples)
        returned = False
        try:
            with measure_presence("total_ms"):
                result = function(*args, **kwargs)
            returned = True
            return result
        finally:
            _SAMPLES.reset(token)
            try:
                fields = {**context, **samples, "returned": returned}
                _LOG.info("TRACE canonical presence timing %s",
                          json.dumps(fields, sort_keys=True, separators=(",", ":")))
            except Exception:
                pass
    return wrapped
