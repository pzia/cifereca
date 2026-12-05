"""#8665: business events on the existing canonical journal, no second sink."""
from functools import wraps
import logging
import secrets
from time import monotonic

from ..diagnostic_task_context import diagnostic_task_reference

_LOG = logging.getLogger("cifereca")


def organizer_failure(operation):
    """Retain the actual cause in the raw canonical journal."""
    try:
        _LOG.exception("TRACE organizer operation=%s task_ref=%s exception",
                       operation, diagnostic_task_reference())
    except Exception:
        pass


def organizer_trace(operation, *, scope_arg):
    def decorate(fn):
        @wraps(fn)
        def traced(*args, **kwargs):
            identity = ref = task_ref = None
            start = monotonic()
            result = None
            try:
                scope = args[scope_arg] if len(args) > scope_arg else kwargs.get("scope")
                identity = getattr(scope, "identity", None)
                ref = secrets.token_hex(8)
                task_ref = diagnostic_task_reference()
                _LOG.info("TRACE organizer operation=%s phase=start review_ref=%s task_ref=%s identity_id=%s",
                          operation, ref, task_ref, identity)
            except Exception:
                pass
            try:
                result = fn(*args, **kwargs)
                return result
            finally:
                try:
                    report = result if type(result) is dict else (
                        args[1] if scope_arg == 0 and len(args) > 1 else kwargs.get("report"))
                    summary = report.get("summary") if type(report) is dict else None
                    facts = ""
                    if summary is not None:
                        facts = ("sql_status=%s view=%s placements=%s groups=%s "
                                 "reasons=%s states=%s candidates_rename=%s candidates_keeper=%s "
                                 "blocked=%s page_groups=%s page_examined=%s page_verified=%s "
                                 "rename_advice=%s keeper_advice=%s") % (
                            summary.status, summary.view, summary.placement_count,
                            summary.group_count, summary.reasons, summary.states,
                            summary.rename_candidates, summary.keeper_candidates,
                            summary.blocked_groups, summary.page_group_count,
                            summary.page_examined_groups, summary.page_verified_groups,
                            summary.page_rename_advice, summary.page_keeper_advice)
                    if scope_arg == 0 and result is not None:
                        facts += " entries=%s confirmed=%s executable=%s" % (
                            len(getattr(result, "entries", ())),
                            getattr(result, "confirmed", False),
                            getattr(result, "executable", False))
                    outcome = "review_only"
                    if result is None:
                        outcome = "refused"
                        stop = kwargs.get("cancelled")
                        if stop is not None:
                            try:
                                if stop() is True:
                                    outcome = "cancelled"
                            except Exception:
                                pass
                        facts += " reason=" + ("cancelled" if outcome == "cancelled"
                                               else "unavailable_stale_or_refused")
                    elif type(result) is dict and summary is not None:
                        outcome = summary.status
                    _LOG.info("TRACE organizer operation=%s phase=terminal review_ref=%s task_ref=%s "
                              "identity_id=%s outcome=%s duration_ms=%.3f %s",
                              operation, ref, task_ref, identity, outcome,
                              (monotonic()-start)*1000, facts)
                except Exception:
                    pass
        return traced
    return decorate
