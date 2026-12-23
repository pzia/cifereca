"""Application synchronization coordinator and explicit event recording.

Facade-owned sessions, acquisition helpers, locks and storage remain unique;
no widgets or additional remote calls are introduced."""
from __future__ import annotations

from .source_context import source_context_epoch
from .source_sync_consent import configured as source_consent_configured

from contextvars import ContextVar
from uuid import uuid4

import time
import hashlib
import logging
import sqlite3
from contextlib import ExitStack
from inspect import getattr_static
from pathlib import Path
from .source_sync_timing import measure, timing_scope
from .canonical_presence_timing import presence_phase
from .explicit_loan_inventory_capture import (
    begin_explicit_loan_read, stage_explicit_loan_read,
    complete_explicit_loan_read, capture_explicit_loan_inventory,
    offer_explicit_loan_read,
)
from datetime import datetime, timezone
from typing import Any, Callable
from ..locking import InterProcessLock, LockBusyError
from ..paths import acquisition_lock_file

_OPENING_CANONICAL_LEASE: ContextVar[InterProcessLock | None] = ContextVar(
    'cifereca.opening.canonical.lease', default=None,
)
# Only one opening cycle may share a personal inventory. The ExitStack
# encloses both A observation and the later metadata mirror, but never
# survives the global opening-sync acquisition lock.
_OPENING_SOURCE_INVENTORY_STACK: ContextVar[ExitStack | None] = ContextVar(
    'cifereca.opening.source_inventory.stack', default=None,
)
# Pin the Core source epoch at A, not just the provider's own session owner.
# A generation change before the late mirror revokes ALL opening cache hits.
_OPENING_SOURCE_INVENTORY_LEASES: ContextVar[list | None] = ContextVar(
    'cifereca.opening.source_inventory.leases', default=None,
)
from ..models import Account, Loan
from ..providers import ProviderConfigurationError

_OPENING_LOAN_READ_BATCH: ContextVar[Any] = ContextVar(
    "cifereca.opening.loan_read_batch", default=None,
)


# Correlation only: never a lock, admission, or provider/account identifier.
_OPENING_MISSION_REF: ContextVar[str | None] = ContextVar(
    "cifereca.opening.mission_ref", default=None,
)


def _record_opening_observation_timing(detail: dict, phase: str, started: float) -> None:
    """Aggregate scoped Core phase wall time; NOT provider HTTP request counts.

    A phase invocation can be a no-op, include local work, or execute multiple
    supplier calls. Export only bounded numeric counters with closed phase
    names, never borrower identifiers or provider-controlled payloads.
    Broken optional measurement must not change Sync outcomes.
    """
    if phase not in ("loan_inventory", "canonical_resources"):
        return
    try:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if not 0 <= elapsed_ms <= 86_400_000:
            return
        phases = detail.setdefault("source_observation_timing", {})
        row = phases.setdefault(phase, {"attempts": 0, "elapsed_ms": 0})
        row["attempts"] = min(1_000_000, row["attempts"] + 1)
        row["elapsed_ms"] = min(86_400_000, row["elapsed_ms"] + elapsed_ms)
    except Exception:
        pass


def _read_sync_loan_inventory(account: Account, session: Any, *, scope_current=None,
                              health_service=None):
    """One validated envelope, including installed v1 positive-only readers."""
    from ..plugin_api import Cancelled
    from ..plugin_api.loan_inventory import read_loan_inventory
    from ..diagnostic_task_context import diagnostic_task_scope
    from .provider_health_search import (
        begin_account_read, finish_account_read, loan_inventory_outcome,
    )
    from contextlib import nullcontext

    # Only the existing Core-admitted reader is observed. Direct ABI callers
    # without a registered owner retain their original correlation scope.
    with diagnostic_task_scope() if health_service is not None else nullcontext():
        health_call = (begin_account_read(health_service, session, account, "loans")
                       if health_service is not None else None)
        try:
            snapshot = read_loan_inventory(
                session, account, descriptor=getattr_static(session, "descriptor", None),
                scope_current=scope_current,
            )
        except ValueError as exc:
            raise ProviderConfigurationError("loan_inventory_read_unavailable") from exc
        if health_call is not None:
            try:
                # The adapter revalidates the envelope; the Core guard also
                # rejects epoch changes, retired accounts and disabled sources.
                if scope_current is not None and scope_current() is True:
                    finish_account_read(health_service, session, account, health_call,
                                        loan_inventory_outcome(snapshot), loan_snapshot=snapshot)
            except Exception:
                pass  # Optional observation must not change Sync semantics.
        if snapshot.status == "cancelled":
            raise Cancelled("loan_inventory_cancelled")
        if snapshot.status == "failed":
            raise ProviderConfigurationError("loan_inventory_read_unavailable")
        return snapshot, list(snapshot.loans)


def _opening_loan_scope(self, account: Account, session: Any) -> tuple[Any, ...]:
    return (
        account.identity_id, account.provider_id,
        account.credential_id, account.unique_id,
        source_context_epoch(self), account.is_primary,
        getattr_static(session, "descriptor", None),
    )


def _sync_loan_inventory_observation(self, account: Account, session: Any, *, scope):
    """Opening uses the same envelope as explicit Sync, never a Core list."""
    if session is None or getattr_static(session, "connected", None) is not True:
        raise ProviderConfigurationError("loan_inventory_read_unavailable")
    capability = getattr(getattr(session, "capabilities", None), "loans", None)
    if capability is False:
        return None, []
    if capability is not True:
        raise ProviderConfigurationError("loan_inventory_read_unavailable")
    return _read_sync_loan_inventory(
        account, session, scope_current=lambda: _registered_typed_loan_scope_current(
            self, account, session, scope,
        ), health_service=self,
    )


def _synchronize_account_source_impl(self, account: Account, *, deep: bool=False, control: Any=None, inventory_only: bool=False) -> dict[str, Any]:
    """Synchronize one explicit account/source without changing account selection.

    This is the Core-owned primitive used by the public sync broker.  It
    deliberately isolates one source so disabling or failing a provider does
    not prevent the other sources from being synchronized.
    """
    result: dict[str, Any] = {"provider": account.provider_id, "account_id": account.unique_id or "primary"}
    # The low-level facade is callable without the public broker. Re-evaluate
    # the same enablement switch under the shared acquisition lock, before
    # any provider/session request. A corrupt preference must fail closed.
    if not self.sync_source_enabled(account):
        return {**result, "status": "skipped", "reason": "source_disabled"}
    private_source_scope = (
        account.identity_id, account.provider_id,
        account.credential_id, account.unique_id,
    )
    private_source_epoch = source_context_epoch(self)
    session = self._session_for_account(account)

    from .private_inventory_binding import private_inventory_binding_current

    def private_source_current():
        return private_inventory_binding_current(
            self, account, session, scope=private_source_scope,
            epoch=private_source_epoch,
        )

    if session.capabilities.personal_library and not private_source_current():
        raise ProviderConfigurationError("private_inventory_source_unbound")
    if not session.connected:
        raise ProviderConfigurationError(f"Provider non connecté: {account.provider_id}")
    if control is not None and callable(getattr(control, "check_cancelled", None)):
        control.check_cancelled()
    if session.capabilities.loans:
        # Snapshot the live source before provider I/O. A stale/disabled
        # account must never publish rights belonging to a former identity.
        source_scope = (
            account.identity_id, account.provider_id,
            account.credential_id, account.unique_id,
            source_context_epoch(self),
        )
        primary = account.is_primary
        descriptor = getattr_static(session, "descriptor", None)

        def still_bound():
            matching = [
                row for row in self.accounts
                if type(row) is Account
                and (row.identity_id, row.provider_id,
                     row.credential_id, row.unique_id) == source_scope[:4]
            ]
            return (
                len(matching) == 1 and matching[0] is account
                and (account.identity_id, account.provider_id,
                     account.credential_id, account.unique_id) == source_scope[:4]
                and source_context_epoch(self) == source_scope[4]
                and account.is_primary == primary
                and self.identity_by_id(account.identity_id) is not None
                and self._sessions.get(self._session_key(
                    account.provider_id, account.credential_id,
                )) is session
                and getattr_static(session, "descriptor", None) is descriptor
                and getattr_static(session, "connected", None) is True
                and self.sync_source_enabled(account)
            )

        # Both installed v1 and typed producers pass through the ABI adapter.
        # The lease is checked before and after the provider's single read.
        begin_explicit_loan_read(self, account, session, scope_current=still_bound)
        with measure("loan_refresh_ms"):
            snapshot, loans = _read_sync_loan_inventory(
                account, session, scope_current=still_bound, health_service=self,
            )
        stage_explicit_loan_read(self, account, session, snapshot)
        if not _opening_loans_scoped(account, source_scope[0], loans, session=session):
            raise ProviderConfigurationError("loan_source_scope_mismatch")
        if not still_bound():
            raise ProviderConfigurationError("loan_source_scope_changed")
        if control is not None and callable(getattr(control, "check_cancelled", None)):
            control.check_cancelled()
        # Only a typed snapshot with explicit complete digital coverage
        # may prove absence. Legacy, unknown and partial stay positive-only.
        complete_scope = _complete_digital_loan_scope(account, snapshot, session)
        if loans or complete_scope is not None:
            from . import library_mutation
            with measure("rights_mirror_ms"):
                library_mutation._persist_active_loans(
                    self, account.identity_id, loans,
                    reconcile_missing=complete_scope is not None,
                    complete_scopes={complete_scope} if complete_scope else None,
                    realize_expired=False,
                )
        # Cache only after successful positive/negative rights persistence.
        # If the source was revoked during persistence, discard the cache.
        if still_bound():
            _cache_validated_typed_loan_observation(self, account, loans)
            complete_explicit_loan_read(self, account, session)
        result["loans"] = len(loans)
        # A v1 loans() list never proves full branch coverage, even when
        # last_loan_errors is empty or absent. That mutable side channel is
        # deliberately not an authority for this explicit sync result.
        # Typed producers may attest a successful observation, but only
        # explicit branch coverage can authorize a negative rights transition.
        if snapshot.status == "partial":
            result["status"] = "partial"
    if session.capabilities.personal_library:
        # A provider may expose a one-shot iterable: consume it once for
        # the scoped catalogue observation, never for a rights projection.
        from ..diagnostic_task_context import diagnostic_task_scope
        from ..plugin_api import Cancelled
        from .provider_health_search import (
            begin_account_read, finish_account_read, personal_library_outcome, classify_failure,
        )
        with measure("library_read_ms"), diagnostic_task_scope():
            health_call = begin_account_read(self, session, account, "personal_library")
            try:
                rows = list(session.library())
            except Cancelled:
                raise
            except Exception as error:
                if health_call is not None:
                    try:
                        if private_source_current():
                            finish_account_read(self, session, account, health_call,
                                                classify_failure(error))
                    except Exception:
                        pass
                raise
        if not private_source_current():
            raise ProviderConfigurationError("private_inventory_source_changed")
        from .private_inventory_row_scope import (
            declared_private_inventory_batch_valid,
        )
        if not declared_private_inventory_batch_valid(
            rows, session=session, provider_id=account.provider_id,
            credential_id=account.credential_id,
        ):
            raise ProviderConfigurationError("private_inventory_rows_invalid")
        # Personal-library rows are observations, never durable ownership.
        # Only the independently admitted provider offer can lead to delivery.
        # Do not project Numilog pseudo-rights or infer availability here.
        # A private metadata observation is not acquisition consent. The
        # canonical resource/offer stage below retains its own admission.
        # Revalidate immediately before the catalogue write: the source may
        # have been rebound or disabled during validation.
        if not private_source_current():
            raise ProviderConfigurationError("private_inventory_source_changed")
        finish_account_read(self, session, account, health_call,
                            personal_library_outcome(rows, account))
        with measure("catalog_mirror_ms"):
            result["library"] = self._mirror_remote_results(rows, identity_id=account.identity_id)
    if deep:
        with measure("catalog_scan_ms"):
            result["catalog_scan"] = self.catalog_scan()
    return result


def _run_observed_canonical_convergence(
    self, account: Account, admitted_snapshots: list, *,
    admitted_epoch: int, sync_lease: InterProcessLock,
    cancelled_for_rights: Callable[[], bool],
) -> dict[str, int] | None:
    """Run the SAME canonical A→B executor for explicit and opening Sync.

    The caller must already hold the real global acquisition lease. Only one
    freshly admitted typed source snapshot can supply A. No legacy backup
    preference, v1 list, catalog match or opening event grants consent: the
    persisted exact SourceKey authorization and session/offers are checked by
    the original executor, under that same lock, before and after network I/O.
    """
    if (type(admitted_snapshots) is not list or len(admitted_snapshots) != 1
            or type(sync_lease) is not InterProcessLock
            or sync_lease._handle is None
            or sync_lease.path.resolve() != acquisition_lock_file().resolve()):
        return None
    from ..plugin_api import Cancelled
    # An optional provider-neutral candidate ABI is now
    # available on installed BnF/Numilog sessions. Core owns
    # its *finalization* callback; the provider never emits
    # a CompletedDelivery or OriginLink. No compatibility
    # fallback or implied consent for older sessions.
    delivery = getattr(self, "_canonical_right_delivery", None)
    consent_reader = getattr(self, "_canonical_persisted_consent", None)
    # Only the explicit source CAS ON admits a source-wide automatic loan.
    # Legacy loan ON/revision metadata remains readable, never authoritative;
    # historical switches still veto earlier exact-right grants.
    from .source_sync_consent import read_policy
    observed = admitted_snapshots[0]
    source_policy = read_policy(self.storage, observed.scope)
    canonical_on = source_policy.mode == "on"
    if (delivery is None
            and (canonical_on or callable(consent_reader))):
        from inspect import getattr_static
        try:
            candidate_session = self._session_for_account(account)
        except (AttributeError, KeyError, TypeError, ValueError):
            candidate_session = None
        if candidate_session is not None and any(
            callable(getattr_static(candidate_session, name, None))
            for name in ("downloadable_selected_delivery_candidate_runtime_guarded",
                         "downloadable_selected_delivery_candidate_guarded",
                         "downloadable_selected_delivery_candidate",
                         "rights_selected_delivery_candidate")
        ):
            from .canonical_selected_delivery import complete_selected_delivery
            delivery = lambda key, offer: complete_selected_delivery(
                self, account, candidate_session, key, offer,
                library_root=self.library_dir(), shared_lock=sync_lease,
                # Late-bound: execute_admitted_convergence calls this only
                # after current_consent is defined and the offer is admitted.
                # Plugins receive it only via the explicit guarded candidate ABI.
                consent_still_current=lambda: current_consent(key),
            )
    if (callable(delivery)
            and (canonical_on or callable(consent_reader))):
        from .convergence_execution import execute_admitted_convergence
        from .source_convergence import SourceKey
        from .source_auto_consent_bridge import (
            consent_generation, consent_generation_in_transaction,
        )
        # Keep a source epoch for revocation and ABA, never an old ON grant.
        frozen_epoch = consent_generation(self.storage, admitted_snapshots[0].scope)
        # An explicitly configured source-wide policy adds a second,
        # independently revocable generation fence. Legacy unset sources
        # retain their existing exact-right permission checks.
        if source_policy.configured and source_policy.mode != "on":
            # A revoked/invalid whole-source policy withholds every observed
            # resource. Never invent one pending item for an empty inventory.
            # This is pure accounting: no selected offers or provider GET.
            withheld = len(admitted_snapshots[0].rights)
            return {status: (withheld if status == "pending" else 0)
                    for status in ("downloaded", "recovered", "present_attested",
                                   "pending", "blocked", "failed", "cancelled",
                                   "skipped_archived", "inactive")}
        admitted_source_revision = (
            source_policy.revision if source_policy.mode == "on" else None
        )

        try:
            consent = (consent_reader(account)
                       if callable(consent_reader) and not canonical_on
                       else frozenset())
        except Exception:
            # A consent backend exception may serialize private credentials.
            # Deny delivery and publish a closed, scope-free diagnostic.
            logging.getLogger("cifereca").warning(
                "TRACE canonical Sync code=canonical_consent_read_failed"
            )
            consent = frozenset()
        if type(consent) is not frozenset or any(
            type(source) is not SourceKey for source in consent
        ):
            consent = frozenset()

        # An unchanged final boolean is insufficient: a new source-wide
        # consent generation must not revive an old signed/one-use delivery.
        def epoch_current(key: SourceKey) -> bool:
            return (
                frozen_epoch not in {"unavailable", "invalid"}
                and key.scope == admitted_snapshots[0].scope
                and consent_generation(self.storage, key.scope) == frozen_epoch
            )

        def current_consent(key: SourceKey) -> bool:
            # Re-admission on every offer, GET and post-GET boundary.
            if not epoch_current(key):
                return False
            if admitted_source_revision is not None:
                fresh_policy = read_policy(self.storage, key.scope)
                if (fresh_policy.mode != "on"
                        or fresh_policy.revision != admitted_source_revision):
                    return False
            if admitted_source_revision is not None:
                # The source-wide ON grant is not an authorization per right.
                # The offer/snapshot still independently gates availability.
                return key.scope == admitted_snapshots[0].scope
            latest = consent_reader(account)
            return (type(latest) is frozenset
                    and key in latest
                    and all(type(x) is SourceKey for x in latest)
                    and epoch_current(key))

        existing_publication_guard = getattr(
            self, "_canonical_publication_consent_current", None,
        )

        def publication_consent(db, key: SourceKey) -> bool:
            # Execute in publisher's BEGIN IMMEDIATE, not a stale read.
            if (
                frozen_epoch in {"unavailable", "invalid"}
                or key.scope != admitted_snapshots[0].scope
                or consent_generation_in_transaction(db, key) != frozen_epoch
            ):
                return False
            if admitted_source_revision is not None:
                from .source_sync_consent import policy_in_transaction
                current_policy = policy_in_transaction(db, key.scope)
                if (current_policy.mode != "on"
                        or current_policy.revision != admitted_source_revision):
                    return False
            return (existing_publication_guard(db, key)
                    if callable(existing_publication_guard) else True)

        # The optional selected-offer preflight is permitted
        # only under the already held lock, exact persisted
        # consent and the registered Core delivery route.
        # It returns A only; the executor still owns all GET,
        # receipt, revalidation and atomic B publication.
        from .canonical_selected_offers import qualify_selected_offers
        session = self._session_for_account(account)
        root = self.library_dir()
        with presence_phase(self, account, "offer_preflight"):
            qualified_snapshot = qualify_selected_offers(
                self, account, session, admitted_snapshots[0],
                admitted_epoch=admitted_epoch, shared_lock=sync_lease,
                library_root=root, persisted_consent=(None if admitted_source_revision is not None else consent),
                consent_still_current=current_consent,
                expected_source_policy_revision=admitted_source_revision,
                cancelled=cancelled_for_rights,
            )
        with presence_phase(self, account, "execution"):
            outcomes = execute_admitted_convergence(
                self, account, session, qualified_snapshot,
                admitted_epoch=admitted_epoch,
                shared_lock=sync_lease, library_root=root,
                persisted_consent=(None if admitted_source_revision is not None else consent),
                consent_still_current=current_consent,
                deliver=delivery, cancelled=cancelled_for_rights,
                publication_guard=publication_consent,
                expected_source_policy_revision=admitted_source_revision,
            )
        counts = {
            status: sum(row.status == status for row in outcomes)
            for status in ("downloaded", "recovered", "present_attested",
                           "pending", "blocked", "failed", "cancelled", "skipped_archived", "inactive")
        }
        return counts


def synchronize_account_source(self, account: Account, *, deep: bool=False, control: Any=None, inventory_only: bool=False) -> dict[str, Any]:
    from .public_provider_diagnostics import registered_public_provider_id
    from ..plugin_api import Cancelled
    if type(inventory_only) is not bool:
        raise ValueError("invalid_inventory_only_mode")
    started = time.monotonic()
    timings: dict[str, int] = {}

    def observe(phase, status, code, result=None):
        try:
            provider = registered_public_provider_id(self.registry, account.provider_id)
            self.diagnostics.add_core_source_sync(
                provider, phase=phase, status=status, code=code,
                duration_ms=(max(0, int((time.monotonic() - started) * 1000))
                             if phase == "completed" else None), counts=result,
                timings=timings if phase == "completed" else None,
            )
        except Exception:
            pass  # telemetry is optional and never changes the sync outcome

    observe("start", "running", "source_sync_started")
    try:
        # Source synchronization is also a library writer. Serialize it
        # with maintenance destruction and opening/Kobo acquisition across
        # processes; never wait for the lock on a caller/UI thread.
        with timing_scope(timings), ExitStack() as locks:
            with measure("lock_acquire_ms"):
                sync_lease = locks.enter_context(
                    InterProcessLock(acquisition_lock_file())
                )
            with measure("locked_work_ms"):
                # The optional provider scope is strictly one source Sync,
                # including its legacy library mirror and typed A observation.
                # Providers without this contract retain their original path.
                # Never use a TTL cache of personal rights across Sync runs.
                source_session = None
                if self.sync_source_enabled(account):
                    source_session = self._sessions.get(
                        self._session_key(account.provider_id, account.credential_id),
                    )
                    if (source_session is not None and getattr_static(
                            source_session, "source_sync_inventory", None,
                    ) is not None):
                        source_batch = getattr(source_session, "source_sync_inventory")
                        if not callable(source_batch):
                            raise ProviderConfigurationError("source_inventory_batch_invalid")
                        locks.enter_context(source_batch(account))
                locks.enter_context(capture_explicit_loan_inventory(
                    self, account, source_session,
                    enabled=not deep and not inventory_only,
                ))
                # Only Core's dedicated scheduled entry point can select the
                # inventory implementation; public LibraryService signatures
                # remain unchanged. No mutable ambient "inventory mode".
                implementation = (
                    self._synchronize_account_source_inventory_impl
                    if inventory_only else self._synchronize_account_source_impl
                )
                try:
                    result = implementation(account, deep=deep, control=control)
                except ProviderConfigurationError:
                    # Only a provider-owned *typed* expiry signal from this
                    # exact disconnected session can authorize one new
                    # interactive CAS connection. No retry on generic 302,
                    # timeout, invalid loan rows, or another source.
                    # The original public Sync already owns the acquisition
                    # lock, so this cannot launch a parallel refresh.
                    from .provider_sessions import (
                        reconnect_expired_configured_source_once,
                    )
                    rebound = (
                        reconnect_expired_configured_source_once(
                            self, account, source_session,
                        )
                        if source_session is not None else None
                    )
                    if rebound is None:
                        raise
                    account = rebound
                    # ONE retry only; any failure here propagates to the
                    # existing broker's closed failure path, no loop.
                    result = implementation(account, deep=deep, control=control)
                if result.get("status") != "skipped":
                    # #3171: one optional typed A read and verified B plan
                    # within the existing source Sync's acquisition lock.
                    from .canonical_sync_stage import observe_canonical_rights_in_sync

                    def cancelled_for_rights() -> bool:
                        if control is not None:
                            check = getattr(control, "check_cancelled", None)
                            if callable(check):
                                check()
                        return False

                    admitted_epoch = source_context_epoch(self)
                    admitted_snapshots = []
                    # #2433: only the opted-in, post-persistence typed read
                    # can supply A. No scheduled/deep or offer/content reuse.
                    # Retain separate wall times, not inferred HTTP counts.
                    with (offer_explicit_loan_read(self, account),
                          measure("canonical_resources_ms"),
                          presence_phase(self, account, "observation")):
                        canonical = observe_canonical_rights_in_sync(
                            self, account, cancelled=cancelled_for_rights,
                            snapshot_sink=admitted_snapshots.append,
                        )
                    if canonical is not None:
                        result["canonical_rights"] = canonical
                        if canonical["status"] != "success":
                            # A partial or failed source is not proof of
                            # complete refresh or of any negative right.
                            result["status"] = "partial"

                    # Scheduled discover/rights refresh must not run any
                    # selected-offer, content GET, ADEPT or canonical B work.
                    # This restriction is independent of a source's ON policy.
                    counts = (None if inventory_only else
                        _run_observed_canonical_convergence(
                            self, account, admitted_snapshots,
                            admitted_epoch=admitted_epoch, sync_lease=sync_lease,
                            cancelled_for_rights=cancelled_for_rights,
                        )
                    )
                    if (not inventory_only and counts is None
                            and canonical is not None
                            and canonical.get("pending", 0) > 0):
                        # An optional delivery ABI may be absent. Its absence
                        # cannot turn the known unsatisfied A→B plan into PASS.
                        result["status"] = "partial"
                    if counts is not None:
                        result["canonical_execution"] = counts
                        if counts["cancelled"]:
                            raise Cancelled("canonical_sync_cancelled")
                        # Inventory success does not finish A→B while a right
                        # still awaits an offer/consent. This is not an error.
                        if counts["failed"] or counts["blocked"] or counts["pending"]:
                            result["status"] = "partial"
                        if counts["downloaded"]:
                            result["files_materialized"] = (
                                int(result.get("files_materialized") or 0)
                                + counts["downloaded"]
                            )
        outcome = (
            "skipped" if result.get("status") == "skipped"
            else "partial" if result.get("status") == "partial"
            else "success"
        )
        raw_reason = result.get("reason")
        reason = (raw_reason if type(raw_reason) is str
                  and raw_reason in {"source_disabled"} else "")
        self._record_action(
            account.identity_id, "synchronization", outcome,
            provider_id=account.provider_id, facts={
                "deep": bool(deep), "reason": reason,
            },
        )
        observe("completed", outcome, {
            "skipped": "source_disabled",
            "partial": "source_sync_partial",
            "success": "source_sync_complete",
        }[outcome], result)
        return result
    except LockBusyError as exc:
        observe("completed", "failed", "operation_busy")
        self._record_action(account.identity_id, "synchronization", "failed", provider_id=account.provider_id, facts={"deep": bool(deep), "error": "operation_busy"})
        raise ProviderConfigurationError("Synchronisation ou maintenance de la bibliothèque déjà en cours") from exc
    except Exception as exc:
        # Cancellation must be recorded as cancellation in BOTH the source
        # event and the action history, never counted as a provider failure.
        outcome = "cancelled" if isinstance(exc, Cancelled) else "failed"
        code = "source_sync_cancelled" if outcome == "cancelled" else "source_sync_failed"
        observe("completed", outcome, code)
        self._record_action(
            account.identity_id, "synchronization", outcome,
            provider_id=account.provider_id,
            facts={"deep": bool(deep), "error": code},
        )
        raise


def _opening_failed_configured_connections(self, identity_id: str, *, providers=None) -> int:
    """An unconnected configured source has no Account, but is not success.

    Scope by persisted identity and connection key. Do not fabricate a
    borrower, source entitlement or acquisition authorization on failure.
    """
    errors = getattr(self, "_session_errors", None)
    if type(errors) is not dict or not errors:
        return 0
    try:
        rows = self.config.provider_accounts(enabled_only=True)
        default_identity = self.identities[0].identity_id
    except (AttributeError, IndexError, TypeError, KeyError):
        return 0
    count = 0
    for row in rows:
        if type(row) is not dict:
            continue
        owner = str(row.get("identity_id") or default_identity)
        if owner != identity_id:
            continue
        provider = str(row.get("provider") or "").strip().lower()
        credential = str(row.get("id") or "").strip()
        if not provider or not credential:
            continue
        key = self._session_key(provider, credential)
        if key in errors and getattr(self._sessions.get(key), "connected", False) is not True:
            count += 1
            if providers is not None:
                providers.append(provider)
    return count


def _run_opening_with_lease(self, lock, *, progress, deep, batch=None):
    """The existing exclusive phase remains the only writer/executor."""
    self._opening_library_loan_receipts = ()
    lease_token = _OPENING_CANONICAL_LEASE.set(lock)
    batch_token = _OPENING_LOAN_READ_BATCH.set(batch)
    try:
        with ExitStack() as inventory_stack:
            stack_token = _OPENING_SOURCE_INVENTORY_STACK.set(inventory_stack)
            leases_token = _OPENING_SOURCE_INVENTORY_LEASES.set([])
            try:
                return self._opening_sync_locked(progress=progress, deep=deep)
            finally:
                _OPENING_SOURCE_INVENTORY_LEASES.reset(leases_token)
                _OPENING_SOURCE_INVENTORY_STACK.reset(stack_token)
    finally:
        _OPENING_LOAN_READ_BATCH.reset(batch_token)
        _OPENING_CANONICAL_LEASE.reset(lease_token)


def _record_opening_mission_terminal(mission_ref, *, deep, status, result=None):
    """Observe the terminal execution, not a verdict of all business phases."""
    if mission_ref is None:
        return
    try:
        from ..diagnostic_task_context import diagnostic_task_reference
        from ..diagnostics import _core_journal_record

        fields = {
            "schema_version": 1,
            "operation_kind": "opening_sync",
            "phase": "mission_terminal",
            "mission_ref": mission_ref,
            "scope_kind": "opening_mission",
            "account_scope": "not_attested",
            "execution_status": status,
            "mode": "deep" if deep else "fast",
            "identity_coverage": "unknown",
            "mirror_status": "unknown",
            "adept_coverage": "not_attested",
        }
        if status == "returned" and type(result) is dict:
            rows = result.get("identities")
            if type(rows) is list and len(rows) <= 64:
                counts = dict.fromkeys(("success", "partial", "failed", "cancelled", "unknown"), 0)
                for row in rows:
                    value = row.get("status") if type(row) is dict else None
                    counts[value if type(value) is str and value in counts else "unknown"] += 1
                fields["identity_counts"] = counts
                fields["identity_coverage"] = "returned_rows"
            mirror = result.get("catalog_mirror")
            value = mirror.get("status") if type(mirror) is dict else None
            if type(value) is str and value in (
                "inventory_only", "partial", "failed", "blocked", "not_run", "unknown",
            ):
                fields["mirror_status"] = value
            complete = result.get("library_projection_complete")
            if type(complete) is bool:
                fields["library_projection_complete"] = complete
        reference = diagnostic_task_reference()
        if reference is not None:
            fields["task_ref"] = reference
        label = {
            "returned": "terminée (résultat métier distinct)",
            "busy": "refusée (verrou occupé)",
            "cancelled": "annulée",
            "failed": "interrompue par une erreur",
        }[status]
        message = f"Synchronisation d’ouverture · mission {label}"
        if status == "returned":
            message += f" · miroir : {fields['mirror_status']}"
        severity = (logging.ERROR if status == "failed" else logging.WARNING
                    if status != "returned" or fields["mirror_status"] in ("failed", "blocked", "partial")
                    else logging.INFO)
        logging.getLogger("cifereca").log(severity, "%s", message, extra=_core_journal_record(
            "SYNC", "opening sync mission", status, message, fields,
        ))
    except Exception:
        # Diagnostic failure cannot replace a returned result or original exception.
        pass


def opening_sync(self, progress: Callable[[dict[str, Any]], None] | None=None, *, deep: bool=False, lock_factory, lock_path) -> dict[str, Any]:
    """One opening mission, optional pure reads, then the original exclusive writer."""
    from .opening_loan_read_batch import OpeningLoanReadBatch
    from ..plugin_api import Cancelled
    path = Path(lock_path())
    try:
        mission_ref = "opening:" + uuid4().hex
    except Exception:
        mission_ref = None
    mission_token = _OPENING_MISSION_REF.set(mission_ref)
    # This reservation coalesces opening missions across processes. It is
    # never used as acquisition/publication authority. All writers and
    # physical reader handoffs still use the unchanged acquisition lock.
    try:
        with lock_factory(path.with_name("opening-sync.lock")):
            lock = lock_factory(path)
            with lock:
                self._opening_library_loan_receipts = ()
                batch = OpeningLoanReadBatch.prepare(self) if not deep else None
                if batch is None:
                    result = _run_opening_with_lease(
                        self, lock, progress=progress, deep=deep,
                    )
            if batch is not None:
                # No acquisition lock or canonical storage writer in workers.
                batch.read()
                lock = lock_factory(path)
                with lock:
                    batch.readmit(self)
                    result = _run_opening_with_lease(
                        self, lock, progress=progress, deep=deep, batch=batch,
                    )
                if isinstance(result, dict):
                    result["opening_loan_read_stage"] = batch.summary()
        for summary in result.get("identities", ()) if isinstance(result, dict) else ():
            if not isinstance(summary, dict):
                continue
            # Action events are binary: partial progress is not a successful sync.
            # Preserve the precise partial/failed state in the structured facts.
            outcome = "success" if summary.get("status") == "success" else "failed"
            self._record_action(str(summary.get("identity_id") or "") or None, "synchronization", outcome, facts={"deep": bool(deep), "status": summary.get("status"), "errors": int(summary.get("errors") or 0)})
        _record_opening_mission_terminal(mission_ref, deep=deep, status="returned", result=result)
        return result
    except LockBusyError as exc:
        _record_opening_mission_terminal(mission_ref, deep=deep, status="busy")
        raise ProviderConfigurationError("Une synchronisation automatique est déjà en cours") from exc
    except Cancelled:
        _record_opening_mission_terminal(mission_ref, deep=deep, status="cancelled")
        raise
    except Exception:
        _record_opening_mission_terminal(mission_ref, deep=deep, status="failed")
        raise
    finally:
        _OPENING_MISSION_REF.reset(mission_token)


def _opening_loan_acquisition_allowed(loan: Loan, *, session: Any = None) -> bool:
    """Opening acquisition requires an explicit capability, never a provider-ID exception.

    This is a read-only admission check, not a replacement for the detailed
    ADEPT/identity preflight in _acquire_active_loan_automatically. The
    connection and the exact borrower must still be live at the moment of
    dispatch. New providers are default-deny; only legacy Paris opts in.
    """
    if (type(loan) is not Loan or loan.medium != "digital"
            or not bool(loan.ebook_url or loan.raw) or session is None):
        return False
    try:
        caps = session.capabilities
        if not (
            getattr(session, "connected", None) is True
            and getattr(caps, "opening_loan_auto_acquisition", None) is True
            and getattr(caps, "loans", None) is True
            and getattr(caps, "digital_download", None) is True
            and loan.source_provider == session.provider_id
            and loan.source_credential == session.credential_id
            and type(loan.identity_id) is str and bool(loan.identity_id)
            and type(loan.source_account_id) is str
        ):
            return False
        # Only the installed descriptor may attest an existing borrower's
        # upstream alias. A provider name, primary flag or observed row is
        # never enough to grant opening acquisition.
        from inspect import getattr_static
        from ..providers.base import ProviderDescriptor
        from ..plugin_api.loan_inventory import (
            LoanInventoryScope, _loan_matches_scope,
        )
        descriptor = getattr_static(session, "descriptor", None)
        if descriptor is not None and type(descriptor) is not ProviderDescriptor:
            return False
        matching = []
        for account in session.accounts:
            if (type(account) is Account
                    and account.provider_id == loan.source_provider
                    and account.credential_id == loan.source_credential
                    and account.identity_id == loan.identity_id):
                scope = LoanInventoryScope.for_account(
                    account, descriptor=descriptor,
                )
                if _loan_matches_scope(loan, scope):
                    matching.append(account)
        # An ambiguous account list cannot select an acquiring borrower.
        return len(matching) == 1
    except Exception:
        return False
    return False


def _opening_loans_scoped(
    account: Account, identity_id: str, rows: Any, *, session: Any = None,
) -> bool:
    """Reject a mixed or malformed supplier batch before writing loan rights.

    An account listing may contain several upstream branches (Paris DILICOM
    and SYRACUSE), but may never carry another credential/borrower/identity.
    This is a positive-row safety gate, NOT an absence/completeness proof.
    """
    if type(account) is not Account or type(identity_id) is not str or type(rows) is not list:
        return False
    provider, credential = account.provider_id, account.credential_id
    if type(provider) is not str or not provider or type(credential) is not str or not credential:
        return False
    # Empty borrower IDs identify only an explicitly primary account.
    # An alias can be admitted only by the exact installed descriptor, never
    # by a provider name or by the contents of a borrowed item.
    if (type(account.unique_id) is not str
            or (account.unique_id == "" and account.is_primary is not True)
            or type(identity_id) is not str or not identity_id
            or account.identity_id != identity_id):
        return False
    from inspect import getattr_static
    from ..providers.base import ProviderDescriptor
    from ..plugin_api.loan_inventory import LoanInventoryScope, _loan_matches_scope
    try:
        descriptor = getattr_static(session, "descriptor", None) if session is not None else None
        if descriptor is not None and type(descriptor) is not ProviderDescriptor:
            return False
        scope = LoanInventoryScope.for_account(account, descriptor=descriptor)
    except (AttributeError, TypeError, ValueError):
        return False
    # Do not silently keep whichever conflicting upstream row happens to
    # arrive first. Opening sync deduplicates later by loan ID; without this
    # test an item/branch/expiry contradiction disappears before SQLite sees it.
    from .library_mutation import _positive_loan_identity
    seen: dict[tuple, tuple] = {}
    for loan in rows:
        if not (
            type(loan) is Loan
            and type(loan.id) is str and bool(loan.id)
            and type(loan.source_provider) is str and loan.source_provider == provider
            and type(loan.source_credential) is str and loan.source_credential == credential
            and type(loan.source_account_id) is str
            and _loan_matches_scope(loan, scope)
        ):
            return False
        key, signature = _positive_loan_identity(loan)
        if key in seen and seen[key] != signature:
            return False
        seen[key] = signature
    return True


def _complete_digital_loan_scope(
    account: Account, snapshot: Any, session: Any = None,
) -> tuple[str, str, str] | None:
    """Accept a typed negative loan observation only from an opted-in adapter.

    The provider class explicitly declares its single digital upstream.
    Missing, dynamic or malformed declarations are NOT absence evidence.
    Multiple/unknown digital branches and incomplete pagination fail closed.
    """
    from inspect import getattr_static
    from ..plugin_api.loan_inventory import (
        LoanInventoryScope, LoanInventorySnapshot,
    )
    if type(account) is not Account or session is None:
        return None
    # Do not trust an already disconnected/replaced provider session, or
    # invoke a dynamic descriptor merely to establish its claimed identity.
    if (getattr_static(session, "connected", None) is not True
            or getattr_static(session, "provider_id", None) != account.provider_id
            or getattr_static(session, "credential_id", None) != account.credential_id):
        return None
    expected = getattr_static(type(session), "loan_absence_digital_branch", None)
    if (type(expected) is not str or not 0 < len(expected) <= 64
            or not all(c.isascii() and (c.isalnum() or c in "_-")
                       for c in expected)
            or type(snapshot) is not LoanInventorySnapshot
            or snapshot.scope != LoanInventoryScope.for_account(account, descriptor=getattr_static(session, "descriptor", None))
            or snapshot.status != "success"
            or not snapshot.branch_claims_complete(expected, "digital")):
        return None
    if (any(branch.medium == "unknown" for branch in snapshot.branches)
            or {branch.upstream for branch in snapshot.branches
                if branch.medium == "digital"} != {expected}):
        return None
    if type(account.unique_id) is not str:
        return None
    if not account.unique_id:
        alias = getattr_static(
            type(session), "loan_absence_primary_account_alias", None,
        )
        if (account.is_primary is not True or type(alias) is not str
                or not 0 < len(alias) <= 64
                or not all(c.isascii() and (c.isalnum() or c in "_-")
                           for c in alias)):
            return None
        borrower = alias
    else:
        borrower = account.unique_id
    return account.provider_id, account.credential_id, borrower


def _registered_typed_loan_scope_current(
    self, account: Account, session: Any, scope: tuple[Any, ...],
) -> bool:
    """Revalidate the Core owner/epoch in addition to the provider envelope.

    A live session's credential/account can be replaced without closing the
    old Python object. The provider adapter cannot see the Core registry.
    """
    try:
        if (type(account) is not Account
                or _opening_loan_scope(self, account, session)[:5] != scope[:5]
                or account.is_primary is not scope[5]
                or getattr_static(session, "descriptor", None) is not scope[6]):
            return False
        matching = [
            row for row in self.accounts
            if type(row) is Account and (
                row.identity_id, row.provider_id,
                row.credential_id, row.unique_id,
            ) == scope[:4]
        ]
        return bool(
            len(matching) == 1 and matching[0] is account
            and self.identity_by_id(account.identity_id) is not None
            and self._sessions.get(self._session_key(
                account.provider_id, account.credential_id,
            )) is session
            and getattr_static(session, "connected", None) is True
            and (getattr_static(session, "_closed", None) is None
                 or getattr_static(session, "_closed", None) is False)
            and getattr_static(session, "provider_id", None) == scope[1]
            and getattr_static(session, "credential_id", None) == scope[2]
            and getattr(getattr(session, "capabilities", None), "loans", None) is True
            and any(
                type(reader) is Account and (
                    reader.identity_id, reader.provider_id,
                    reader.credential_id, reader.unique_id,
                ) == scope[:4]
                and reader.is_primary is scope[5]
                for reader in session.accounts
            )
            and self.sync_source_enabled(account)
        )
    except Exception:
        return False


def opening_library_loan_observation_dates(self, identity_id: str) -> dict:
    """Historical positive reads from the latest committed opening cycle.

    No entitlement, provider I/O, action authority or negative evidence.
    Only exact persisted loan coordinates can consume this receipt; an
    account/session replacement or source epoch change drops its evidence.
    """
    receipts = getattr(self, "_opening_library_loan_receipts", ())
    result = {}
    for account, session, scope, keys, observed_at in receipts:
        if (scope[0] == identity_id
                and _registered_typed_loan_scope_current(self, account, session, scope)):
            for key in keys:
                result[key] = observed_at
    if getattr(self, "_opening_library_loan_receipts", ()) is not receipts:
        return {}
    return result


def _opening_library_projection_complete(self) -> bool:
    """Only exact positively observed active loans can certify freshness.

    SourceReference A is resource evidence, not a possession certificate.
    Disabled, detached and unobserved historical rights remain descriptive.
    No extra remote calls or changes to the entitlement table.
    """
    try:
        dates = {}
        for identity in self.identities:
            dates.update(opening_library_loan_observation_dates(self, identity.identity_id))
        return all(
            row.get("entitlement_type") == "loan"
            and (row.get("identity_id"), row.get("provider_id"),
                 row.get("credential_id"), row.get("account_id"),
                 row.get("item_id"), row.get("loan_id"), row.get("expires_at")) in dates
            for row in self.storage.entitlements(state="active")
        )
    except Exception:
        return False


def _cache_validated_typed_loan_observation(
    self, account: Account, loans: list[Loan],
) -> None:
    """Match legacy positive caching after successful rights persistence.

    No remote payload is retained: raw loan evidence remains transient.
    """
    from dataclasses import asdict
    from ..services import _loan_cache_key
    rows = []
    for loan in loans:
        item = asdict(loan)
        item["raw"] = {}
        rows.append(item)
    self.storage.cache_put(
        "account", _loan_cache_key(account), rows,
        int(self.config.get("cache.dashboard_seconds", 300)),
    )
    self._record_loan_statistics(account, loans)


def _opening_source_phase_outcomes(self, accounts, outcomes, reasons, failed_connections):
    """Bounded, provider-aggregate receipt, not a new rights or retry authority.

    Source/account/identity keys stay in the local coordinator. Only a
    registered canonical provider slug and Core-owned phase codes leave it.
    Multiple accounts with identical receipts are counted, never identified.
    """
    from .public_provider_diagnostics import registered_public_provider_id

    counts = {}
    registry = getattr(self, "registry", None)

    def add(provider, status, codes):
        key = (registered_public_provider_id(registry, provider), status, tuple(sorted(codes)))
        counts[key] = counts.get(key, 0) + 1

    for account in accounts:
        source_id = self.sync_source_id(account)
        status = outcomes.get(source_id, "failed")
        codes = reasons.get(source_id, ())
        if status != "success" and not codes:
            codes = ("source_outcome_unclassified",)
        add(account.provider_id, status, codes)
    for provider in failed_connections:
        add(provider, "failed", ("connection_unavailable",))
    ordered = sorted(counts.items())
    return {
        "items": [
            {"provider_id": provider, "status": status, "reasons": list(codes), "count": count}
            for (provider, status, codes), count in ordered[:64]
        ],
        "truncated": sum(count for _, count in ordered[64:]),
    }


def _opening_identity_failure_category(exc: Exception) -> str:
    """Closed classification of the observed exception, not its causal proof."""
    from ..plugin_api import Cancelled

    cls = type(exc)
    if issubclass(cls, Cancelled):
        return "cancelled"
    if cls is ProviderConfigurationError and len(exc.args) == 1:
        if type(exc.args[0]) is str and exc.args[0] == "loan_source_scope_changed":
            return "loan_source_scope_changed"
    if issubclass(cls, ProviderConfigurationError):
        return "provider_configuration"
    if issubclass(cls, sqlite3.Error):
        return "sqlite_error"
    if issubclass(cls, OSError):
        return "os_error"
    if issubclass(cls, ValueError):
        return "value_error"
    if issubclass(cls, RuntimeError):
        return "runtime_error"
    return "unexpected_error"


def _record_opening_identity_receipt(logger, *, run_id, identity_id, status, detail):
    """Publish the persisted identity phase through the existing canonical journal."""
    from ..diagnostic_task_context import diagnostic_task_reference
    from ..diagnostics import _core_journal_record
    from .diagnostic_source_sync import CANONICAL_EXECUTION_STATUSES

    receipt = detail.get("source_phase_outcomes")
    fields = {
        "schema_version": 1,
        "operation_kind": "opening_sync",
        "phase": "identity_persisted",
        "run_ref": run_id,
        "scope_kind": "identity_run",
        "identity_id": identity_id,
        "account_scope": "not_attested",
        "source_receipt_coverage": "unknown",
    }
    mission_ref = _OPENING_MISSION_REF.get()
    if mission_ref is not None:
        fields["mission_ref"] = mission_ref
    if receipt is not None:
        fields["source_phase_outcomes"] = receipt
        fields["source_receipt_coverage"] = "truncated" if receipt["truncated"] else "retained_groups"
    if "error" in detail:
        fields["identity_failure_code"] = detail["error"]
    if "identity_failure_phase" in detail and "identity_failure_category" in detail:
        fields["identity_failure_phase"] = detail["identity_failure_phase"]
        fields["identity_failure_category"] = detail["identity_failure_category"]
    execution = detail.get("canonical_execution")
    if (type(execution) is dict and set(execution) == set(CANONICAL_EXECUTION_STATUSES)
            and all(type(count) is int and count >= 0 for count in execution.values())):
        fields["canonical_execution"] = execution
    reference = diagnostic_task_reference()
    if reference is not None:
        fields["task_ref"] = reference
    severity = {"partial": logging.WARNING, "failed": logging.ERROR}.get(status, logging.INFO)
    outcome = {"success": "réussie", "partial": "partielle", "failed": "échouée"}.get(status, "inconnue")
    message = f"Synchronisation d’ouverture · phase identité {outcome}"
    logger.log(severity, "%s", message, extra=_core_journal_record(
        "SYNC", "opening sync identity", status, message, fields,
    ))


def _opening_sync_locked(self, progress: Callable[[dict[str, Any]], None] | None=None, *, deep: bool=False, logger) -> dict[str, Any]:
    from ..brokers import SynchronizationBrokerImpl
    from ..plugin_api import Cancelled
    source_status = SynchronizationBrokerImpl(self)

    def emit(event: str, **detail: Any) -> None:
        if progress:
            try: progress({"event": event, **detail})
            except Exception: pass

    started = int(time.time())
    acsm_cleanup = self._cleanup_old_acsm_work()
    recovered = self.acquisition_reconciler.recover_interrupted()
    expired_before = self.acquisition_reconciler.realize_expired_loans()
    summaries: list[dict[str, Any]] = []
    all_loans: list[Loan] = []
    committed_loan_receipts = []
    # This is a read-only dashboard projection. Resolve an ADEPT profile
    # only for its explicitly bound identity; never enumerate every runtime
    # profile or accidentally publish another identity's profile metadata.
    for identity in self.identities:
        run_id = self.storage.sync_run_put({
            # A UUID per actual cycle preserves history across consecutive
            # runs in the same second; the stable fallback remains for other
            # older callers of Storage.sync_run_put.
            "sync_run_id": "sync:" + uuid4().hex,
            "identity_id": identity.identity_id, "scope": "opening", "status": "running", "started_at": started,
            "detail": {"label": identity.label},
        })
        emit("identity_begin", identity_id=identity.identity_id, label=identity.label)
        errors = 0; new_acquisitions = 0; attention = 0
        detail: dict[str, Any] = {
            "label": identity.label, "providers": [], "loans": 0, "realized": 0,
            "skipped_borrower_binding": 0, "skipped_cross_identity": 0,
        }
        bound_profile = str(self.storage.adept_profile_binding_get("identity", identity.identity_id) or "").strip()
        if bound_profile:
            try:
                from .diagnostic_adept import adept_read_caller
                with adept_read_caller("dashboard_opening"):
                    scoped = self.adept_profiles_for_identity(
                        identity.identity_id, profile_name=bound_profile,
                    )
                profile = scoped[0] if type(scoped) is list and len(scoped) == 1 and type(scoped[0]) is dict else None
            except Exception:
                profile = None
                self.diagnostics.add(
                    "ADEPT", "profile list for dashboard", "error",
                    detail={"code": "adept_profile_lookup_failed"},
                )
            detail["adept_profile_id"] = str((profile or {}).get("profile_id") or bound_profile)
            detail["adept_profile_name"] = str((profile or {}).get("name") or bound_profile)
            detail["adept_provisioning"] = dict((profile or {}).get("provisioning") or {})
            if profile is None:
                detail["adept_attention"] = "profile_missing"
        accounts: list[Account] = []
        # Source-level rights/discovery outcomes must not inherit failures from
        # another account of the same identity (#1346). Keep only opaque source
        # IDs in this bookkeeping; the identity-level run remains aggregate.
        source_outcomes: dict[str, str] = {}
        source_reasons: dict[str, set[str]] = {}

        def reason(source_id, code):
            source_reasons.setdefault(source_id, set()).add(code)

        # Last reached identity phase, not a new transaction or authority.
        identity_phase = "account_selection"
        try:
            loans: list[Loan] = []
            # Preserve the exact positive observation for each upstream
            # loan. A repeated ID with another edition/expiry is ambiguous,
            # never a reason to silently accept whichever page came first.
            seen_loans: dict[tuple[str, str, str, str], tuple] = {}
            provider_errors: list[dict[str, str]] = []
            # Each typed reader is pinned to the Core registry/epoch. Recheck
            # the whole staged set just before the identity-level rights write.
            typed_observations: list[tuple[Account, Any, tuple[Any, ...], list[Loan]]] = []
            typed_observed_at: dict[str, int] = {}
            identity_loan_receipts = []
            complete_by_source: dict[str, tuple[str, str, str]] = {}
            accounts = sorted(
                [a for a in self.accounts_for_identity(identity.identity_id) if self.sync_source_enabled(a)],
                key=lambda a: (a.provider_id, a.credential_id, a.unique_id),
            )
            identity_phase = "source_coordination"
            for account in accounts:
                source_id = self.sync_source_id(account)
                # A provider exception leaves this source failed, never successful.
                source_outcomes[source_id] = "failed"
                failure_phase = "loan_source_failed"
                provider = account.provider_id
                if provider not in detail["providers"]:
                    detail["providers"].append(provider)
                try:
                    loan_started = time.monotonic()
                    logger.info("TRACE loans sync begin")
                    session = self._sessions.get(
                        self._session_key(account.provider_id, account.credential_id),
                    )
                    typed_scope = _opening_loan_scope(self, account, session)
                    # One observation boundary, with v1 adapted to partial
                    # by the public Plugin API, never by the Core facade.
                    try:
                        read_batch = _OPENING_LOAN_READ_BATCH.get()
                        staged_read = read_batch is not None and read_batch.contains(account)
                        if staged_read:
                            snapshot = read_batch.consume(self, account, session)
                            account_loans = list(snapshot.loans)
                        else:
                            snapshot, account_loans = _sync_loan_inventory_observation(
                                self, account, session, scope=typed_scope,
                            )
                    finally:
                        _record_opening_observation_timing(
                            detail, "loan_inventory", loan_started,
                        )
                    logger.info(
                        "TRACE loans sync end count=%s dt=%.3fs",
                        len(account_loans), time.monotonic() - loan_started,
                    )
                    if not _opening_loans_scoped(
                        account, identity.identity_id, account_loans, session=session,
                    ):
                        # Do not persist any row from an ambiguous account batch;
                        # avoid displaying or logging provider-controlled details.
                        raise ProviderConfigurationError("loan_source_scope_mismatch")
                    if snapshot is not None and not _registered_typed_loan_scope_current(
                        self, account, session, typed_scope,
                    ):
                        raise ProviderConfigurationError("loan_source_scope_changed")
                    # A v1 loans() list has NO verified branch/pagination
                    # coverage. Reading last_loan_errors (a mutable producer
                    # side channel) cannot prove completion, even when empty.
                    # Do not consult it. Personal-library-only providers are
                    # unaffected: they have no loan inventory to classify.
                    legacy_unverified = (
                        snapshot is not None and snapshot.status == "partial"
                        and snapshot.reason_code == "legacy_unverified"
                    )
                    provider_partial = (
                        snapshot is not None and snapshot.status == "partial"
                    )
                    # Deliberately reduced coverage is not a provider error,
                    # but must not be reported as a complete source inventory.
                    inventory_partial = provider_partial or staged_read
                    if staged_read and not provider_partial:
                        reason(source_id, "loan_detached_positive_only")
                    if provider_partial:
                        reason(source_id, "loan_legacy_unverified" if legacy_unverified else "loan_partial_failure")
                        # Unknown v1 coverage is not a *provider error*: do
                        # not inflate failure counts (or blame an acquisition).
                        # It still makes this source and identity incomplete.
                        if not legacy_unverified:
                            errors += 1
                        provider_errors.append({
                            "code": (
                                "loan_legacy_unverified" if legacy_unverified
                                else "loan_partial_failure"
                            ),
                        })
                        logger.warning(
                            "TRACE loans sync partial code=%s",
                            "loan_legacy_unverified" if legacy_unverified
                            else "loan_partial_failure",
                        )
                    # Stage this WHOLE account before accepting any row. If
                    # page N contradicts page 1, mark the account failed but
                    # retain independent successful accounts. A partial
                    # supplier response cannot prove negative loan status.
                    additions: dict[tuple[str, str, str, str], tuple] = {}
                    accepted: list[Loan] = []
                    for loan in account_loans:
                        key = (
                            loan.source_provider, loan.source_credential,
                            loan.source_account_id, loan.id,
                        )
                        signature = (
                            loan.provider, loan.medium, loan.record_id or loan.id,
                            loan.due_at, loan.document_type,
                        )
                        previous = (
                            additions[key] if key in additions else
                            seen_loans.get(key)
                        )
                        if previous is not None:
                            if previous != signature:
                                raise ProviderConfigurationError("loan_source_duplicate_conflict")
                            continue
                        additions[key] = signature
                        accepted.append(loan)
                    seen_loans.update(additions)
                    loans.extend(accepted)
                    if snapshot is not None:
                        typed_observations.append(
                            (account, session, typed_scope, list(account_loans)),
                        )
                        if not legacy_unverified:
                            typed_observed_at[source_id] = (
                                read_batch.observed_wall_at(account)
                                if staged_read else int(time.time())
                            )
                        # Detached reads are positive-only. No branch absence
                        # or old delivery offer crosses this new boundary.
                        complete_scope = (None if staged_read else
                                          _complete_digital_loan_scope(account, snapshot, session))
                        if complete_scope is not None and not inventory_partial:
                            complete_by_source[source_id] = complete_scope

                    # The one source-scoped context also covers the *later*
                    # mirror_personal_libraries() call. No rights are cached
                    # across opening runs, and a different/changed owner cannot
                    # borrow a previously observed manifest.
                    failure_phase = "source_inventory_failed"
                    inventory_stack = _OPENING_SOURCE_INVENTORY_STACK.get()
                    if (inventory_stack is not None and session is not None
                            and getattr(getattr(session, "capabilities", None),
                                        "personal_library", None) is True
                            and getattr_static(session, "source_sync_inventory", None)
                            is not None):
                        from .private_inventory_binding import private_inventory_binding_current
                        opening_source_epoch = source_context_epoch(self)
                        if not private_inventory_binding_current(
                            self, account, session, scope=(
                                account.identity_id, account.provider_id,
                                account.credential_id, account.unique_id,
                            ), epoch=opening_source_epoch,
                        ):
                            raise ProviderConfigurationError(
                                "private_inventory_source_unbound"
                            )
                        batch = getattr(session, "source_sync_inventory")
                        if not callable(batch):
                            raise ProviderConfigurationError(
                                "source_inventory_batch_invalid"
                            )
                        inventory_stack.enter_context(batch(account))
                        leases = _OPENING_SOURCE_INVENTORY_LEASES.get()
                        if leases is not None:
                            leases.append((
                                account, session, (
                                    account.identity_id, account.provider_id,
                                    account.credential_id, account.unique_id,
                                ), opening_source_epoch,
                            ))

                    # #3171: opening Sync consumes the same optional A
                    # reader and verifies B with the exact canonical Core
                    # phase used by explicit source Sync. No additional
                    # reconciliation orchestration or automatic delivery
                    # permissions are invented by the startup path.
                    failure_phase = "canonical_rights_observation_failed"
                    from .canonical_sync_stage import observe_canonical_rights_in_sync
                    admitted_epoch = source_context_epoch(self)
                    admitted_snapshots = []
                    rights_started = time.monotonic()
                    try:
                        # A typed, exact, complete loan read may be projected
                        # into canonical rights *within this single account's
                        # opening phase* if its provider explicitly supports
                        # a read-only projection. No state survives this with,
                        # and independent loan/borrow/download reads stay fresh.
                        from .same_cycle_loan_inventory import opening_scoped_loan_inventory
                        detached_projection = (
                            staged_read
                            and getattr_static(session,
                                "opening_detached_loan_inventory_projection", False) is True
                            and callable(getattr_static(session,
                                "downloadable_resource_snapshot_from_loan_inventory", None))
                        )
                        with opening_scoped_loan_inventory(
                            self, account, session,
                            snapshot if not staged_read or detached_projection else None,
                            admission_current=(
                                lambda: read_batch.commit_current(self, account, session)
                            ) if detached_projection else None,
                        ), presence_phase(self, account, "observation"):
                            canonical = observe_canonical_rights_in_sync(
                                self, account, snapshot_sink=admitted_snapshots.append,
                            )
                    finally:
                        _record_opening_observation_timing(
                            detail, "canonical_resources", rights_started,
                        )
                    if canonical is not None:
                        rights_detail = detail.setdefault("canonical_rights", {
                            "sources": 0, "observed": 0,
                            "present_attested": 0, "source_references_changed": 0,
                        })
                        for field in ("observed", "present_attested",
                                      "source_references_changed"):
                            rights_detail[field] += canonical[field]
                        rights_detail["sources"] += 1
                        if canonical["status"] != "success":
                            inventory_partial = True
                            reason(source_id, "canonical_rights_observation_failed"
                                   if canonical["status"] == "failed" else "canonical_rights_incomplete")
                        if canonical["status"] == "failed":
                            errors += 1
                            provider_errors.append({
                                "code": "canonical_rights_observation_failed",
                            })
                    # The outer opening Sync already holds the global lock.
                    # Never acquire it a second time or create a parallel
                    # materialization/reconciliation worker. Older providers
                    # and accounts without exact persisted consent remain
                    # inventory-only, with zero selected-offer or candidate GET.
                    failure_phase = "canonical_execution_failed"
                    counts = _run_observed_canonical_convergence(
                        self, account, admitted_snapshots,
                        admitted_epoch=admitted_epoch,
                        sync_lease=_OPENING_CANONICAL_LEASE.get(),
                        cancelled_for_rights=lambda: False,
                    )
                    if (counts is None and canonical is not None
                            and canonical.get("pending", 0) > 0):
                        inventory_partial = True
                        reason(source_id, "canonical_pending")
                    if counts is not None:
                        completed = detail.setdefault("canonical_execution", {
                            status: 0 for status in counts
                        })
                        for key, count in counts.items():
                            completed[key] += count
                        if counts["cancelled"]:
                            raise Cancelled("canonical_opening_cancelled")
                        # Keep pending convergence visible without inflating
                        # provider errors or changing any source right.
                        if counts["blocked"] or counts["failed"] or counts["pending"]:
                            inventory_partial = True
                            for field, code in (("blocked", "canonical_blocked"),
                                                ("failed", "canonical_execution_failed"),
                                                ("pending", "canonical_pending")):
                                if counts[field]:
                                    reason(source_id, code)
                        new_acquisitions += counts["downloaded"]
                    source_outcomes[source_id] = (
                        "partial" if inventory_partial else "success"
                    )
                except Exception:
                    source_outcomes[source_id] = "failed"
                    reason(source_id, failure_phase)
                    errors += 1
                    provider_errors.append({"code": "loan_source_failed"})
                    # logger.exception would serialize a provider-controlled
                    # traceback, including credentials or a signed ACSM URL.
                    logger.warning("TRACE loans sync error code=loan_source_failed")
            identity_phase = "loan_sort"
            loans.sort(key=lambda row: (str(row.due_at or "9999"), row.title.casefold()))
            # A batch may be rejected atomically on a later owner collision.
            # Do not publish its uncommitted positive loans in last_loans.
            detail["loans"] = len(loans)
            if provider_errors:
                detail["provider_errors"] = provider_errors
            identity_phase = "scope_revalidation"
            # The identity batch may span multiple provider GETs. An earlier
            # typed reader must still be registered under its exact scope
            # after the last account read, before a single rights write.
            if any(
                not _registered_typed_loan_scope_current(self, account, session, scope)
                or (_OPENING_LOAN_READ_BATCH.get() is not None
                    and not _OPENING_LOAN_READ_BATCH.get().commit_current(self, account, session))
                for account, session, scope, _rows in typed_observations
            ):
                raise ProviderConfigurationError("loan_source_scope_changed")
            # Current Paris/BnF plugins still publish unknown/partial digital
            # coverage. Only an explicit exhaustive, currently bound typed
            # result authorizes a scoped missing-loan transition.
            identity_phase = "scope_selection"
            complete_scopes = {
                scope for source_id, scope in complete_by_source.items()
                if source_outcomes.get(source_id) == "success"
            }
            identity_phase = "loan_persistence"
            if complete_scopes:
                # Negative evidence uses the Core helper directly; keep the
                # LibraryService public method signature unchanged.
                from . import library_mutation
                lifecycle = library_mutation._persist_active_loans(
                    self, identity.identity_id, loans,
                    reconcile_missing=True, complete_scopes=complete_scopes,
                )
            else:
                lifecycle = self._persist_active_loans(identity.identity_id, loans)
            identity_phase = "observation_receipts"
            all_loans.extend(loans)
            for account, session, scope, observed in typed_observations:
                # Cache is a positive read optimization, never a source of
                # authority. If publication races with a logout, drop cache
                # rather than publishing an observation for the old binding.
                if _registered_typed_loan_scope_current(self, account, session, scope):
                    # The positive batch above has committed. Keep only the
                    # immutable coordinates that identify the exact stored
                    # loan, not the provider response or any download URI.
                    stamp = typed_observed_at.get(self.sync_source_id(account))
                    if stamp is not None:
                        keys = frozenset(
                            (row.identity_id, row.source_provider,
                             row.source_credential, row.source_account_id,
                             str(row.record_id or row.id), row.id, row.due_at)
                            for row in observed
                            if row.medium == "digital"
                            and (row.due_at is None or type(row.due_at) is str)
                        )
                        if keys:
                            identity_loan_receipts.append(
                                (account, session, scope, keys, stamp),
                            )
                    try:
                        _cache_validated_typed_loan_observation(self, account, observed)
                    except Exception:
                        logger.warning("TRACE typed loan cache failed code=loan_cache_unavailable")
            identity_phase = "lifecycle_summary"
            detail["realized"] = lifecycle["returned_realized"] + lifecycle["expired_realized"]
            identity_phase = "legacy_acquisition"
            for loan in loans:
                if any(
                    source_consent_configured(self, account)
                    for account in accounts
                    if _opening_loans_scoped(
                        account, identity.identity_id, [loan],
                        session=self._sessions.get(
                            self._session_key(account.provider_id, account.credential_id),
                        ),
                    )
                ):
                    # This source has one authoritative canonical ON/OFF,
                    # including OFF/invalid or a failed typed inventory.
                    # Never fall through to an independent loan acquisition.
                    continue
                # Re-resolve the currently registered provider session: an
                # earlier inventory GET may have run before disconnect/swap.
                # The admission check never invokes a provider method.
                session = self._sessions.get(
                    self._session_key(loan.source_provider, loan.source_credential)
                )
                # Cut over installed canonical producers regardless of an
                # unset policy or failed/partial A. Their legacy descriptor
                # capability is not an acquisition grant. Never interpret
                # a missing CAS revision as permission for a second executor.
                from .canonical_delivery_abi import has_complete_delivery_abi
                if has_complete_delivery_abi(session):
                    continue
                # Compatibility for pre-canonical installed Plugin API 1.x
                # producers only. No current canonical producer reaches this.
                if not _opening_loan_acquisition_allowed(loan, session=session):
                    continue
                result = self._acquire_active_loan_automatically(loan)
                if result["status"] == "complete":
                    new_acquisitions += 1
                    self._record_action(identity.identity_id, "acquisition", "success", provider_id=loan.source_provider, facts={"origin": "opening_sync"})
                elif result["status"] == "attention_required":
                    attention += 1
                    # Fixed public counters only: a completed sync task does
                    # not mean these protected loans were acquired. Keep the
                    # existing guards and their source-specific outcome intact.
                    if result.get("code") == "adept_borrower_binding_required":
                        detail["skipped_borrower_binding"] += 1
                    elif result.get("code") == "adept_loan_identity_conflict":
                        detail["skipped_cross_identity"] += 1
                    self._record_action(identity.identity_id, "acquisition", "failed", provider_id=loan.source_provider, facts={"origin": "opening_sync", "status": "attention_required"})
                elif result["status"] == "retryable_error":
                    errors += 1
                    self._record_action(identity.identity_id, "acquisition", "failed", provider_id=loan.source_provider, facts={"origin": "opening_sync", "status": "retryable_error"})
                if result["status"] in {"retryable_error", "attention_required"}:
                    # The acquiring loan belongs to one source. Do not mark
                    # healthy siblings partial because its ADEPT action failed.
                    # Reuse the same exact positive-loan scope contract
                    # used before persistence. Paris primary has
                    # Account.unique_id=="" but Loan.source_account_id=="primary";
                    # comparing raw UIDs would miss it and incorrectly mark
                    # EVERY other healthy source partial. Never infer owner
                    # solely from an identical credential or a book title.
                    affected = [
                        self.sync_source_id(account) for account in accounts
                        if _opening_loans_scoped(
                            account, identity.identity_id, [loan],
                            session=self._sessions.get(
                                self._session_key(account.provider_id, account.credential_id),
                            ),
                        )
                    ]
                    # An orphan/ambiguous loan cannot prove that any source
                    # completed its opening cycle. Be conservative.
                    exact_acquisition_source = len(affected) == 1
                    if not exact_acquisition_source:
                        affected = list(source_outcomes)
                    for source_id in affected:
                        reason(source_id, (
                            "acquisition_attention" if result["status"] == "attention_required"
                            else "acquisition_retryable"
                        ) if exact_acquisition_source else "acquisition_scope_unproven")
                        if source_outcomes.get(source_id) == "success":
                            source_outcomes[source_id] = "partial"
                    issue = {"provider": loan.source_provider, "loan_id": loan.id,
                                    "title": loan.title, "status": result["status"],
                                    "code": result.get("code"), "error": result.get("error"),
                                    "process": result.get("process", {})}
                    detail.setdefault("acquisition_errors", []).append(issue)
                    self.diagnostics.add("ACQUISITION", "loan sync", "error" if result["status"] == "retryable_error" else "warning", detail=issue, level="errors")
            identity_phase = "identity_status"
            if errors or attention or any(
                state == "partial" for state in source_outcomes.values()
            ):
                # Unknown v1 coverage is partial, not a transport error.
                # A partially successful source is not a total failure even
                # when its list contains zero entries. Provider error counts
                # need not equal the number of accounts (Paris has 2 branches).
                status = (
                    "partial" if loans or any(
                        state in ("partial", "success") for state in source_outcomes.values()
                    ) else "failed"
                )
            else:
                status = "success"
            identity_phase = "receipt_commit"
            committed_loan_receipts.extend(identity_loan_receipts)
        except Exception as exc:
            # Preserve the conservative batch verdict and the original counters.
            errors += 1; status = "failed"; detail["error"] = "opening_sync_failed"
            detail["identity_failure_phase"] = identity_phase
            detail["identity_failure_category"] = _opening_identity_failure_category(exc)
            # An identity-level persistence/coordination failure invalidates
            # confirmation of the entire batch, even when a provider replied.
            source_outcomes = {
                self.sync_source_id(account): "failed" for account in accounts
            }
            for source_id in source_outcomes:
                reason(source_id, "identity_batch_failed")
        # Failed configured connects never reach self.accounts, so an opening
        # cycle with no surviving provider sessions must not report success.
        failed_connections = []
        connection_failures = _opening_failed_configured_connections(
            self, identity.identity_id, providers=failed_connections,
        )
        if connection_failures:
            detail["connection_failures"] = connection_failures
            errors += connection_failures
            if status == "success":
                status = "partial" if accounts else "failed"
        # This is optional attribution of existing outcomes, not an
        # additional observation, source state writer or admission policy.
        try:
            detail["source_phase_outcomes"] = _opening_source_phase_outcomes(
                self, accounts, source_outcomes, source_reasons, failed_connections,
            )
        except Exception:
            logger.warning("TRACE opening source phase receipt unavailable")
        finished = int(time.time())
        self.storage.sync_run_put({
            "sync_run_id": run_id, "identity_id": identity.identity_id, "scope": "opening", "status": status,
            "started_at": started, "finished_at": finished, "new_acquisitions": new_acquisitions,
            "attention_required": attention, "errors": errors, "detail": detail,
        })
        try:
            _record_opening_identity_receipt(
                logger, run_id=run_id, identity_id=identity.identity_id, status=status, detail=detail,
            )
        except Exception:
            # A diagnostic observer must never change a persisted sync outcome.
            pass
        summary = {"identity_id": identity.identity_id, "label": identity.label, "status": status,
                   "new_acquisitions": new_acquisitions, "attention_required": attention, "errors": errors, **detail}
        summaries.append(summary)
        # GTK reads sync.source.state.*. Project each confirmed source result,
        # not the aggregate identity status (which can include other providers).
        attempted_at = datetime.fromtimestamp(started, timezone.utc).isoformat(timespec="seconds")
        for account in accounts:
            try:
                source_status.record_opening_state(
                    self.sync_source_id(account), identity_id=identity.identity_id,
                    status=source_outcomes.get(self.sync_source_id(account), "failed"),
                    attempted_at=attempted_at,
                )
            except Exception:
                # A source's provider ID and exception class are not safe
                # diagnostic strings. The persisted outcome remains failed.
                logger.warning("TRACE sync source projection failed code=source_state_projection_failed")
        emit("identity_end", **summary)

    # The personal mirror runs only *after* all opening A observations.
    # An epoch/owner/session rebind since A cannot reuse a previous private
    # snapshot. Drop the opening's entire optional batch before mirroring;
    # mirror_personal_libraries will independently revalidate and do fresh
    # requests for each still-authorized source. Never let a stale cache hit
    # cross the Core epoch fence.
    opening_leases = _OPENING_SOURCE_INVENTORY_LEASES.get()
    opening_stack = _OPENING_SOURCE_INVENTORY_STACK.get()
    if opening_leases and opening_stack is not None:
        from .private_inventory_binding import private_inventory_binding_current
        if any(not private_inventory_binding_current(
            self, lease_account, lease_session, scope=lease_scope,
            epoch=lease_epoch,
        ) for lease_account, lease_session, lease_scope, lease_epoch in opening_leases):
            opening_stack.close()
            opening_leases.clear()

    # Personal store catalog mirroring is INVENTORY ONLY (#1862). Do not
    # report an automatic local acquisition merely because a provider advertises
    # direct_download or a mirrored notice is already owned. The old Numilog
    # bulk-backup path is intentionally disabled until a separate scoped policy.
    catalog_mirror = {
        "status": "not_run", "notices_mirrored": 0, "sources_reported": 0,
        "sources_failed": 0, "sources_blocked": 0,
        "materialization": {
            "status": "not_requested", "complete": 0, "unchanged": 0,
            "skipped": 0, "blocked": 0, "failed": 0, "attention_required": 0,
        },
    }
    try:
        mirror = self.mirror_personal_libraries()
        counts = (
            list(mirror.values()) if isinstance(mirror, dict)
            and all(type(count) is int and 0 <= count <= 1_000_000
                    for count in mirror.values())
            and len(mirror) <= 1_000_000
            else None
        )
        failures = getattr(mirror, "failed_sources", 0)
        blocked = getattr(mirror, "blocked_sources", 0)
        if (
            counts is None or type(failures) is not int
            or type(blocked) is not int
            or not 0 <= failures <= 1_000_000
            or not 0 <= blocked <= 1_000_000
        ):
            catalog_mirror["status"] = "unknown"
        else:
            catalog_mirror["notices_mirrored"] = min(1_000_000, sum(counts))
            catalog_mirror["sources_reported"] = len(counts)
            catalog_mirror["sources_failed"] = failures
            catalog_mirror["sources_blocked"] = blocked
            catalog_mirror["status"] = (
                "partial" if counts and (failures or blocked)
                else "failed" if failures
                else "blocked" if blocked
                else "inventory_only"
            )
    except Exception:
        # Even an exception *class name* can be supplied by a plugin. Only
        # the closed phase code belongs in an exportable TRACE.
        catalog_mirror["status"] = "failed"
        logger.warning("TRACE catalog mirror opening error code=catalog_mirror_failed")
    emit("catalog_mirror", result=catalog_mirror)

    for identity in self.identities:
        emit("adept_inventory", identity_id=identity.identity_id, result=self._reconcile_identity_adept_inventory(identity.identity_id))
    # The opening inventory covers ALL local identities to keep their rights
    # current, but last_loans is consumed directly by the ACTIVE profile's
    # Loans GTK page. Never publish the global multi-identity union there.
    # Selecting another profile during a long opening sync is handled by
    # reading current_identity at publication, not at task submission.
    with self._search_generation_lock:
        visible_identity = getattr(self.current_identity, "identity_id", None)
        self.last_loans = sorted(
            (row for row in all_loans
             if type(row) is Loan and row.identity_id == visible_identity
             and visible_identity is not None),
            key=lambda row: (str(row.due_at or "9999"), row.title.casefold()),
        )
    if deep:
        catalog = self.catalog_scan(repair_misnamed=True)
        self.storage.metadata_set("catalog_deep_last_at", int(time.time()))
        sync_mode = "deep"
    else:
        catalog = {"mode": "fast", "filesystem_scan": "skipped", "entries": len(self.storage.catalog_entries())}
        sync_mode = "fast"
    # Publish only after the existing opening phases have completed. The
    # read side revalidates the original exact account and session scope.
    self._opening_library_loan_receipts = tuple(committed_loan_receipts)
    return {
        "started_at": started, "finished_at": int(time.time()), "recovered_interrupted": recovered,
        "expired_realized": expired_before, "identities": summaries, "catalog": catalog,
        "sync_mode": sync_mode, "acsm_cleanup": acsm_cleanup,
        "catalog_mirror": catalog_mirror,
        # A successful run is not proof of every historical remote right.
        # This is a conservative presentation-only veto, never an admission.
        "library_projection_complete": _opening_library_projection_complete(self),
    }


def _record_action(self, identity_id: str | None, action_type: str, outcome: str, *, provider_id: str='', plugin_id: str='', facts: Mapping[str, Any] | None=None) -> None:
    try:
        self.storage.action_event_put(identity_id=identity_id, action_type=action_type, outcome=outcome, provider_id=provider_id, plugin_id=plugin_id, facts=facts)
    except Exception:
        # Never reflect an action label or a SQLite exception from an
        # optional statistic into the shareable diagnostic feed.
        self.diagnostics.add("STATISTICS", "action event", "error", detail={"code": "action_event_failed"})


def _record_loan_statistics(self, account, rows, *, from_cache=False):
    key='loan_statistics:'+str(account.identity_id)
    source=hashlib.sha256(f'{account.provider_id}:{account.credential_id}:{account.unique_id}'.encode()).hexdigest()
    value={'loan_keys':sorted({hashlib.sha256(f'{source}:{row.id}'.encode()).hexdigest() for row in rows}),
           'observed_at':None if from_cache else int(time.time()),'origin':'cache' if from_cache else 'provider'}
    self.storage.metadata_json_put_item(key,source,value,only_if_missing=from_cache)

