"""#2433 S1/S2: narrow positive-only detached typed loan inventory.

One account per independent session; no provider loan mutator, legacy
opening acquisition, or personal-library batch may consume this shortcut.
An explicitly qualified same-read projection may attest positive A only
under the original exclusive lease; selected offers and delivery remain fresh.
No new writer, absence inference, signed GET or POST.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from inspect import getattr_static
from time import monotonic, time

from ..models import Account
from ..providers import ProviderConfigurationError
from ..providers.base import ProviderDescriptor
from ..plugin_api.loan_inventory import read_loan_inventory
from .canonical_delivery_abi import has_complete_delivery_abi
from .loan_action_scope import _inert_session_accounts, _inert_session_state
from .private_inventory_binding import private_inventory_binding_current
from .source_account_binding import source_account_binding_ready
from .source_auto_consent_bridge import consent_generation
from .source_sync_consent import scope_for_account
from .source_context import source_context_epoch

_MAX_WORKERS = 2
_MAX_AGE_SECONDS = 60


def _candidate(service, account, session):
    """Installed typed read contract, fail closed for mutation-capable sessions."""
    try:
        state = _inert_session_state(session)
        upstream = _inert_session_accounts(session)
        descriptor = getattr_static(session, "descriptor", None)
        if (type(account) is not Account or state is None
                or type(descriptor) is not ProviderDescriptor
                or descriptor.state != "ready"
                or upstream is None or len(upstream) != 1 or upstream[0] is not account
                or not callable(getattr_static(session, "loan_inventory_snapshot", None))):
            return False
        caps = descriptor.capabilities
        return (
            caps.loans is True
            and all(getattr(caps, name, None) is False for name in (
                "borrow", "renew_loan", "return_loan", "personal_library", "linked_accounts",
            ))
            and (not (caps.digital_download or caps.opening_loan_auto_acquisition)
                 or has_complete_delivery_abi(session))
            and source_account_binding_ready(service, account, expected_provider_id=account.provider_id)
        )
    except Exception:
        return False


@dataclass(repr=False)
class _Read:
    account: Account
    session: object
    scope: tuple
    epoch: int
    provider_epoch: object
    account_registry: object
    session_registry: object
    upstream_registry: object
    descriptor: object
    policy_revision: object
    storage: object
    health: object = None
    snapshot: object = None
    observed_at: float = 0.0
    observed_wall_at: int = 0
    elapsed_ms: int = 0
    admitted: bool = False
    consumed: bool = False

    def current(self, service):
        try:
            state = _inert_session_state(self.session)
            return (
                state is not None
                and service.storage is self.storage
                and service.accounts is self.account_registry
                and service._sessions is self.session_registry
                and state.get("_accounts") is self.upstream_registry
                and state.get("_epoch") == self.provider_epoch
                and getattr_static(self.session, "descriptor", None) is self.descriptor
                and _candidate(service, self.account, self.session)
                and private_inventory_binding_current(
                    service, self.account, self.session, scope=self.scope, epoch=self.epoch,
                )
                and consent_generation(service.storage, scope_for_account(self.account)) == self.policy_revision
                and self.policy_revision not in ("invalid", "unavailable")
            )
        except Exception:
            return False

    def read(self, service):
        from .provider_health_search import begin_account_read
        start = monotonic()
        try:
            if not self.current(service):
                return
            self.health = begin_account_read(service, self.session, self.account, "loans")
            self.snapshot = read_loan_inventory(
                self.session, self.account, descriptor=self.descriptor,
                scope_current=lambda: self.current(service), typed_only=True,
            )
            self.observed_at = monotonic()
            self.observed_wall_at = int(time())
        except Exception:
            self.snapshot = None
        finally:
            # The executor is short-lived, unlike TaskRunner's pool. Its
            # thread-local handle would otherwise remain in Storage forever.
            self.storage.close_thread_connection()
            self.elapsed_ms = int((monotonic() - start) * 1000)

    def fresh(self, service):
        return (
            self.snapshot is not None
            and self.snapshot.status in ("success", "partial")
            and 0 <= monotonic() - self.observed_at <= _MAX_AGE_SECONDS
            and self.current(service)
        )


class OpeningLoanReadBatch:
    def __init__(self, service, reads, db, stamp):
        self._service = service
        self._reads = reads
        self._db = db
        self._stamp = stamp
        self._read_ms = 0

    @staticmethod
    def _db_stamp(db):
        if db.in_transaction:
            raise ValueError("opening_read_nested_transaction")
        return (db.total_changes, db.execute("PRAGMA data_version").fetchone()[0])

    @classmethod
    def prepare(cls, service):
        """Under the original short acquisition lease; no provider I/O."""
        try:
            reads = {}
            for account in tuple(service.accounts):
                if type(account) is not Account:
                    continue
                session = service._sessions.get(
                    service._session_key(account.provider_id, account.credential_id),
                )
                if not _candidate(service, account, session):
                    continue
                state = _inert_session_state(session)
                scope = (account.identity_id, account.provider_id, account.credential_id, account.unique_id)
                read = _Read(
                    account, session, scope, source_context_epoch(service),
                    state.get("_epoch"), service.accounts, service._sessions,
                    state.get("_accounts"), getattr_static(session, "descriptor", None),
                    consent_generation(service.storage, scope_for_account(account)),
                    service.storage,
                )
                if read.current(service):
                    reads[id(account)] = read
            if not reads:
                return None
            # One account per native session is required above; no parallel
            # access to a shared client. Reject ambiguous registration.
            if len({id(r.session) for r in reads.values()}) != len(reads):
                return None
            with service.storage._lock, service.storage._connect() as db:
                stamp = cls._db_stamp(db)
            return cls(service, reads, db, stamp)
        except Exception:
            # No I/O has happened, so the existing serialized path is safe.
            return None

    def read(self):
        start = monotonic()
        # Independent contexts retain the existing diagnostic task correlation.
        with ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="opening-loans") as pool:
            jobs = [pool.submit(copy_context().run, read.read, self._service)
                    for read in self._reads.values()]
            for job in jobs:
                job.result()
        self._read_ms = int((monotonic() - start) * 1000)

    def readmit(self, service):
        """Back under the canonical exclusive lease, before any Sync writes.

        SQLite revision is an additional conservative veto, not authority.
        Only non-mutating loan sources are admitted to this tranche.
        """
        try:
            with service.storage._lock, service.storage._connect() as db:
                same = db is self._db and self._db_stamp(db) == self._stamp
        except Exception:
            same = False
        for read in self._reads.values():
            read.admitted = service is self._service and same and read.fresh(service)

    def contains(self, account):
        # If a replacement Account has the same source, reject the detached
        # result instead of quietly issuing a second provider read.
        return id(account) in self._reads or any(
            (account.identity_id, account.provider_id, account.credential_id, account.unique_id)
            == read.scope for read in self._reads.values()
        )

    def consume(self, service, account, session):
        from .provider_health_search import finish_account_read, loan_inventory_outcome
        read = self._reads.get(id(account))
        if (read is None or read.account is not account or read.session is not session
                or not read.admitted or read.consumed or not read.fresh(service)):
            raise ProviderConfigurationError("opening_loan_read_rejected")
        read.consumed = True
        finish_account_read(
            service, session, account, read.health, loan_inventory_outcome(read.snapshot),
            loan_snapshot=read.snapshot,
        )
        return read.snapshot

    def observed_wall_at(self, account):
        read = self._reads.get(id(account))
        return read.observed_wall_at if read is not None and read.consumed else None

    def commit_current(self, service, account, session):
        if not self.contains(account):
            return True
        read = self._reads.get(id(account))
        return bool(
            read is not None and read.account is account and read.session is session
            and read.admitted and read.consumed and read.fresh(service)
        )

    def summary(self):
        return {
            "sources": len(self._reads),
            "consumed": sum(read.consumed for read in self._reads.values()),
            "rejected": sum(not read.consumed for read in self._reads.values()),
            "max_workers": _MAX_WORKERS,
            "read_wall_ms": self._read_ms,
            "read_elapsed_ms": sum(read.elapsed_ms for read in self._reads.values()),
            "coverage": "positive_only",
        }
