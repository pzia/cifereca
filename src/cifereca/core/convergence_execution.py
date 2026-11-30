"""#3171: ONE Core A→B executor, for a Core-admitted snapshot under Sync lock.

This is an internal orchestration primitive, not another broker, reconciliation
tool or new permission for providers. The installed Sync must supply its
already-held acquisition lock, the account/session/epoch that admitted A,
and the prior persisted per-source acquisition consent. Provider adapters only
deliver bytes after a positive scoped offer; they never write Core SQLite.
"""
from __future__ import annotations

from .source_context import source_context_epoch

from dataclasses import dataclass
import logging
import sqlite3
from pathlib import Path
from typing import Callable, Literal

from ..locking import InterProcessLock
from ..models import Account
from ..paths import acquisition_lock_file
from ..plugin_api.downloadable_resources import RetryableContentDownload
from ..plugin_api.errors import AdeptFulfillmentNotSubmitted, Cancelled
from ..plugin_api.provider_rights_observation import (
    ProviderRightObservation, ProviderRightsSnapshot,
)
from .canonical_publication import publish_completed_acquisition
from .canonical_promotion import promote_completed_delivery, cleanup_published_staging
from .canonical_flow_trace import CanonicalFlowTrace
from .canonical_staging_stock import repair_exact_published_staging
from .canonical_postcommit_reconcile import reconcile_committed_staging
from .canonical_recovery import (
    mark_completed_delivery_published,
    record_completed_delivery_for_recovery,
    recover_completed_delivery,
)
from .convergence_verified_presence import plan_existing_verified_presence
from .source_convergence import SourceKey
from .canonical_loan_retry_guard import historical_adept_retry_blocked
from .adept_runtime_preflight import AdeptProfileUnavailable
from .canonical_adept_attempt import describe_loan_adept_attempt
from .canonical_runtime_attempt import pending_runtime_attempt
from ..plugin_api.errors import RuntimeDispatchNotSubmitted
from .loan_download_retry import (
    clear_loan_download_retry, read_loan_download_retry, record_adept_intervention,
    record_loan_download_failure,
)

_LOG = logging.getLogger("cifereca")


class CanonicalDrmUnresolved(ValueError):
    """Core final-inspection veto for a structurally valid but protected EPUB.

    A provider runtime returning success is not proof of readable final bytes.
    This exception does not authorize a GET, recovery or canonical B receipt.
    """


def _check_post_placement_duplicates(storage, *, library_root: Path,
                                     placement_id: str) -> None:
    """Checkpoint verified maintenance candidates without touching B or GET."""
    try:
        from .canonical_post_placement import (
            checkpoint_post_placement_duplicates_change,
            clear_checkpoint_if_no_duplicates,
            verified_post_placement_duplicates,
        )
        matches = verified_post_placement_duplicates(
            storage, library_root=library_root, placement_id=placement_id,
        )
        if matches:
            # Commit an advisory queue entry only after a successful B and a
            # fresh physical check. This is not a licence to retire either
            # copy: actual cleanup requires another scoped, checked transaction.
            _key, changed = checkpoint_post_placement_duplicates_change(
                storage, placement_id=placement_id,
                duplicate_placement_ids=matches,
            )
            # Repeated opening syncs may re-verify the same candidate hundreds
            # of times. A no-op advisory replay is not a NEW maintenance task.
            # Keep the durable checkpoint but avoid inflating INFO logs/counts.
            if changed:
                _LOG.info("TRACE convergence code=canonical_dedup_pending")
            else:
                _LOG.debug("TRACE convergence code=canonical_dedup_unchanged")
        else:
            # An advisory pending record must not survive indefinitely after
            # the last registered same-profile duplicate has disappeared.
            # Never clear it on an ambiguous or physically invalid keeper.
            clear_checkpoint_if_no_duplicates(
                storage, library_root=library_root, placement_id=placement_id,
            )
    except ValueError as exc:
        # Overflow is an incomplete maintenance inventory, not proof that
        # there are zero duplicates. Leave all checkpoints and B untouched.
        code = ("canonical_dedup_over_budget"
                if str(exc) == "canonical_dedup_candidates_over_budget"
                else "canonical_dedup_probe_failed")
        _LOG.warning("TRACE convergence code=%s", code)
    except Exception:
        # A separate maintenance failure cannot turn verified B into a failed
        # acquisition, revoke its OriginLink or authorize re-download.
        _LOG.warning("TRACE convergence code=canonical_dedup_probe_failed")


@dataclass(frozen=True, slots=True)
class CompletedDelivery:
    """Final bytes explicitly bound to the exact admitted right and offer.

    The receipt is issued after completed delivery, not copied from an A
    observation or reconstructed by finding a same-title local file.
    """
    source: SourceKey
    delivery_offer_id: str
    path: Path
    final_sha256: str
    receipt_ref: str
    adept_receipt_ref: str = ""
    adept_attempt_id: str = ""  # ephemeral Core witness, not provider data
    runtime_attempt_id: str = ""  # exact unqualified runtime dispatch witness


OutcomeStatus = Literal[
    "present_attested", "downloaded", "recovered", "pending", "blocked", "failed", "cancelled", "skipped_archived", "inactive",
]


@dataclass(frozen=True, slots=True)
class ConvergenceOutcome:
    source: SourceKey
    status: OutcomeStatus
    reason: str
    artifact_id: str = ""
    placement_id: str = ""


def _source_policy_generation_current(storage, scope, expected_revision: str) -> bool:
    """Fail closed when a source grant was revoked or renewed after admission."""
    from .source_sync_consent import read_policy
    try:
        policy = read_policy(storage, scope)
        return policy.mode == "on" and policy.revision == expected_revision
    except Exception:
        _LOG.warning("TRACE convergence code=canonical_source_policy_lookup_failed")
        return False


def execute_admitted_convergence(
    service,
    account: Account,
    session: object,
    snapshot: ProviderRightsSnapshot,
    *,
    admitted_epoch: int,
    shared_lock: InterProcessLock,
    library_root: Path,
    persisted_consent: frozenset[SourceKey] | None,
    consent_still_current: Callable[[SourceKey], bool],
    deliver: Callable[[SourceKey, ProviderRightObservation], CompletedDelivery],
    cancelled: Callable[[], bool] = lambda: False,
    publication_guard: Callable[[sqlite3.Connection, SourceKey], bool] | None = None,
    expected_source_policy_revision: str | None = None,
    explicitly_confirmed_once: bool = False,
    explicit_entitlement_id: str | None = None,
    explicit_offer_id: str | None = None,
) -> tuple[ConvergenceOutcome, ...]:
    """Execute the authorized part of the same Sync; no second remote read.

    This method is deliberately inaccessible from plugin_api. Its Core caller
    must already have obtained the *single* typed snapshot from the selected
    session and admitted the exact offer/consent under the same lock. An offer
    in A alone is never authorization, and an uncertain local bibliographic
    candidate never vetoes an otherwise authorized acquisition.
    """
    if (
        type(account) is not Account
        or type(snapshot) is not ProviderRightsSnapshot
        or type(admitted_epoch) is not int
        or (persisted_consent is None and expected_source_policy_revision is None)
        or (persisted_consent is not None and type(persisted_consent) is not frozenset)
        or any(type(key) is not SourceKey for key in (persisted_consent or ()))
        or not callable(deliver) or not callable(cancelled)
        or not callable(consent_still_current)
        or (publication_guard is not None and not callable(publication_guard))
        or (expected_source_policy_revision is not None
            and (type(expected_source_policy_revision) is not str
                 or len(expected_source_policy_revision) != 32
                 or any(ch not in "0123456789abcdef"
                        for ch in expected_source_policy_revision)))
        or type(explicitly_confirmed_once) is not bool
        # Retained keyword rejects outdated callers, never reads rights.
        or explicit_entitlement_id is not None
        or (not explicitly_confirmed_once and explicit_offer_id is not None)
        or (explicitly_confirmed_once and (
            type(explicit_offer_id) is not str
            or not explicit_offer_id
            or len(explicit_offer_id) > 256
            or any(ord(c) < 32 for c in explicit_offer_id)
            or len(snapshot.rights) != 1
            or not snapshot.rights[0].delivery_attested
            or snapshot.rights[0].delivery_offer_id != explicit_offer_id
            or snapshot.rights[0].kind != "purchase"
            or persisted_consent is None
            or len(persisted_consent) != 1
            or publication_guard is None
            or expected_source_policy_revision is not None
        ))
        or not isinstance(library_root, Path)
        or type(shared_lock) is not InterProcessLock
        or not shared_lock.consumer_current()
        or shared_lock.path.resolve() != acquisition_lock_file(create=False).resolve()
    ):
        raise ValueError("convergence_core_admission_required")

    scope = snapshot.scope
    if (account.identity_id, account.provider_id, account.credential_id,
            account.unique_id) != (
                scope.identity_id, scope.provider_id,
                scope.credential_id, scope.account_id,
            ):
        raise ValueError("convergence_source_scope_mismatch")

    try:
        registered_accounts = service.accounts
        sessions = service._sessions
        initial_storage = service.storage
    except AttributeError as exc:
        raise ValueError("convergence_core_context_required") from exc

    def current_memory() -> bool:
        """No database I/O: safe inside canonical publication's SQL lock."""
        try:
            if (not shared_lock.consumer_current()
                    or source_context_epoch(service) != admitted_epoch
                    or service.accounts is not registered_accounts
                    or service._sessions is not sessions
                    or service.storage is not initial_storage):
                return False
            if (account.identity_id, account.provider_id,
                    account.credential_id, account.unique_id) != (
                        scope.identity_id, scope.provider_id,
                        scope.credential_id, scope.account_id):
                return False
            matching_accounts = [
                a for a in service.accounts if type(a) is Account
                and (a.identity_id, a.provider_id, a.credential_id, a.unique_id)
                == (scope.identity_id, scope.provider_id,
                    scope.credential_id, scope.account_id)
            ]
            if len(matching_accounts) != 1 or matching_accounts[0] is not account:
                return False
            # The Core registry alone is insufficient: a connected session
            # may silently switch its upstream borrower without replacing
            # the Python session or bumping the Core account epoch. Require
            # exactly one currently exposed upstream account for this source
            # before GET, after GET and at the SQLite publication boundary.
            session_accounts = session.accounts
            if not isinstance(session_accounts, (list, tuple)):
                return False
            if sum(
                type(candidate) is Account
                and (candidate.identity_id, candidate.provider_id,
                     candidate.credential_id, candidate.unique_id)
                == (scope.identity_id, scope.provider_id,
                    scope.credential_id, scope.account_id)
                for candidate in session_accounts
            ) != 1:
                return False
            registered = [
                candidate for candidate in sessions.values()
                if getattr(candidate, "provider_id", None) == scope.provider_id
                and getattr(candidate, "credential_id", None) == scope.credential_id
            ]
            if len(registered) != 1 or registered[0] is not session:
                return False
            return (
                service._sessions.get(service._session_key(
                    scope.provider_id, scope.credential_id,
                )) is session
                and getattr(session, "_closed", False) is False
                and getattr(session, "connected", None) is True
                and getattr(session, "provider_id", None) == scope.provider_id
                and getattr(session, "credential_id", None) == scope.credential_id
            )
        except (AttributeError, TypeError, ValueError, KeyError):
            return False

    def current() -> bool:
        """Check active SQL credential and Core source policy before I/O."""
        if not current_memory():
            return False
        try:
            # The global Sync must recheck the exact borrower, enabled
            # owner and source switch before every candidate/receipt. Do not
            # enumerate all registered accounts for every book or HTTP chunk.
            return (service.sync_source_enabled(account) is True
                    and service.storage.provider_scope_account_bound(
                        identity_id=scope.identity_id,
                        provider_id=scope.provider_id,
                        credential_id=scope.credential_id,
                        account_id=scope.account_id,
                    ))
        except (AttributeError, TypeError, ValueError, KeyError):
            return False

    def live_consent(key: SourceKey) -> bool:
        try:
            # A source-level ON grant is generation-bound. A revoked or
            # renewed grant cannot authorize a GET from a stale snapshot.
            # Legacy callers without a revision remain on their existing
            # compatibility path until their admission is migrated.
            if expected_source_policy_revision is not None:
                if not _source_policy_generation_current(
                    initial_storage, scope, expected_source_policy_revision
                ):
                    return False
            return consent_still_current(key) is True
        except Exception:
            # Revoked/malformed/unavailable consent state never grants GET.
            # The exception can carry a full private consent key or a
            # backend error containing credentials. Emit only a stable code.
            _LOG.warning("TRACE convergence code=canonical_consent_lookup_failed")
            return False

    if cancelled():
        raise Cancelled("convergence_cancelled_before_admission")
    if not current():
        raise ValueError("convergence_session_rebound")

    # Neither the Core presence probe nor a partially observed provider
    # inventory may assert local absence. Only a valid provider OriginLink
    # paired with the currently hashed target placement is satisfied.
    plan = plan_existing_verified_presence(
        initial_storage, snapshot, library_root=library_root,
    )
    plan_by_source = {decision.source: decision for decision in plan.decisions}
    results: list[ConvergenceOutcome] = []
    trace = CanonicalFlowTrace()
    for row in snapshot.rights:
        key = SourceKey(
            scope, row.edition_id, row.right_id, row.kind, snapshot.branch,
        )
        decision = plan_by_source[key]
        trace.emit(key, "observed", "ok")
        if cancelled():
            results.append(ConvergenceOutcome(key, "cancelled", "cancelled"))
            break
        if not current():
            results.append(ConvergenceOutcome(key, "blocked", "scope_rebound"))
            break
        if decision.provider_satisfied:
            trace.emit(key, "presence", "start")
            # A historical Core receipt may have been committed with its
            # staging path as the final Placement (#3909). Preserve current
            # positive presence, but relocate ONLY when the exact durable
            # source receipt and current physical SHA can both be verified.
            # Final placements do not require new authorization or any write.
            repaired = False
            if decision.placement_ids:
                trace.emit(key, "stock_recovery", "start")
            try:
                for placement_id in decision.placement_ids:
                    if repair_exact_published_staging(
                        initial_storage, source=key, placement_id=placement_id,
                        library_root=library_root, shared_lock=shared_lock,
                        context_current=current_memory,
                        consent_current=lambda: current() and live_consent(key),
                        expected_source_policy_revision=expected_source_policy_revision,
                        transaction_guard=(
                            (lambda db: publication_guard(db, key))
                            if publication_guard is not None else None
                        ),
                    ):
                        repaired = True
            except Exception as exc:
                trace.emit(key, "stock_recovery", "failed")
                # Never render arbitrary exception text: it may contain
                # paths, private account IDs, tokens or journal contents.
                # Only exact allowlisted Core error codes are diagnostic.
                safe = {
                    "canonical_stock_exact_origin_missing": "stock_origin_unproven",
                    "canonical_stock_receipt_missing_or_ambiguous": "stock_receipt_unproven",
                    "canonical_stock_account_unbound": "stock_account_unbound",
                    "canonical_stock_consent_changed": "stock_consent_changed",
                    "canonical_stock_context_or_consent_changed": "stock_consent_changed",
                    "canonical_stock_placement_unverified": "stock_placement_unverified",
                    "canonical_stock_bytes_changed": "stock_bytes_changed",
                    "canonical_stock_bytes_or_destination_changed": "stock_bytes_changed",
                    "canonical_stock_catalog_path_conflict": "stock_catalog_conflict",
                    "canonical_stock_placement_path_conflict": "stock_catalog_conflict",
                    "canonical_promotion_destination_symlink": "stock_destination_unsafe",
                    "canonical_promotion_destination_conflict": "stock_destination_conflict",
                    "canonical_promotion_sha_mismatch": "stock_bytes_changed",
                }
                code = (
                    safe.get(str(exc), "canonical_stock_repair_deferred")
                    if type(exc) is ValueError else "canonical_stock_repair_deferred"
                )
                _LOG.warning("TRACE convergence code=%s", code)
                # Stock/staging repair is post-B maintenance. A failure is
                # NOT evidence that the already-published provider OriginLink
                # or its file has vanished. Conversely the earlier B probe
                # may be stale if the repair observed changed physical bytes.
                # Re-attest this exact source after failure; never report a
                # positive presence on the strength of the old plan alone.
                try:
                    from dataclasses import replace
                    fresh = plan_existing_verified_presence(
                        initial_storage, replace(
                            snapshot, rights=(row,), status="partial",
                            coverage="partial", pagination_complete=False,
                        ), library_root=library_root,
                    )
                    still_present = (
                        len(fresh.decisions) == 1
                        and fresh.decisions[0].source == key
                        and fresh.decisions[0].provider_satisfied
                    )
                    if still_present:
                        # #3909: a historical Placement INSIDE the Core
                        # .canonical-delivery staging tree is not final B.
                        # However, another independently hashed final copy
                        # under the *same exact provider source* remains B
                        # even if the old staging receipt is unrepairable.
                        # A staging-only source must still fail closed.
                        still_present = False
                        for pid in fresh.decisions[0].placement_ids:
                            found = initial_storage.placement_get(pid)
                            if (type(found) is dict
                                    and type(found.get("path")) is str
                                    and ".canonical-delivery" not in Path(
                                        found["path"]
                                    ).parts):
                                still_present = True
                                break
                except Exception:
                    still_present = False
                if not still_present:
                    results.append(ConvergenceOutcome(key, "failed", code))
                    continue
                # Verified B survives: log deferred repair but continue
                # checking optional postcommit maintenance without a GET.
            else:
                if decision.placement_ids:
                    trace.emit(key, "stock_recovery", "ok" if repaired else "miss")
            # A crash *after* B but before marking the journal or removing
            # staging bypasses the normal recovery path on every later Sync:
            # the verified OriginLink already makes this source satisfied.
            # Repair only when the final Placement, exact Core receipt and
            # physical SHA prove the same acquisition, without a second GET.
            # Advisory maintenance must never downgrade a committed B.
            if decision.placement_ids and not repaired:
                try:
                    if current() and live_consent(key):
                        for placement_id in decision.placement_ids:
                            if reconcile_committed_staging(
                                initial_storage, source=key,
                                placement_id=placement_id,
                                library_root=library_root,
                                shared_lock=shared_lock,
                                current=lambda: current() and live_consent(key),
                                transaction_guard=(
                                    (lambda db: publication_guard(db, key))
                                    if publication_guard is not None else None
                                ),
                            ):
                                _LOG.info(
                                    "TRACE convergence code=canonical_postcommit_reconciled"
                                )
                except Exception:
                    _LOG.warning(
                        "TRACE convergence code=canonical_postcommit_deferred"
                    )
            trace.emit(key, "presence", "ok")
            # A fully verified provider presence prevents a second GET, but
            # must not skip a previously deferred, post-B duplicate probe.
            if decision.placement_ids:
                _check_post_placement_duplicates(
                    initial_storage, library_root=library_root,
                    placement_id=decision.placement_ids[0],
                )
            if current():
                try:
                    clear_loan_download_retry(initial_storage, key, shared_lock=shared_lock)
                except Exception:
                    _LOG.warning("TRACE convergence code=loan_download_retry_clear_failed")
            results.append(ConvergenceOutcome(
                key, "recovered" if repaired else "present_attested",
                "canonical_stock_relocated" if repaired else "exact_verified_origin",
            ))
            continue

        # A stale/unknown right, unsigned delivery, missing configured
        # consent or disabled source can never start a file GET or ADEPT.
        if (snapshot.status not in ("success", "partial")
                or not row.provider_attested):
            results.append(ConvergenceOutcome(key, "pending", "offer_unconfirmed"))
            continue
        if row.delivery_unavailable_reason == "archived":
            results.append(ConvergenceOutcome(key, "skipped_archived", "delivery_archived"))
            continue
        if row.state == "inactive" and row.delivery != "available":
            # Explicit archives have their own non-error counter regardless
            # of descriptive rights. Neither case permits a content GET.
            results.append(ConvergenceOutcome(key, "inactive", "right_inactive"))
            continue
        if row.delivery != "available" or not row.delivery_offer_id:
            results.append(ConvergenceOutcome(key, "pending", "delivery_unconfirmed"))
            continue
        if (persisted_consent is not None and key not in persisted_consent) or not live_consent(key):
            results.append(ConvergenceOutcome(key, "pending", "consent_unconfigured"))
            continue

        phase = "recovery"
        try:
            trace.emit(key, "recovery", "start")
            completed = recover_completed_delivery(
                initial_storage, source=key, offer_id=row.delivery_offer_id,
                library_root=library_root, shared_lock=shared_lock,
            )
            # A receipt copied verbatim from an inventory observation is
            # not independent evidence of a completed GET. Reject it before
            # journaling, otherwise a malformed record could be replayed
            # forever instead of permitting a genuinely new delivery.
            if completed is not None and completed.receipt_ref == row.evidence_ref:
                completed = None
            was_recovered = completed is not None
            trace.emit(key, "recovery", "ok" if was_recovered else "miss")
            if completed is None:
                # An outstanding historical ADEPT attention is a negative
                # retry fence, not legacy acquisition authority. A current
                # source CAS ON cannot consume the same loan again. A proven
                # completed recovery above is safe (no GET or ADEPT).
                if historical_adept_retry_blocked(
                    initial_storage, account, session, key,
                ):
                    # Diagnose only: legacy v1 cannot witness whether CLI
                    # executed. A missing canonical marker may still coexist
                    # with a historical ledger hold. Never permit replay here.
                    hold = describe_loan_adept_attempt(
                        initial_storage, key, offer_id=row.delivery_offer_id,
                    )
                    _LOG.info("TRACE convergence code=canonical_adept_hold_review state=%s",
                              hold["state"])
                    results.append(ConvergenceOutcome(
                        key, "blocked", "persisted_adept_attention",
                    ))
                    continue
                if not current() or not live_consent(key):
                    results.append(ConvergenceOutcome(
                        key, "blocked", "scope_or_consent_before_delivery",
                    ))
                    continue
                if pending_runtime_attempt(initial_storage, key):
                    results.append(ConvergenceOutcome(
                        key, "blocked", "persisted_runtime_attention",
                    ))
                    continue
                # Budget is only a negative gate. Recovery, exact B and the
                # historical one-use ADEPT fence always take precedence.
                if not explicitly_confirmed_once and read_loan_download_retry(initial_storage, key).paused:
                    reason = "loan_download_paused" if key.kind == "loan" else "download_paused"
                    results.append(ConvergenceOutcome(key, "blocked", reason))
                    continue
                phase = "delivery"
                trace.emit(key, "delivery", "start")
                completed = deliver(key, row)
            if (type(completed) is not CompletedDelivery
                    or completed.source != key
                    or completed.delivery_offer_id != row.delivery_offer_id
                    or type(completed.receipt_ref) is not str
                    or not completed.receipt_ref
                    or completed.receipt_ref == row.evidence_ref):
                raise ValueError("invalid_completed_delivery_binding")
            if not was_recovered:
                trace.emit(key, "delivery", "ok")
            # The adapter can have replaced an account, credential, session or
            # switched identity during its GET. Never publish under its old A.
            if cancelled():
                results.append(ConvergenceOutcome(key, "cancelled", "cancelled_after_get"))
                break
            if not current():
                results.append(ConvergenceOutcome(key, "blocked", "scope_rebound_after_get"))
                break
            # Revocation during a remote GET cannot be circumvented by the
            # earlier in-memory frozen consent snapshot. The Core caller owns
            # this lookup into its persisted, exact right-level preference.
            if ((persisted_consent is not None and key not in persisted_consent) or
                    not live_consent(key)):
                results.append(ConvergenceOutcome(key, "blocked", "consent_revoked_after_get"))
                break
            # Persist a *completed* delivery receipt before any canonical B
            # mutation. If publication crashes after this durable handoff,
            # retry the same authorized Sync without re-downloading.
            if not was_recovered:
                phase = "receipt"
                trace.emit(key, "receipt", "start")
                record_completed_delivery_for_recovery(
                    initial_storage, source=key,
                    offer_id=row.delivery_offer_id, completed=completed,
                    library_root=library_root, shared_lock=shared_lock,
                )
                trace.emit(key, "receipt", "ok")
            if cancelled():
                results.append(ConvergenceOutcome(key, "cancelled", "cancelled_after_receipt"))
                break
            if not current() or not live_consent(key):
                results.append(ConvergenceOutcome(key, "blocked", "scope_or_consent_after_receipt"))
                break
            # The durable receipt continues to point to original staging
            # bytes. Copy and fsync a verified final path BEFORE committing
            # B, so a crash can resume without a second GET.
            phase = "promotion"
            trace.emit(key, "promotion", "start")
            publication_path = promote_completed_delivery(
                initial_storage, source=key, completed=completed,
                library_root=library_root,
            )
            trace.emit(key, "promotion", "ok")
            if cancelled():
                results.append(ConvergenceOutcome(key, "cancelled", "cancelled_after_promotion"))
                break
            if not current() or not live_consent(key):
                results.append(ConvergenceOutcome(key, "blocked", "scope_or_consent_after_promotion"))
                break
            phase = "publication"
            trace.emit(key, "publication", "start")
            published = publish_completed_acquisition(
                initial_storage,
                library_root=library_root,
                path=publication_path,
                source=key,
                snapshot=snapshot,
                final_sha256=completed.final_sha256,
                delivery_receipt_ref=completed.receipt_ref,
                adept_receipt_ref=completed.adept_receipt_ref,
                context_current=current_memory,
                expected_source_policy_revision=expected_source_policy_revision,
                # Keep historical Core Sync call signatures identical:
                # only a genuinely explicit click supplies the new grant.
                **({
                    "explicitly_confirmed_once": True,
                    "explicit_offer_id": explicit_offer_id,
                    "explicit_staged_path": completed.path,
                } if explicitly_confirmed_once else {}),
                transaction_guard=(
                    (lambda db: publication_guard(db, key))
                    if publication_guard is not None else None
                ),
            )
            trace.emit(key, "publication", "ok")
            try:
                mark_completed_delivery_published(
                    initial_storage, source=key, offer_id=row.delivery_offer_id,
                    artifact_id=published.artifact_id, shared_lock=shared_lock,
                )
            except Exception:
                # The provider OriginLink and verified Placement, NOT the
                # operation journal, are authoritative after commit.
                _LOG.warning("TRACE convergence code=canonical_intake_state_update_failed")
            # B is now atomically committed. A targeted descriptive index
            # makes this Placement visible without waiting for a full scan.
            # An indexing failure cannot revoke the already valid provider
            # OriginLink, nor may it turn success into a second provider GET.
            try:
                from ..catalog import LocalCatalog
                indexed = LocalCatalog(initial_storage, library_root).index_path(
                    publication_path, identity_id=scope.identity_id,
                )
                if type(indexed) is not dict or indexed.get("status") != "indexed":
                    _LOG.warning(
                        "TRACE convergence code=canonical_catalog_index_deferred"
                    )
            except Exception:
                _LOG.warning("TRACE convergence code=canonical_catalog_index_failed")
            # The staged copy is no longer needed once the final Placement
            # and provider OriginLink are committed. Cleanup is deliberately
            # post-commit, advisory and cannot turn success into a new GET.
            try:
                cleanup_published_staging(
                    initial_storage, source=key, completed=completed,
                    library_root=library_root,
                )
            except Exception:
                _LOG.warning("TRACE convergence code=canonical_staging_cleanup_deferred")
            # A completed B is authoritative regardless of maintenance.
            _check_post_placement_duplicates(
                initial_storage, library_root=library_root,
                placement_id=published.placement_id,
            )
            if current():
                try:
                    clear_loan_download_retry(initial_storage, key, shared_lock=shared_lock)
                except Exception:
                    _LOG.warning("TRACE convergence code=loan_download_retry_clear_failed")
            results.append(ConvergenceOutcome(
                key,
                "recovered" if was_recovered else (
                    "downloaded" if published.changed else "present_attested"
                ),
                "canonical_delivery_recovered" if was_recovered
                else "canonical_delivery_committed",
                published.artifact_id, published.placement_id,
            ))
        except Cancelled:
            trace.emit(key, phase, "failed")
            results.append(ConvergenceOutcome(key, "cancelled", "delivery_cancelled"))
            break
        except Exception as error:
            trace.emit(key, phase, "failed")
            # The local canonical journal retains the actual exception and
            # exact source coordinates (#3132). A fixed public reason alone
            # cannot explain a runtime success without a usable Artifact.
            # Logging never retries delivery or changes the closed UI result.
            trace.failure(key, phase, error)
            # #3252/1A: preserve the existing failed terminal count and
            # never accept protected bytes as B. Only the Core's own final
            # EPUB inspection may distinguish an unresolved DRM refusal from
            # transport, runtime or structural delivery failures.
            reason = (
                "drm_unresolved"
                if phase == "delivery" and type(error) is CanonicalDrmUnresolved
                else {
                    "recovery": "canonical_recovery_failed",
                    "delivery": "canonical_delivery_failed",
                    "receipt": "canonical_receipt_failed",
                    "promotion": "canonical_promotion_failed",
                    "publication": "canonical_publication_failed",
                }[phase]
            )
            if (phase == "delivery"
                    and type(error) in (AdeptProfileUnavailable, AdeptFulfillmentNotSubmitted)
                    and not explicitly_confirmed_once and not cancelled()
                    and current() and live_consent(key)):
                reason = "canonical_adept_profile_attention"
                try:
                    record_adept_intervention(initial_storage, key, shared_lock=shared_lock)
                except Exception:
                    _LOG.warning("TRACE convergence code=download_intervention_record_failed")
            if phase == "delivery" and type(error) is RuntimeDispatchNotSubmitted:
                reason = "canonical_runtime_preflight_refused"
            runtime_held = False
            if phase == "delivery":
                try:
                    runtime_held = pending_runtime_attempt(initial_storage, key)
                except Exception:
                    # A failed marker read is not evidence of repeatability.
                    runtime_held = True
                if runtime_held and reason == "canonical_delivery_failed":
                    reason = "canonical_runtime_attention"
            if (phase == "delivery" and type(error) is RetryableContentDownload
                    and not runtime_held
                    and not explicitly_confirmed_once and not cancelled()
                    and current() and live_consent(key)
                    and not historical_adept_retry_blocked(initial_storage, account, session, key)):
                try:
                    retry = record_loan_download_failure(
                        initial_storage, key, reason=reason, shared_lock=shared_lock,
                    )
                    if retry.paused:
                        reason = "loan_download_paused" if key.kind == "loan" else "download_paused"
                except Exception:
                    _LOG.warning("TRACE convergence code=loan_download_retry_record_failed")
            results.append(ConvergenceOutcome(key, "failed", reason))
    # Every terminal result is correlated to the same ephemeral item handle.
    # Emit only after the transaction: no callback or logging can create B.
    for outcome in results:
        trace.emit(outcome.source, "terminal", outcome.status,
                   reason=outcome.reason)
    return tuple(results)
