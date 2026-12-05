"""#8665: business events on the existing canonical journal, no second sink."""
from functools import wraps
import logging
import secrets
from time import monotonic

_LOG = logging.getLogger("cifereca")


def organizer_trace(operation, *, scope_arg):
    def decorate(fn):
        @wraps(fn)
        def traced(*args, **kwargs):
            scope = args[scope_arg] if len(args) > scope_arg else kwargs.get("scope")
            identity = getattr(scope, "identity", None)
            ref = secrets.token_hex(8)
            start = monotonic()
            result = None
            try:
                _LOG.info("TRACE organizer operation=%s phase=start review_ref=%s identity_id=%s",
                          operation, ref, identity)
            except Exception:
                pass
            try:
                result = fn(*args, **kwargs)
                return result
            finally:
                try:
                    summary = result.get("summary") if type(result) is dict else None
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
                    elif result is not None:
                        facts = "entries=%s confirmed=%s executable=%s" % (
                            len(getattr(result, "entries", ())),
                            getattr(result, "confirmed", False),
                            getattr(result, "executable", False))
                    else:
                        facts = "reason=unavailable_stale_cancelled_or_refused"
                    _LOG.info("TRACE organizer operation=%s phase=terminal review_ref=%s "
                              "identity_id=%s outcome=%s duration_ms=%.3f %s",
                              operation, ref, identity,
                              "refused" if result is None else "review_only",
                              (monotonic()-start)*1000, facts)
                except Exception:
                    pass
        return traced
    return decorate
