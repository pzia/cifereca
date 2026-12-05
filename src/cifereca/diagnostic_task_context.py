"""Lazy, worker-local diagnostic correlation; never an account or task label."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import secrets

_LOG = logging.getLogger('cifereca')


@dataclass
class _Scope:
    reference: str | None = None
    business_failed: bool = False
    business_cancelled: bool = False
    loan_read_armed: bool = False
    loan_read_used: bool = False
    loan_read_ref: str | None = None
    loan_read_invalid: bool = False


_CURRENT: ContextVar[_Scope | None] = ContextVar('diagnostic_task', default=None)


def diagnostic_task_reference() -> str | None:
    """Return the actual worker scope, allocating only for an observed event."""
    scope = _CURRENT.get()
    if scope is None:
        return None
    if scope.reference is None:
        try:
            scope.reference = secrets.token_hex(6)
        except Exception:
            return None  # optional diagnostics cannot break a provider action
    return scope.reference


def diagnostic_task_has_scope() -> bool:
    return _CURRENT.get() is not None


def diagnostic_task_existing_reference() -> str | None:
    scope = _CURRENT.get()
    return scope.reference if scope is not None else None


def diagnostic_task_business_result(
    result: object, *, operation_kind: str | None = None,
) -> None:
    """Mark an attested Core business refusal without raising an exception.

    The Future still returns the original result, which consumers require to
    refresh UI/broker state. A business refusal must not emit a worker
    correlation `status=success` merely because no Python error was thrown.
    No task reference is allocated unless a real event already requested it.
    """
    scope = _CURRENT.get()
    if scope is None:
        return
    from .plugin_api import SyncResult
    if isinstance(result, SyncResult) and result.ok is False:
        from collections.abc import Mapping
        facts = result.facts
        cancelled = False
        if isinstance(facts, Mapping):
            status, reason = facts.get("status"), facts.get("reason")
            cancelled = (
                (type(status) is str and status == "cancelled")
                or (type(reason) is str
                    and reason in {"cancelled", "source_sync_cancelled"})
            )
            sources = facts.get("sources")
            if (not cancelled and isinstance(sources, Mapping) and sources
                    and all(isinstance(row, Mapping)
                            and type(row.get("status")) is str
                            and row.get("status") == "cancelled"
                            for row in sources.values())):
                cancelled = True
        if cancelled:
            scope.business_cancelled = True
        else:
            scope.business_failed = True
    elif (operation_kind == "borrow" and type(result) is dict
          and type(result.get("status")) is str
          and result.get("status") in {
              "blocked", "unsupported", "failed", "cancelled",
              "submitted", "verification_unavailable",
          }
          and type(result.get("reason_code")) is str
          and type(result.get("provider_verified")) is bool):
        # Only the explicit Core manual-borrow result contract is accepted.
        # Arbitrary dicts returned by unrelated tasks are not business proof.
        if result["status"] == "cancelled":
            scope.business_cancelled = True
        else:
            scope.business_failed = True
    elif operation_kind in {"opening-sync", "deep-sync"} and type(result) is dict:
        rows = result.get("identities")
        if type(rows) is list and rows:
            statuses = [
                row.get("status") if type(row) is dict else None
                for row in rows[:65]
            ]
            if len(rows) > 64 or any(
                status not in {"success", "partial", "failed", "cancelled"}
                for status in statuses
            ) or "failed" in statuses:
                scope.business_failed = True
            elif "cancelled" in statuses:
                scope.business_cancelled = True
            elif "partial" in statuses:
                scope.business_failed = True


def arm_loan_inventory_trace(reference: str) -> None:
    """Core arms one existing loan read in this task, never another operation."""
    scope = _CURRENT.get()
    if scope is None or scope.reference != reference:
        return
    if scope.loan_read_armed or scope.loan_read_used or scope.loan_read_invalid:
        scope.loan_read_invalid = True
        scope.loan_read_ref = None
    # Even a refused rearm must be consumed fail-closed by finish.
    scope.loan_read_armed = True


@contextmanager
def loan_inventory_trace_scope():
    """Optional provider boundary around the complete inventory read only.

    No new network, authority or trace activation. Child correlation is
    allocated before any exchange; enrichment remains on the parent task.
    """
    parent = _CURRENT.get()
    if parent is None or not parent.loan_read_armed:
        yield
        return
    if parent.loan_read_used or parent.loan_read_invalid:
        parent.loan_read_invalid = True
        parent.loan_read_ref = None
        yield
        return
    parent.loan_read_used = True
    with diagnostic_task_scope():
        reference = diagnostic_task_reference()
        try:
            yield
        except BaseException:
            parent.loan_read_invalid = True
            raise
        else:
            parent.loan_read_ref = reference


def finish_loan_inventory_trace(reference: str):
    """Return (used, child reference); invalid/duplicate is never a fallback."""
    scope = _CURRENT.get()
    if scope is None or scope.reference != reference:
        return False, None
    if not scope.loan_read_armed:
        # A consumed or invalid child cannot revert to the task-wide
        # reference on a repeated finish.
        return (True, None) if scope.loan_read_used or scope.loan_read_invalid else (False, None)
    scope.loan_read_armed = False
    if scope.loan_read_invalid:
        return True, None
    return scope.loan_read_used, scope.loan_read_ref


def numilog_task_reference() -> str | None:
    """Compatibility name for existing Numilog producers."""
    return diagnostic_task_reference()


@contextmanager
def diagnostic_task_scope():
    scope = _Scope()
    token = _CURRENT.set(scope)
    outcome = 'success'
    capture, window = None, None
    try:
        from .http_trace import HTTP_TRACE
        capture = HTTP_TRACE
        window = capture.begin_task_window()
    except Exception:
        pass  # Optional observation must not break a business operation.
    try:
        yield
    except BaseException as exc:
        from .plugin_api import Cancelled
        outcome = 'cancelled' if isinstance(exc, Cancelled) else 'failed'
        raise
    finally:
        # Reset before Future callbacks/reuse of this worker. An optional
        # broken log handler must not change the result of an operation.
        _CURRENT.reset(token)
        if scope.reference is not None:
            if outcome == 'success':
                if scope.business_cancelled:
                    outcome = 'cancelled'
                elif scope.business_failed:
                    outcome = 'failed'
            if outcome == 'success' and window is not None:
                try:
                    capture.finish_task_window(scope.reference, window)
                except Exception:
                    pass
            try:
                level = (logging.ERROR if outcome == 'failed' else
                         logging.WARNING if outcome == 'cancelled' else logging.INFO)
                _LOG.log(level, 'TRACE task correlation task_ref=%s status=%s', scope.reference, outcome)
            except Exception:
                pass
