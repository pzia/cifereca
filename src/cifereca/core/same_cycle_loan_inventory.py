"""P1 #4281 — ephemeral Core-only lease for one already validated loan read.

The lease exists solely inside ONE source Sync account's canonical observation.
Explicit Sync may offer it only through the separate post-persistence capture.
It is not an inventory cache, authority over loan rights, or a permission to
reuse data after an account/session switch. It never persists or crosses tasks.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from inspect import getattr_static
from typing import Any

from ..models import Account
from ..plugin_api.loan_inventory import LoanInventoryScope, LoanInventorySnapshot


_CURRENT: ContextVar[tuple[Any, Account, Any, LoanInventorySnapshot, object, Any] | None] = ContextVar(
    "cifereca_opening_scoped_loan_inventory", default=None,
)


def _session_inventory_scope(account: Account, session: Any) -> LoanInventoryScope | None:
    """Static descriptor read; invalid provenance never admits a lease."""
    try:
        return LoanInventoryScope.for_account(
            account, descriptor=getattr_static(session, "descriptor", None),
        )
    except (TypeError, ValueError, AttributeError):
        return None


@contextmanager
def opening_scoped_loan_inventory(service, account, session, snapshot, *, admission_current=None):
    """Offer exactly one frozen typed inventory during the next rights phase.

    Invalid or partial inventories are never offered. The rights reader still
    performs its full Core registry, enabled-source and persistent-owner gates;
    providers must separately opt in to interpreting this evidence.
    """
    # Detached callers additionally pin the original Core readmission.
    # An incomplete inventory was never offered: retain the ordinary reader.
    # A complete offered inventory which is revoked must not silently retry.
    if admission_current is not None and not callable(admission_current):
        raise ValueError("invalid_detached_loan_inventory_admission")
    complete = (
        type(snapshot) is LoanInventorySnapshot
        and snapshot.status == "success"
        and bool(snapshot.branches)
        and all(
            branch.completeness == "complete"
            and branch.pagination_complete is True
            for branch in snapshot.branches
        )
    )
    allowed = (
        complete and type(account) is Account
        and snapshot.scope == _session_inventory_scope(account, session)
        and session is not None
        and getattr(session, "connected", None) is True
    )
    if complete and admission_current is not None and (
            not allowed or admission_current() is not True):
        raise ValueError("detached_loan_inventory_revoked")
    if not allowed:
        yield
        return
    epoch = getattr(session, "_epoch", None)
    token = _CURRENT.set((service, account, session, snapshot, epoch, admission_current))
    try:
        yield
    finally:
        _CURRENT.reset(token)


def current_scoped_loan_inventory(service, account, session) -> LoanInventorySnapshot | None:
    """Read the one scoped lease; never select by provider name or credential."""
    current = _CURRENT.get()
    if current is None:
        return None
    owner, borrower, bound_session, snapshot, epoch, admission_current = current
    if owner is not service or borrower is not account:
        return None
    try:
        valid = (
            bound_session is session
            and getattr(session, "connected", None) is True
            and getattr(session, "_epoch", None) == epoch
            and type(snapshot) is LoanInventorySnapshot
            and snapshot.status == "success"
            and snapshot.scope == _session_inventory_scope(account, session)
            and (admission_current is None or (
                callable(getattr_static(session,
                    "downloadable_resource_snapshot_from_loan_inventory", None))
                and admission_current() is True
            ))
        )
    except Exception:
        valid = False
    if valid:
        return snapshot
    if admission_current is not None:
        raise ValueError("detached_loan_inventory_revoked")
    return None


__all__ = ["opening_scoped_loan_inventory", "current_scoped_loan_inventory"]
