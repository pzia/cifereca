"""#2433: one validated loan read, offered only to explicit Sync's A phase.

No new public facade, no provider-specific branch in Core, no cached offer.
A provider opting in publishes an inert object token revoked before mutation.
The SQLite commit fence reads memory only; never take a provider lock there.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from inspect import getattr_static
from threading import get_ident
from time import monotonic

from ..models import Account
from ..plugin_api.loan_inventory import LoanInventorySnapshot
from .same_cycle_loan_inventory import opening_scoped_loan_inventory
from .source_context import source_context_epoch

_CURRENT = ContextVar("explicit_loan_inventory_capture", default=None)
_MAX_AGE_SECONDS = 60.0


def _coordinates(account):
    return (account.identity_id, account.provider_id, account.credential_id,
            account.unique_id, account.is_primary)


class _Capture:
    def __init__(self, service, account, session):
        self.service, self.account, self.session = service, account, session
        self.snapshot = None
        self.guard = None
        self.ready = self.offered = False
        self.witness = None
        self.closed = False

    def begin(self, guard):
        if self.closed or self.offered:
            return
        self.snapshot = None
        self.ready = False
        self.guard = guard
        self.witness = None
        try:
            service, account, session = self.service, self.account, self.session
            token = getattr_static(session, "_loan_inventory_mutation_token", None)
            if type(token) is not object:
                return
            upstream = getattr_static(session, "_accounts", None)
            if type(upstream) is not list:
                return
            matches = [row for row in upstream if type(row) is Account
                       and _coordinates(row) == _coordinates(account)]
            if len(matches) != 1:
                return
            self.witness = (
                get_ident(), monotonic(), token, _coordinates(account),
                source_context_epoch(service), service.accounts, service._sessions,
                service.storage, service._session_key(account.provider_id, account.credential_id),
                upstream, matches[0],
                getattr_static(session, "client", None),
                getattr_static(session, "_epoch", None),
                getattr_static(session, "identity_broker", None),
                getattr_static(session, "descriptor", None),
            )
            if not self.current():
                self.witness = None
        except Exception:
            self.witness = None

    def memory_current(self):
        if self.closed or self.witness is None:
            return False
        try:
            (thread, started, token, scope, epoch, accounts, sessions, storage,
             key, upstream, borrower, client, provider_epoch, broker, descriptor) = self.witness
            service, account, session = self.service, self.account, self.session
            matching = [row for row in upstream if type(row) is Account
                        and _coordinates(row) == scope]
            return (
                len(matching) == 1 and matching[0] is borrower
                and get_ident() == thread and 0 <= monotonic() - started <= _MAX_AGE_SECONDS
                and _coordinates(account) == scope
                and source_context_epoch(service) == epoch
                and service.accounts is accounts and service._sessions is sessions
                and service.storage is storage and sessions.get(key) is session
                and getattr_static(session, "_accounts", None) is upstream
                and getattr_static(session, "client", None) is client
                and getattr_static(session, "identity_broker", None) is broker
                and getattr_static(session, "descriptor", None) is descriptor
                and getattr_static(session, "_epoch", None) == provider_epoch
                and getattr_static(session, "connected", None) is True
                and getattr_static(session, "_closed", False) is False
                and getattr_static(session, "_loan_inventory_mutation_token", None) is token
            )
        except Exception:
            return False

    def current(self):
        # Only outside Storage transactions: the original Core guard may
        # consult configuration/owner facts. Check memory again afterwards.
        try:
            return self.memory_current() and self.guard() is True and self.memory_current()
        except Exception:
            return False


@contextmanager
def capture_explicit_loan_inventory(service, account, session, *, enabled):
    capture = None
    if (enabled is True and type(account) is Account and session is not None
            and type(session).__dict__.get("explicit_loan_inventory_projection_v1") is True
            and callable(getattr_static(session, "downloadable_resource_snapshot_from_loan_inventory", None))):
        capture = _Capture(service, account, session)
    token = _CURRENT.set(capture)
    try:
        yield
    finally:
        if capture is not None:
            capture.closed = True
            capture.snapshot = capture.witness = capture.guard = None
            capture.ready = capture.offered = False
        _CURRENT.reset(token)


def _matching(service, account, session):
    capture = _CURRENT.get()
    if (capture is not None and capture.service is service
            and capture.account is account and capture.session is session):
        return capture
    return None


def begin_explicit_loan_read(service, account, session, *, scope_current):
    capture = _matching(service, account, session)
    if capture is not None:
        capture.begin(scope_current)


def stage_explicit_loan_read(service, account, session, snapshot):
    capture = _matching(service, account, session)
    if (capture is not None and capture.current()
            and type(snapshot) is LoanInventorySnapshot and snapshot.status == "success"
            and snapshot.branches and all(b.completeness == "complete"
                                         and b.pagination_complete is True for b in snapshot.branches)):
        # The adapter's exact validated envelope; isolate mutable legacy Loan
        # rows before persistence or other consumers can touch them.
        try:
            capture.snapshot = replace(snapshot)
        except Exception:
            capture.snapshot = None


def complete_explicit_loan_read(service, account, session):
    capture = _matching(service, account, session)
    if capture is not None and capture.snapshot is not None and capture.current():
        capture.ready = True


@contextmanager
def offer_explicit_loan_read(service, account):
    capture = _CURRENT.get()
    if (capture is None or capture.service is not service or capture.account is not account
            or not capture.ready):
        yield
        return
    capture.ready = False
    capture.offered = True
    try:
        with opening_scoped_loan_inventory(
            service, account, capture.session, capture.snapshot,
            admission_current=capture.current,
        ):
            yield
    finally:
        capture.offered = capture.ready = False
        capture.snapshot = None


def explicit_loan_memory_current(service, account, session):
    """Extra commit fence, inert and only for the offered observation."""
    capture = _CURRENT.get()
    return (capture is None or not capture.offered or (
        _matching(service, account, session) is capture and capture.memory_current()
    ))
