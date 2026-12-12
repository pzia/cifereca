from __future__ import annotations
import ast
import logging
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, field
from inspect import getattr_static
from datetime import datetime, timezone
import json
import threading
from pathlib import Path
from typing import Any, Callable

from cifereca.plugin_api import AccountRef, AdeptProfileRef, AttentionRequired, HealthCheckResult, RuntimeAcquisitionCapabilities, SyncRequest, SyncResult, SyncPhaseState, SyncSourceCycleReceipt, SyncSourceRef
from .artifact_runtime import ArtifactExecutionBrokerImpl, LibraryReadBrokerImpl, LibraryMaintenanceBrokerImpl, ArtifactRoutingBrokerImpl
from .cache_runtime import CacheBrokerImpl
from .task_runtime import TaskBrokerImpl
from .core.source_materialization import MaterializationPlans

_SYNC_LOG = logging.getLogger("cifereca.sync")
# The synchronization broker is a public plugin/UI boundary: no exception,
# provider message or persisted legacy error is safe to echo verbatim.
_SYNC_PUBLIC_FAILURE = "Échec de synchronisation"
_SYNC_PUBLIC_ERRORS = frozenset({
    "", _SYNC_PUBLIC_FAILURE, "Synchronisation partielle",
    "Ouverture partielle", "Échec de synchronisation au démarrage",
})
_SYNC_PUBLIC_COUNTS = (
    "loans", "library", "owned_rights", "acquired",
    "attention_required", "errors", "warnings",
)
_SYNC_PUBLIC_STATUSES = frozenset({
    "ok", "success", "skipped", "partial", "failed", "error",
    "attention_required", "retryable_error",
})


def _loan_materialization_phase_declared(session: Any, source_caps: set[str]) -> bool:
    """Provider-neutral UI capability, never an acquisition authorization.

    A real, callable session method must accompany an explicit, opt-in
    descriptor flag; either absent/partial component fails closed.
    """
    return (
        session is not None and "loans" in source_caps
        and getattr(getattr(session, "capabilities", None),
                    "loan_auto_materialization", None) is True
        and callable(getattr_static(session, "download_digital", None))
    )


def _account_id(account: Any) -> str:
    unique = str(getattr(account, "unique_id", "") or "").strip()
    if unique:
        return unique
    provider = str(getattr(account, "provider_id", "") or "provider")
    credential = str(getattr(account, "credential_id", "") or "default")
    return f"{provider}:{credential}:primary"


def _account_ref(service: Any, account: Any) -> AccountRef:
    provider = str(getattr(account, "provider_id", "") or "")
    credential = str(getattr(account, "credential_id", "") or "")
    session = getattr(service, "_sessions", {}).get(getattr(service, "_session_key")(provider, credential)) if provider else None
    capabilities: list[str] = []
    caps = getattr(session, "capabilities", None)
    if caps is not None:
        for name in ("catalog", "loans", "history", "direct_download", "personal_library"):
            if bool(getattr(caps, name, False)):
                capabilities.append(name)
    return AccountRef(
        account_id=_account_id(account),
        identity_id=str(getattr(account, "identity_id", "") or ""),
        provider_id=provider,
        label=str(getattr(account, "display_name", "") or getattr(account, "provider_label", "") or provider),
        connected=bool(session is not None and getattr(session, "connected", False)),
        capabilities=tuple(capabilities),
        credential_id=credential,
        scope_version=2 if credential else 1,
    )


@dataclass(frozen=True, slots=True)
class ScopedCatalogSearch:
    """Read-only search facet bound to an explicit identity and source epoch."""
    service: Any
    request_scope: Any

    def searchable_providers(self):
        from .core.search_orchestration import searchable_providers
        return searchable_providers(self.service, request_scope=self.request_scope)

    def search_progressive(self, query: str, **options):
        return self.service.search_progressive_for_scope(self.request_scope, query, **options)

    def search(self, query: str, **options):
        rows = []
        summary = self.search_progressive(
            query, on_batch=lambda batch: rows.extend(batch.results), **options,
        )
        return [] if summary.cancelled else rows

    def holdings(self, item: Any, **options):
        """Descriptive availability under this reader's admitted Core scope."""
        return self.service.holdings_for_scope(self.request_scope, item, **options)

    def known_public_notices(self, query: str, **options):
        # Public C is independent of the reader but a revoked computation
        # may not continue with new queries after its source scope is gone.
        if not self.request_scope.current(self.service):
            return []
        return CatalogBrokerImpl(self.service).known_public_notices(query, **options)

    def public_c_ranking_group_key(self, item: object) -> str | None:
        """Same admitted reader/epoch; descriptive proof, not a capability."""
        if not self.request_scope.current(self.service):
            return None
        from .core.notice_c_recommendation_known import public_c_ranking_group_key
        key = public_c_ranking_group_key(item, identity_id=self.request_scope.identity_id)
        return key if self.request_scope.current(self.service) else None


@dataclass(slots=True)
class CatalogBrokerImpl:
    service: Any

    def for_identity(self, identity_id: str) -> ScopedCatalogSearch:
        from .core.search_orchestration import capture_search_read_scope
        return ScopedCatalogSearch(self.service, capture_search_read_scope(self.service, identity_id))

    def search(self, query: str, **options: Any): return self.service.search(query, **options)
    def search_progressive(self, query: str, *, on_batch: Callable[[Any], None], control: Any = None, **options: Any):
        return self.service.search_progressive(query, on_batch=on_batch, control=control, **options)
    def holdings(self, item: Any, **options: Any): return self.service.holdings(item, **options)
    def searchable_providers(self): return self.service.searchable_providers()
    def catalog_entries(self, **options: Any): return self.service.catalog_entries(**options)
    def library_documentary_audit(self, *, identity_id: str, kind: str):
        """Optional aggregate scoped audit, not a global catalogue export."""
        from .core.library_documentary_audit import library_documentary_audit
        return library_documentary_audit(self.service, identity_id=identity_id, kind=kind)
    def library_cover_audit(self, *, identity_id: str):
        """Optional v2 cover aggregate; strict v1 documentary ABI is unchanged."""
        from .core.library_documentary_audit import library_documentary_audit
        return library_documentary_audit(self.service, identity_id=identity_id,
                                         kind="covers", runtime=True)
    def library_language_audit(self, *, identity_id: str):
        """Optional v2 aggregate: syntax and exact retained C provenance."""
        from .core.library_documentary_audit import library_documentary_audit
        return library_documentary_audit(self.service, identity_id=identity_id,
                                         kind="languages", language_provenance=True)
    def known_public_notices(self, query: str, *, scope: str = "all", provider_ids: tuple[str, ...] = ()):
        """Worker-only descriptive C search; no supplier dispatch or rights."""
        from .core.notice_c_recommendation_known import known_public_notice_candidates
        return known_public_notice_candidates(
            self.service.storage, query, scope=scope, provider_ids=provider_ids,
        )
    def catalogue_source_capabilities(self, identity_id: str | None = None):
        """Optional additive Core inventory; missing headless owner denies empty."""
        if type(identity_id) is not str or not identity_id:
            return ()
        return self.service.catalogue_source_capabilities(identity_id=identity_id)


def _observed_acquisition_account(item: Any) -> str | None:
    """A declared upstream account is a coordinate, never a selector hint."""
    observed = getattr(item, "source_account_id", None)
    if observed is not None and (
            type(observed) is not str or len(observed) > 1024
            or any(ch in observed for ch in "\x00\r\n")):
        raise ValueError("observed account invalid")
    return observed


def _observed_acquisition_account_matches(account: Any, observed: str | None) -> bool:
    if observed is None:
        return True
    uid = getattr(account, "unique_id", None)
    # The broker's display ID may be synthetic for a primary account.
    return (type(uid) is str and uid == observed
            and (uid != "" or getattr(account, "is_primary", None) is True))


@dataclass(slots=True)
class AcquisitionBrokerImpl:
    service: Any

    def can_download(self, item: Any) -> bool:
        return bool(self.service.can_direct_download(item))

    def eligible_accounts(self, item: Any, *, identity_id: str) -> tuple[AccountRef, ...]:
        # Source inventory is always tied to an explicit identity: an absent
        # scope is never a provider-wide or GTK-selected account list.
        if type(identity_id) is not str or not identity_id.strip():
            raise ValueError("identity_id_required")
        provider = str(getattr(item, "source_provider", "") or "")
        source_credential = str(getattr(item, "source_credential", "") or "")
        observed = _observed_acquisition_account(item)
        rows = []
        for account in self.service.accounts_for_identity(identity_id):
            if provider and str(getattr(account, "provider_id", "")) != provider:
                continue
            # When the source is already bound to one credential, only that
            # credential is eligible.  Search results without a credential may
            # legitimately require an explicit account choice.
            if source_credential and str(getattr(account, "credential_id", "")) != source_credential:
                continue
            if not _observed_acquisition_account_matches(account, observed):
                continue
            ref = _account_ref(self.service, account)
            if ref.connected:
                rows.append(ref)
        return tuple(rows)

    def acquire(self, item: Any, *, identity_id: str | None = None, account_id: str | None = None):
        # A mutation must never inherit the currently displayed identity.
        # Keep the optional ABI parameter, but reject an omitted/invalid
        # operation scope before any account enumeration or provider call.
        if type(identity_id) is not str or not identity_id.strip():
            raise ValueError("identity_id_required")
        if account_id is not None and (
                type(account_id) is not str or not account_id
                or len(account_id) > 1024 or any(ch in account_id for ch in "\x00\r\n")):
            raise ValueError("account_id_invalid")
        # An unbound item can be reused by other callers. Bind a detached copy.
        original = item
        try:
            item = copy(item)
        except Exception as exc:
            raise ValueError("item credential binding unavailable") from exc
        observed = _observed_acquisition_account(item)
        eligible = self.eligible_accounts(item, identity_id=identity_id)
        if account_id is not None:
            choices = [row for row in eligible if row.account_id == account_id]
            if not choices:
                raise ValueError(f"account not eligible: {account_id}")
            if len(choices) != 1:
                # Two credentials may legitimately share an upstream ID.
                # A first-match route would acquire under an arbitrary owner.
                raise ValueError("ambiguous eligible account: credential selection required")
            chosen = choices[0]
        elif len(eligible) == 1:
            chosen = eligible[0]
        elif not eligible:
            raise ValueError("no eligible connected account")
        else:
            raise ValueError("account selection required")
        # Recheck the selected account before dispatching the detached DTO.
        matches = [
            account for account in self.service.accounts_for_identity(chosen.identity_id)
            if (_account_id(account), str(getattr(account, "identity_id", "") or ""),
                str(getattr(account, "provider_id", "") or ""),
                str(getattr(account, "credential_id", "") or "")) == (
                    chosen.account_id, chosen.identity_id, chosen.provider_id,
                    chosen.credential_id,
                ) and _observed_acquisition_account_matches(account, observed)
        ]
        if len(matches) != 1:
            # Never silently rebind a selected account to another credential.
            raise ValueError("selected account binding changed or ambiguous")
        internal = matches[0]
        exact_credential = str(getattr(internal, "credential_id", "") or "")
        if str(getattr(item, "source_credential", "") or "") != exact_credential:
            if item is original:
                raise ValueError("item credential binding unavailable")
            try:
                setattr(item, "source_credential", exact_credential)
            except (AttributeError, TypeError) as exc:
                raise ValueError("item credential binding unavailable") from exc
        if str(getattr(item, "source_credential", "") or "") != exact_credential:
            raise ValueError("item credential binding unavailable")
        return self.service.acquire_direct_item(item)

    def import_acsm(self, path: Any, **options: Any):
        # This broker method performs a mutation; unlike UI convenience
        # reads it may never resolve the identity from navigation state.
        identity_id = options.get("identity_id")
        if type(identity_id) is not str or not identity_id.strip():
            raise ValueError("identity_id_required")
        return self.service.import_acsm(path, **options)


@dataclass(slots=True)
class SynchronizationBrokerImpl:
    service: Any
    _subscribers: list[Callable[[], None]] | None = None
    _materialization_plans: MaterializationPlans = field(default_factory=MaterializationPlans, repr=False)
    _scheduled_inventory_requested: set[str] = field(default_factory=set, repr=False)
    _scheduled_inventory_running: set[str] = field(default_factory=set, repr=False)
    _scheduled_inventory_lock: Any = field(default_factory=threading.Lock, repr=False)
    _contention: dict[str, tuple[float, Any]] = field(default_factory=dict, repr=False)
    _contention_lock: Any = field(default_factory=threading.Lock, repr=False)

    def _mark_contention(self, source_id: str, snapshot: Any) -> None:
        from time import monotonic
        with self._contention_lock:
            now = monotonic()
            self._contention = {k: v for k, v in self._contention.items() if v[0] > now}
            self._contention[source_id] = (now + 30, snapshot)

    def _contention_observed(self, source_id: str) -> bool:
        from time import monotonic
        raw = self.service.storage.metadata_get("sync.source.state." + source_id)
        with self._contention_lock:
            marker = self._contention.get(source_id)
            if marker is None:
                return False
            if marker[0] <= monotonic() or marker[1] != raw:
                self._contention.pop(source_id, None)
                return False
            return True

    def __post_init__(self) -> None:
        if self._subscribers is None:
            self._subscribers = []

    @staticmethod
    def _source_id(account: Any) -> str:
        from .core.legacy_source_identifier import legacy_source_id
        return legacy_source_id(
            str(getattr(account, "identity_id", "") or ""),
            str(getattr(account, "provider_id", "") or ""),
            str(getattr(account, "credential_id", "") or ""),
            _account_id(account),
        )

    def _preference_key(self, source_id: str) -> str:
        return "sync.source.enabled." + source_id

    def _enabled(self, source_id: str) -> bool:
        # The legacy primary-account fallback can collide with an upstream
        # literal "provider:credential:primary" account ID. Mirror Core's
        # fail-closed source decision in the Sync/UI projection: a single
        # saved ON preference may never appear to activate two borrowers.
        matches = 0
        for account in (getattr(self.service, "accounts", ()) or ()):
            try:
                if self._source_id(account) == source_id:
                    matches += 1
            except Exception:
                continue
            if matches > 1:
                return False
        from .core.source_enablement import source_enabled
        raw = self.service.storage.metadata_get(self._preference_key(source_id))
        return source_enabled(raw)

    def _state(self, source_id: str, *, _recover: bool = True) -> dict[str, Any]:
        key = "sync.source.state." + source_id
        raw = self.service.storage.metadata_get(key)
        if not raw:
            return {}
        # Metadata is untrusted persisted text. Older versions accidentally
        # stored str(dict), so accept only bounded Python *literals* as a
        # one-time compatibility migration; never call eval().
        if not isinstance(raw, str) or len(raw) > 8192:
            _SYNC_LOG.warning("invalid sync source metadata size for %s", source_id)
            return {}
        legacy = False
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            try:
                value = ast.literal_eval(raw)
                legacy = True
            except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
                _SYNC_LOG.warning("invalid sync source metadata for %s", source_id)
                return {}
        if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
            _SYNC_LOG.warning("invalid sync source state shape for %s", source_id)
            return {}
        state = {
            key: value[key] for key in (
                "last_attempt", "last_success", "status", "error", "scope", "identity_id",
                "inventory_last_attempt", "inventory_last_success", "inventory_status",
            ) if key in value and isinstance(value[key], str)
        }
        # Historical state could contain raw exception strings with URLs,
        # book titles or credential-bearing paths. Reading it must not expose
        # those values via the public SyncSourceRef or the GTK page.
        if state.get("error", "") not in _SYNC_PUBLIC_ERRORS:
            state["error"] = _SYNC_PUBLIC_FAILURE
        # The legacy database also held free-form *status* and timestamps.
        # Never relay a signed provider URL or private path under another
        # public field merely because the error field was redacted.
        if state.get("status", "") not in (
            _SYNC_PUBLIC_STATUSES | {"", "idle", "running", "busy", "cancelled", "interrupted"}
        ):
            state["status"] = "unknown"
        for name in ("last_attempt", "last_success",
                     "inventory_last_attempt", "inventory_last_success"):
            if name in state:
                sanitized = self._safe_phase_timestamp(state[name])
                if name.startswith("inventory_") and state[name] and not sanitized:
                    # A damaged discover/rights clock must never authorize
                    # another unattended provider request.
                    state["inventory_status"] = "unknown"
                state[name] = sanitized
        if state.get("inventory_status", "") not in {
            "", "running", "busy", "success", "partial", "failed", "unknown",
        }:
            state["inventory_status"] = "unknown"
        if state.get("scope", "") not in {"", "manual", "opening", "scheduled"}:
            state["scope"] = ""
        terminal = self._closed_last_cycle(value.get("last_cycle"))
        if terminal is not None:
            state["last_cycle"] = terminal
        if _recover and state.get("status") == "running" and type(value.get("attempt_pid")) is int:
            pid = value["attempt_pid"]
            from .core.process_liveness import owner_proven_dead
            if owner_proven_dead(pid):
                # The remote outcome is unknown, not success.
                recovered = dict(state, status="interrupted")
                if recovered.get("inventory_status") == "running":
                    recovered["inventory_status"] = "failed"
                encoded = json.dumps(recovered, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"))
                if self.service.storage.metadata_compare_publish(key, raw, encoded):
                    return recovered
                # A concurrent publisher won; never migrate the stale snapshot.
                return self._state(source_id, _recover=False)
        if legacy and _recover:
            encoded = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if not self.service.storage.metadata_compare_publish(key, raw, encoded):
                return self._state(source_id, _recover=False)
        return state

    @classmethod
    def _closed_last_cycle(cls, value: object) -> dict[str, Any] | None:
        """Only a complete, bounded v1 Core terminal can reach a source row.

        Absent counters mean unattested, not zero. Malformed nested metadata
        cannot leak supplier text or fabrications into the read-only view.
        """
        mandatory = {"schema", "status", "attempted_at", "mode"}
        if (type(value) is not dict or not mandatory <= set(value)
                or set(value) - mandatory - {"canonical_execution", "purchase_enrichment"}):
            return None
        if (type(value["schema"]) is not int or value["schema"] != 1
                or type(value["status"]) is not str
                or value["status"] not in {"success", "partial", "failed", "busy", "skipped"}
                or type(value["mode"]) is not str
                or value["mode"] not in {"manual", "scheduled"}):
            return None
        instant = cls._safe_phase_timestamp(value.get("attempted_at"))
        if not instant:
            return None
        safe = {
            "schema": 1, "status": value["status"],
            "attempted_at": instant, "mode": value["mode"],
        }
        if "canonical_execution" in value:
            from .core.diagnostic_source_sync import CANONICAL_EXECUTION_STATUSES
            counts = value["canonical_execution"]
            if (type(counts) is not dict
                    or set(counts) != set(CANONICAL_EXECUTION_STATUSES)
                    or any(type(counts.get(name)) is not int
                           or not 0 <= counts[name] <= 1_000_000
                           for name in CANONICAL_EXECUTION_STATUSES)):
                return None
            safe["canonical_execution"] = {
                name: counts[name] for name in CANONICAL_EXECUTION_STATUSES
            }
        if "purchase_enrichment" in value:
            from .core.notice_c_purchase_summary import closed_handoff_counts
            counts = closed_handoff_counts(value["purchase_enrichment"])
            if counts is not None:
                safe["purchase_enrichment"] = counts
        return safe

    def _set_state(self, source_id: str, value: dict[str, Any]) -> None:
        self.service.storage.metadata_set(
            "sync.source.state." + source_id,
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )

    def record_opening_state(self, source_id: str, *, identity_id: str,
                             status: str, attempted_at: str) -> None:
        """Project the opening sync into the same per-source state read by GTK.

        An identity-level partial result is not proof that a source succeeded:
        conservatively report partial for every involved source. Keep any
        previously confirmed success, including after failed opening sync.
        """
        key = "sync.source.state." + source_id
        observed = self.service.storage.metadata_get(key)
        state = self._state(source_id)
        if state.get("status") == "running":
            return  # do not replace an admitted source attempt
        if state.get("last_attempt", "") > attempted_at:
            return  # a more recent manual sync should not be overwritten
        state.update(last_attempt=attempted_at, status=status, error="",
                     scope="opening", identity_id=identity_id)
        if status == "success":
            state["last_success"] = attempted_at
        elif status in {"partial", "failed"}:
            state["error"] = ("Ouverture partielle" if status == "partial"
                              else "Échec de synchronisation au démarrage")
        terminal = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if self.service.storage.metadata_compare_publish(key, observed, terminal):
            self._notify()

    def _find_account(self, source_id: str) -> Any:
        # This is a routing key, not an instruction to pick the first
        # matching session. Duplicate account bindings must fail closed
        # before network access or local mutations.
        matches = []
        # Routing is based on an exact hash, never on the first account.
        # A malformed *unrelated* account must not deny source management
        # to healthy siblings (notably a disconnected Numilog revocation).
        for account in (getattr(self.service, "accounts", ()) or ()):
            try:
                if self._source_id(account) == source_id:
                    matches.append(account)
            except Exception:
                continue
        if len(matches) != 1:
            raise ValueError("ambiguous sync source" if matches else "unknown sync source")
        return matches[0]

    @staticmethod
    def _safe_phase_timestamp(value: Any) -> str:
        """Normalize strictly bounded UTC timestamps; never reflect raw storage."""
        if type(value) is not str or not 20 <= len(value) <= 35:
            return ""
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None or not 2000 <= parsed.year <= 2100:
                return ""
            return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (ValueError, OverflowError):
            return ""

    def _phase_states(
        self, account: Any, state: dict[str, Any], sync_caps: tuple[str, ...],
    ) -> tuple[SyncPhaseState, ...]:
        """Safe, read-only projection: no remote call, migration or acquisition."""
        raw_status = state.get("status")
        inventory_status = {
            "ok": "success", "success": "success",
            "running": "running", "busy": "busy", "partial": "partial",
            "error": "failed", "failed": "failed",
        }.get(raw_status, "idle")
        if "remote_inventory" in sync_caps:
            # Opening sync may refresh loans, without reading the private
            # store inventory. It cannot attest discover/rights freshness.
            inventory_status = state.get("inventory_status", "idle") or "idle"
            inventory_attempt = state.get("inventory_last_attempt")
            inventory_success = state.get("inventory_last_success")
        else:
            inventory_attempt = state.get("last_attempt")
            inventory_success = state.get("last_success")
        inventory = SyncPhaseState(
            phase="discover_rights", status=inventory_status,
            last_attempt=self._safe_phase_timestamp(inventory_attempt),
            last_success=self._safe_phase_timestamp(inventory_success),
        )
        binding_valid = False
        if "local_materialization" not in sync_caps:
            materialization = SyncPhaseState("materialize", "not_supported")
        else:
            identity = str(getattr(account, "identity_id", "") or "")
            credential = str(getattr(account, "credential_id", "") or "")
            # The exact provider/account binding is Core-owned. A provider
            # with this phase must not read a different provider's old 0.7
            # checkpoint merely because credentials happen to coincide.
            provider_id = getattr(account, "provider_id", None)
            try:
                bound = (
                    self.service.storage.identity_for_connection(
                        provider_id, credential,
                    ) if type(provider_id) is str and provider_id
                    and credential else None
                )
            except (AttributeError, TypeError, ValueError, KeyError):
                bound = None
            binding_valid = bool(identity and credential and bound == identity)
            if not binding_valid:
                materialization = SyncPhaseState("materialize", "unknown")
            else:
                # Only the explicit, exact-source materialization phase receipt
                # may attest current progress; archived W2 checkpoints are inert.
                materialization = SyncPhaseState("materialize")
        explicit = self._materialization_state(self._source_id(account))
        # A stale explicit result cannot override a revoked or rebound source.
        if explicit and "local_materialization" in sync_caps and binding_valid:
            status = explicit.get("status")
            if status == "running":
                from .core.source_materialization import process_owner
                if explicit.get("owner") != process_owner():
                    status = "interrupted"
            if type(status) is str and status in {"running", "success", "partial", "blocked", "failed", "cancelled", "interrupted",
                          "materialization_failed", "source_changed", "source_disabled", "source_disconnected"}:
                materialization = SyncPhaseState(
                    "materialize", status, self._safe_phase_timestamp(explicit.get("last_attempt")),
                    self._safe_phase_timestamp(explicit.get("last_success")),
                )
        return (inventory, materialization, SyncPhaseState("reconcile", "not_supported"))

    def _materialization_state(self, source_id: str) -> dict:
        raw = self.service.storage.metadata_get("sync.source.materialization." + source_id)
        if type(raw) is not str or len(raw) > 2048:
            return {}
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except (ValueError, RecursionError):
            return {}

    def _set_materialization_state(self, source_id: str, status: str, attempted_at: str) -> None:
        previous = self._materialization_state(source_id)
        state = {"status": status, "last_attempt": attempted_at,
                 "last_success": attempted_at if status == "success" else
                 self._safe_phase_timestamp(previous.get("last_success"))}
        if status == "running":
            from .core.source_materialization import process_owner
            state["owner"] = process_owner()
        self.service.storage.metadata_set("sync.source.materialization." + source_id, json.dumps(state))

    def prepare_local_materialization(self, source_id: str) -> SyncResult:
        """Explicit fresh rights read and bounded one-use confirmation plan."""
        from .core.source_materialization import prepare
        return prepare(self, source_id)

    def materialize_source(self, source_id: str, confirmation_token: str, control: Any = None) -> SyncResult:
        """Confirm one previously prepared source; never falls back to a batch."""
        from .core.source_materialization import execute
        return execute(self, source_id, confirmation_token, control)

    def _ref(self, account: Any) -> SyncSourceRef:
        source_id = self._source_id(account)
        account_ref = _account_ref(self.service, account)
        state = self._state(source_id)
        source_caps = set(account_ref.capabilities)
        sync_capable = bool(source_caps & {"loans", "personal_library"})
        declared_sync_caps = []
        if "personal_library" in source_caps:
            declared_sync_caps.append("remote_inventory")
        if source_caps & {"loans", "personal_library"}:
            declared_sync_caps.append("entitlements")
        # Only an explicit provider-declared phase may be displayed.
        # This is a static metadata read, not acquisition authorization.
        provider_id = account_ref.provider_id
        credential_id = str(getattr(account, "credential_id", "") or "")
        session = getattr(self.service, "_sessions", {}).get(
            self.service._session_key(provider_id, credential_id)
        )
        if (
            session is not None
            and type(getattr(getattr(session, "capabilities", None),
                             "local_materialization", None)) is bool
            and getattr(session.capabilities, "local_materialization") is True
            and getattr(session.capabilities, "backup", False) is True
        ):
            declared_sync_caps.append("local_materialization")
        # Provider-declared loan→ACSM→ADEPT is distinct from generic
        # local materialization. Advertise only that this pathway exists,
        # never that consent, the ADEPT runtime or a successful delivery does.
        # Static inspection cannot invoke a provider getter or network call.
        if _loan_materialization_phase_declared(session, source_caps):
            declared_sync_caps.append("loan_auto_materialization")
        # Scheduled inventory is a provider-neutral declared capability.
        # It remains explicit opt-in and never grants content acquisition.
        # Exact source/account/session binding is checked before provider I/O.
        if "personal_library" in source_caps:
            declared_sync_caps.append("scheduled_refresh")
        last_cycle = self._closed_last_cycle(state.get("last_cycle"))
        receipt = (
            SyncSourceCycleReceipt(
                status=last_cycle["status"],
                attempted_at=last_cycle["attempted_at"],
                mode=last_cycle["mode"],
                canonical_execution=(
                    tuple(last_cycle["canonical_execution"].items())
                    if "canonical_execution" in last_cycle else None
                ),
                purchase_enrichment=(tuple(last_cycle["purchase_enrichment"].items())
                                     if "purchase_enrichment" in last_cycle else None),
            ) if last_cycle is not None else None
        )
        if receipt is not None:
            # An empty primary borrower and a literal upstream account named
            # "provider:credential:primary" may hash to the same legacy ID.
            # The existing enablement guard refuses that ambiguous source;
            # never expose *either* borrower's private per-cycle counters
            # through a shared status key, even when Sync remains OFF.
            owner_count = 0
            for candidate in (getattr(self.service, "accounts", ()) or ()):
                try:
                    if self._source_id(candidate) == source_id:
                        owner_count += 1
                except Exception:
                    owner_count = 2
                    break
                if owner_count > 1:
                    break
            if owner_count != 1:
                receipt = None
        return SyncSourceRef(
            source_id=source_id,
            identity_id=account_ref.identity_id,
            provider_id=account_ref.provider_id,
            account_id=account_ref.account_id,
            label=account_ref.label,
            connected=account_ref.connected,
            sync_capable=sync_capable,
            enabled=self._enabled(source_id),
            last_attempt=str(state.get("last_attempt") or ""),
            last_success=str(state.get("last_success") or ""),
            status=str(state.get("status") or "idle"),
            error=str(state.get("error") or ""),
            sync_capabilities=tuple(declared_sync_caps),
            phase_states=self._phase_states(
                account, state, tuple(declared_sync_caps),
            ),
            last_cycle=receipt,
            contention_observed=self._contention_observed(source_id),
        )

    def sources(self, identity_id: str | None = None) -> tuple[SyncSourceRef, ...]:
        # None is the existing read-only navigation ABI. An explicitly
        # supplied empty/invalid identity must not borrow that UI scope.
        if identity_id is not None and (
            type(identity_id) is not str or not identity_id.strip()
        ):
            raise ValueError("identity_id_required")
        rows = [self._ref(account) for account in self.service.accounts_for_identity(identity_id)]
        rows.sort(key=lambda row: (row.identity_id, row.provider_id, row.label.casefold(), row.source_id))
        return tuple(rows)

    def set_enabled(self, source_id: str, enabled: bool) -> SyncSourceRef:
        if type(enabled) is not bool:
            raise ValueError("invalid source enabled preference")
        account = self._find_account(source_id)
        from .core.source_sync_consent import set_inventory_source_enabled
        set_inventory_source_enabled(
            self.service, account, enabled, self._preference_key(source_id),
        )
        self._notify()
        return self._ref(account)

    def canonical_acquisition_choices(
        self, source_id: str, *, page: int = 0,
    ) -> tuple[dict[str, object], ...]:
        """Optional, offline, exact-right controls for CoreUI (no provider I/O)."""
        if type(source_id) is not str or not source_id.startswith("sync:"):
            raise ValueError("invalid_canonical_source")
        account = self._find_account(source_id)
        from .core.source_acquisition_consent import canonical_acquisition_choices
        return canonical_acquisition_choices(self.service, account, page=page)

    def set_canonical_acquisition_choice(
        self, source_id: str, reference: str, *, allowed: bool,
    ) -> None:
        """One explicit source/right grant or revocation, never a batch opt-in."""
        if type(source_id) is not str or not source_id.startswith("sync:"):
            raise ValueError("invalid_canonical_source")
        account = self._find_account(source_id)
        from .core.source_acquisition_consent import set_canonical_acquisition_choice
        set_canonical_acquisition_choice(
            self.service, account, reference, allowed=allowed,
        )
        self._notify()

    def inventory_refresh_schedule(self, source_id: str) -> dict[str, object]:
        """Read the *discover/rights* opt-in, not the acquisition policy."""
        from .core.source_refresh_policy import load_source_refresh_schedule
        try:
            account = self._find_account(source_id)
        except (ValueError, TypeError):
            raise ValueError("unknown sync source") from None
        if "personal_library" not in _account_ref(self.service, account).capabilities:
            raise ValueError("inventory refresh schedule not supported")
        policy = load_source_refresh_schedule(self.service.storage, source_id)
        return {"mode": policy.mode, "interval_minutes": policy.interval_minutes}

    def set_inventory_refresh_schedule(
        self, source_id: str, mode: str, *, interval_minutes: int = 60,
    ) -> dict[str, object]:
        """Explicit per-source metadata/rights consent; no provider call.

        Neither this method nor its stored policy authorizes acquisition.
        Only an exact, enabled, connected personal-library source can opt in.
        An ineligible source may still have its schedule disabled manually.
        """
        from .core.source_refresh_policy import (
            SourceRefreshSchedule, inventory_source_eligible,
            save_source_refresh_schedule,
        )
        policy = SourceRefreshSchedule(mode=mode, interval_minutes=interval_minutes)
        try:
            account = self._find_account(source_id)
        except (ValueError, TypeError):
            raise ValueError("unknown sync source") from None
        if "personal_library" not in _account_ref(self.service, account).capabilities:
            raise ValueError("inventory refresh schedule not supported")
        if policy.mode != "manual" and not inventory_source_eligible(
            self.service, account,
        ):
            raise ValueError("source not eligible for scheduled inventory")
        saved = save_source_refresh_schedule(
            self.service.storage, source_id, mode=policy.mode,
            interval_minutes=policy.interval_minutes,
        )
        self._notify()
        return {"mode": saved.mode, "interval_minutes": saved.interval_minutes}

    def synchronize_scheduled_inventory(
        self, identity_id: str, trigger: str, *, control: Any = None,
    ) -> SyncResult:
        """Dispatch due personal-library *inventory* refreshes for one identity.

        A scheduler may call this at startup or on its periodic tick; this
        method does not install timers or silently enroll any accounts.
        Permissions and identity bindings are rechecked immediately before
        each metadata-only `synchronize_source` call. Acquisitions are never
        executed by this broker path.
        """
        from .core.source_refresh_policy import (
            inventory_source_eligible, load_source_refresh_schedule,
            source_refresh_due,
        )
        from .plugin_api import Cancelled
        if type(identity_id) is not str or not identity_id.strip():
            return SyncResult(False, facts={"reason": "identity_required"})
        # A syntactically nonempty input is not proof of a configured
        # identity. Do not report a false-success empty scheduled batch for
        # an unknown profile or arbitrary credential-bearing string.
        known = getattr(self.service, "identities", None)
        if known is None:
            known = getattr(self.service, "accounts", ())
        if not any(
            getattr(row, "identity_id", None) == identity_id for row in known
        ):
            return SyncResult(False, facts={"reason": "unknown_identity"})
        if type(trigger) is not str or trigger not in {"startup", "periodic"}:
            return SyncResult(False, facts={"reason": "invalid_trigger"})
        # The broker clock is authoritative: plugins must not force a
        # future timestamp to bypass the persisted retry interval.
        instant = datetime.now(timezone.utc)
        total = 0
        attempted = 0
        failed = 0
        deferred = 0
        partial = 0
        for account in sorted(
            self.service.accounts_for_identity(identity_id),
            key=self._source_id,
        ):
            # A cancelled batch must not start work for another account.
            if control is not None and callable(getattr(control, "check_cancelled", None)):
                control.check_cancelled()
            if "personal_library" not in _account_ref(self.service, account).capabilities:
                continue
            source_id = self._source_id(account)
            # Unknown/duplicate source references and invalid source state
            # must never become an automatic network retry.
            try:
                if self._find_account(source_id) is not account:
                    continue
                raw = self.service.storage.metadata_get(
                    "sync.source.state." + source_id
                )
                state = self._state(source_id)
                if raw and not state:
                    continue
                if (
                    state.get("last_attempt")
                    and not self._safe_phase_timestamp(state["last_attempt"])
                ):
                    continue
                inventory_status = state.get("inventory_status", "idle")
                if inventory_status not in {
                    "idle", "running", "success", "partial", "failed",
                    "error", "ok", "",
                }:
                    continue
                # Another active source sync (manual or opening) holds the
                # global writer lock. Even a due inventory must not race it.
                if state.get("status") == "running":
                    inventory_status = "running"
                inventory_last_attempt = state.get("inventory_last_attempt", "")
                policy = load_source_refresh_schedule(
                    self.service.storage, source_id,
                )
                eligible = inventory_source_eligible(self.service, account)
                if not source_refresh_due(
                    policy, trigger=trigger, now=instant,
                    last_attempt=inventory_last_attempt,
                    phase_status=inventory_status,
                    enabled=eligible, connected=eligible, capable=eligible,
                    already_requested_this_startup=(
                        source_id in self._scheduled_inventory_requested
                    ),
                ):
                    continue
                # Revalidation is intentional: no cached account choice,
                # cross-identity batch or stale opt-in can authorize a call.
                if not inventory_source_eligible(self.service, account):
                    continue
            except Exception:
                continue
            # Singleflight within this broker: concurrent startup/timer
            # triggers must never dispatch the same account twice. The
            # persisted last_attempt additionally throttles new instances.
            with self._scheduled_inventory_lock:
                if source_id in self._scheduled_inventory_running:
                    continue
                if (trigger == "startup"
                        and source_id in self._scheduled_inventory_requested):
                    continue
                self._scheduled_inventory_running.add(source_id)
                if trigger == "startup":
                    self._scheduled_inventory_requested.add(source_id)
            attempted += 1
            try:
                result = self._synchronize_source_impl(
                    source_id, SyncRequest(identity_id=identity_id), control,
                    inventory_only=True,
                )
                if result.facts.get("reason") == "operation_busy":
                    with self._scheduled_inventory_lock:
                        self._scheduled_inventory_requested.discard(source_id)
            except Cancelled:
                # Cancellation is a lifecycle signal, not a provider fault.
                raise
            except Exception:
                # A source may fail before synchronize_source's provider
                # exception handler (e.g. persisting its running state).
                # Do not abandon later accounts or echo private exceptions.
                failed += 1
                continue
            finally:
                with self._scheduled_inventory_lock:
                    self._scheduled_inventory_running.discard(source_id)
            # synchronize_source may have converted a cancellation thrown
            # inside a provider into a failed SyncResult; observe the control
            # again before returning a misleading normal batch completion.
            if control is not None and callable(getattr(control, "check_cancelled", None)):
                control.check_cancelled()
            total += result.changed
            if result.facts.get("reason") == "operation_busy":
                deferred += 1
                attempted -= 1
            elif result.facts.get("status") == "partial":
                partial += 1
            elif not result.ok:
                failed += 1
        facts = {"phase": "discover_rights", "trigger": trigger,
                 "attempted": attempted, "failed": failed,
                 "acquisition_authorized": False}
        if deferred:
            facts["deferred"] = deferred
        if partial:
            facts["partial"] = partial
        if deferred or partial:
            facts["status"] = ("busy" if not attempted else
                               "failed" if failed == attempted else "partial")
            if not attempted:
                facts["reason"] = "operation_busy"
        return SyncResult(
            ok=not (failed or deferred or partial), changed=total,
            warnings=("synchronisation planifiée partielle",) if failed or partial else (),
            facts=facts,
        )

    def source_sync_consent(self, source_id: str) -> dict[str, object]:
        """Local whole-source acquisition policy; no inventory or file I/O."""
        from .core.source_sync_consent import source_sync_consent
        return source_sync_consent(self.service, self._find_account(source_id))

    def set_source_sync_consent(
        self, source_id: str, *, enabled: bool, expected_revision: str | None,
    ) -> dict[str, object]:
        """Explicit, CAS-guarded ON/OFF for every resource of this source."""
        from .core.source_sync_consent import set_source_sync_consent
        result = set_source_sync_consent(
            self.service, self._find_account(source_id), enabled=enabled,
            expected_revision=expected_revision,
        )
        self._notify()
        return result

    def preview_local_materialization(
        self, source_id: str, *, verify_local_files: bool = False,
    ) -> SyncResult:
        """Read-only source preview without Kobo historical pseudo-rights.

        Numilog is read-only, never a confirmation or an auto-backup policy.
        No credentials, product IDs, local paths or provider messages escape.
        """
        def rejected(reason: str) -> SyncResult:
            return SyncResult(
                ok=False, changed=0, warnings=(reason,),
                facts={"phase": "local_materialization", "status": reason,
                       "read_only": True, "acquisition_authorized": False},
            )

        if type(verify_local_files) is not bool:
            return rejected("invalid_options")
        try:
            account = self._find_account(source_id)
        except (ValueError, TypeError):
            return rejected("unknown_source")
        if not self._enabled(source_id):
            return rejected("source_disabled")
        # Provider inventory previews belong to the canonical Sync contract.
        return rejected("not_supported")

    def audit_local_reconciliation(self, source_id: str) -> SyncResult:
        """Retired W4 archive audit: never open old backup rows or local files.

        Use canonical source rights and verified B instead. The old SHA
        reconciliation report was not an acquisition or ownership proof.
        """
        return SyncResult(
            ok=False, changed=0, warnings=("legacy_reconciliation_retired",),
            facts={
                "phase": "reconcile", "status": "legacy_reconciliation_retired",
                "read_only": True, "acquisition_authorized": False,
                "offline": True,
            },
        )

    def synchronize_source(self, source_id: str, request: SyncRequest | None = None, control: Any = None) -> SyncResult:
        """Public plugin broker API: explicit source synchronization may acquire B."""
        return self._synchronize_source_impl(source_id, request, control)

    def _synchronize_source_impl(self, source_id: str, request: SyncRequest | None = None, control: Any = None, *, inventory_only: bool = False) -> SyncResult:
        """Internal scheduler dispatch: inventory_only strictly forbids A→B."""
        try:
            account = self._find_account(source_id)
        except (ValueError, TypeError):
            # Source IDs are opaque; never reflect an arbitrary caller-supplied
            # string (possibly a credential or URL) into broker error output.
            return SyncResult(ok=False, warnings=("unknown sync source",),
                              facts={"reason": "unknown_source"})
        # Only the scheduler uses this restrictive internal dispatch. A normal
        # source Sync still performs its independently consented A→B work.
        if type(inventory_only) is not bool:
            return SyncResult(ok=False, facts={"reason": "invalid_request"})
        # The source_id is a stable digest of the exact identity/provider/
        # credential/account tuple. An explicit request must not override any
        # coordinate or silently broaden one-account work to other identities.
        expected_identity = str(getattr(account, "identity_id", "") or "")
        if request is not None and not isinstance(request, SyncRequest):
            return SyncResult(ok=False, warnings=("invalid source sync request",),
                              facts={"reason": "invalid_request"})
        request = request or SyncRequest(identity_id=expected_identity)
        if not expected_identity or (
            request.identity_id is not None and request.identity_id != expected_identity
        ):
            return SyncResult(ok=False, warnings=("source identity mismatch",),
                              facts={"reason": "identity_mismatch"})
        # The current generic broker only implements inventory/rights refresh.
        # Never reinterpret an explicit materialization, narrow phase or
        # unsupported option as a safe metadata refresh with fake success.
        if (
            type(request.deep) is not bool
            or type(request.scopes) is not tuple or request.scopes
            or not isinstance(request.options, Mapping)
        ):
            return SyncResult(ok=False, warnings=("unsupported source sync scope",),
                              facts={"reason": "unsupported_scope"})
        options = dict(request.options)
        actual = {
            "identity_id": expected_identity,
            "provider_id": str(getattr(account, "provider_id", "") or ""),
            "credential_id": str(getattr(account, "credential_id", "") or ""),
            "account_id": _account_id(account),
        }
        if any(
            key not in actual or type(value) is not str or value != actual[key]
            for key, value in options.items()
        ):
            return SyncResult(ok=False, warnings=("source target mismatch",),
                              facts={"reason": "target_mismatch"})
        if not self._enabled(source_id):
            return SyncResult(ok=True, changed=0, warnings=("source disabled",),
                              facts={"source_id": source_id, "skipped": True})
        # GTK rows are only a snapshot. A plugin, CLI client, stale callback
        # or a session that disconnected after the row was rendered must not
        # bypass the same connection/capability gates at the broker boundary.
        # Rechecking the account ref is local and never reconnects or probes
        # the remote provider. No attempted state is written on rejection.
        current = _account_ref(self.service, account)
        if not current.connected:
            return SyncResult(ok=False, changed=0, warnings=("source disconnected",),
                              facts={"reason": "source_disconnected"})
        if not (set(current.capabilities) & {"loans", "personal_library"}):
            return SyncResult(ok=False, changed=0, warnings=("source sync unsupported",),
                              facts={"reason": "not_supported"})
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state_key = "sync.source.state." + source_id
        previous_raw = self.service.storage.metadata_get(state_key)
        state = self._state(source_id)
        if state.get("status") == "running":
            return SyncResult(ok=False, facts={"status": "busy", "reason": "operation_busy"})

        def terminal_cycle(status: str, execution: object = None, enrichment: object = None) -> None:
            """Publish with source status in the *same* SQLite metadata write.

            Only the already-validated complete Core execution envelope can
            become counters. An absent envelope is not evidence of zero.
            """
            payload = {
                "schema": 1, "status": status,
                "attempted_at": now,
                "mode": "scheduled" if inventory_only else "manual",
            }
            if type(execution) is dict:
                payload["canonical_execution"] = dict(execution)
            if type(enrichment) is dict:
                payload["purchase_enrichment"] = dict(enrichment)
            state["last_cycle"] = payload

        # Keep the previous private-inventory evidence when a provider
        # rejects work after the broker's initial enabled/connection check.
        previous_inventory = {
            key: state[key] for key in ("inventory_last_attempt", "inventory_status")
            if key in state
        }
        state.update(last_attempt=now, status="running", error="",
                     scope="scheduled" if inventory_only else "manual",
                     identity_id=str(getattr(account, "identity_id", "") or ""))
        # Only a declared private-library inventory operation starts this
        # clock. A loan-only operation must not refresh or throttle it.
        refreshes_private_inventory = "personal_library" in current.capabilities
        if refreshes_private_inventory:
            state.update(inventory_last_attempt=now, inventory_status="running")
        from secrets import token_hex
        import os
        provisional = json.dumps({**state, "attempt_token": token_hex(16), "attempt_pid": os.getpid()},
                                 ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if not self.service.storage.metadata_compare_publish(state_key, previous_raw, provisional):
            return SyncResult(ok=False, facts={"status": "busy", "reason": "operation_busy"})
        with self._contention_lock:
            self._contention.pop(source_id, None)
        self._notify()

        def publish_terminal():
            terminal = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            self.service.storage.metadata_compare_publish(state_key, provisional, terminal)
            self._notify()

        try:
            # A scheduled refresh is not a public source Sync: only its
            # dedicated Core implementation can guarantee no delivery B.
            # Absence of that internal entry point must fail closed.
            if inventory_only:
                scheduled = getattr(
                    self.service, "_synchronize_scheduled_account_inventory", None,
                )
                if not callable(scheduled):
                    raise ValueError("scheduled_inventory_only_unavailable")
                result = scheduled(
                    account, deep=bool(request.deep), control=control,
                )
            else:
                result = self.service.synchronize_account_source(
                    account, deep=bool(request.deep), control=control,
                )
            # A provider result may include private account identifiers,
            # diagnostic details and free-text errors. Only publish bounded
            # counters and known status/reason codes to plugins and GTK.
            if not isinstance(result, dict):
                terminal_cycle("failed")
                state.update(status="error", error=_SYNC_PUBLIC_FAILURE)
                if refreshes_private_inventory:
                    state["inventory_status"] = "failed"
                publish_terminal()
                return SyncResult(ok=False, warnings=("invalid sync response",),
                                  facts={"reason": "invalid_response"})
            skip_status = result.get("status")
            if type(skip_status) is str and skip_status.lower() == "skipped":
                # The source can be revoked after our local admission check
                # but before the underlying service starts remote inventory.
                # Skipped is not proof of a successful refresh and must not
                # mint last_success or advance the private inventory clock.
                terminal_cycle("skipped")
                state.update(status="skipped", error="")
                if refreshes_private_inventory:
                    for key in ("inventory_last_attempt", "inventory_status"):
                        if key in previous_inventory:
                            state[key] = previous_inventory[key]
                        else:
                            state.pop(key, None)
                publish_terminal()
                return SyncResult(ok=True, changed=0, facts={
                    "status": "skipped", "skipped": True,
                })
            facts = {
                name: result[name] for name in _SYNC_PUBLIC_COUNTS
                if type(result.get(name)) is int and 0 <= result[name] <= 1_000_000
            }
            changed = sum(facts.values())
            # Preserve only the exact Core A→B execution envelope in the
            # typed business receipt. It is observation, never permission
            # to GET, deduplicate or publish a file. Reject partial/malformed
            # envelopes rather than fabricating absent failures or zeroes.
            from .core.diagnostic_source_sync import CANONICAL_EXECUTION_STATUSES
            execution = result.get("canonical_execution")
            if (type(execution) is dict
                    and set(execution) == set(CANONICAL_EXECUTION_STATUSES)
                    and all(type(execution[name]) is int
                            and 0 <= execution[name] <= 1_000_000
                            for name in CANONICAL_EXECUTION_STATUSES)):
                facts["canonical_execution"] = {
                    name: execution[name] for name in CANONICAL_EXECUTION_STATUSES
                }
            from .core.notice_c_purchase_summary import closed_handoff_counts
            rights = result.get("canonical_rights")
            if type(rights) is dict and rights.get("status") in ("success", "partial"):
                enrichment = closed_handoff_counts(rights.get("purchase_enrichment"))
                if enrichment is not None:
                    facts["purchase_enrichment"] = enrichment
            # Review-required books are NOT modifications and must not
            # inflate SyncResult.changed. Expose only a bounded aggregate,
            # never candidate paths, titles, loan IDs or personal metadata.
            review_count = result.get("files_reconciliation_required")
            if type(review_count) is int and 0 <= review_count <= 1_000_000:
                facts["files_reconciliation_required"] = review_count
            # A freshly revalidated user-declared local file is neither an
            # acquired file nor a changed entitlement. Show the observation
            # without adding it to SyncResult.changed or inventing a receipt.
            declared_count = result.get("files_declared_local")
            if type(declared_count) is int and 0 <= declared_count <= 1_000_000:
                facts["files_declared_local"] = declared_count
            raw_status = result.get("status")
            outcome = raw_status.lower() if type(raw_status) is str else ""
            invalid_status = raw_status not in (None, "") and outcome not in _SYNC_PUBLIC_STATUSES
            if outcome in _SYNC_PUBLIC_STATUSES:
                facts["status"] = outcome
            incomplete = (invalid_status
                          or outcome in {"partial", "failed", "error", "attention_required",
                                         "retryable_error"}
                          or bool(result.get("errors"))
                          or bool(result.get("attention_required"))
                          or bool(result.get("warnings")))
            if incomplete:
                terminal_cycle(
                    "failed" if outcome in {"failed", "error"} else "partial",
                    None if invalid_status else facts.get("canonical_execution"),
                    None if invalid_status else facts.get("purchase_enrichment"),
                )
                facts["reason"] = "invalid_response" if invalid_status else "source_partial"
                state.update(status="partial", error="Synchronisation partielle")
                if refreshes_private_inventory:
                    state["inventory_status"] = "partial"
                publish_terminal()
                return SyncResult(ok=False, changed=changed,
                                  warnings=("synchronisation partielle",), facts=facts)
            success_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            terminal_cycle("success", facts.get("canonical_execution"), facts.get("purchase_enrichment"))
            state.update(last_success=success_at, status="ok", error="")
            if refreshes_private_inventory:
                state.update(
                    inventory_last_success=success_at, inventory_status="success",
                )
            publish_terminal()
            return SyncResult(ok=True, changed=changed, facts=facts)
        except Exception as exc:
            # The Core source-sync lock reports an observed operation_busy
            # through ProviderConfigurationError chained from LockBusyError.
            # Do not parse arbitrary provider messages or mark an unattempted
            # delivery as a network failure.
            from .locking import LockBusyError
            from .providers import ProviderConfigurationError
            busy = (isinstance(exc, ProviderConfigurationError)
                    and isinstance(exc.__cause__, LockBusyError))
            if busy:
                # No Core admission: retain prior clocks and terminal evidence.
                self.service.storage.metadata_compare_restore(
                    state_key, provisional, previous_raw,
                )
                self._mark_contention(source_id, previous_raw)
                self._notify()
                return SyncResult(
                    ok=False, warnings=("Synchronisation déjà en cours",),
                    facts={"status": "busy", "reason": "operation_busy"},
                )
            terminal_cycle("failed")
            state.update(status="error", error=_SYNC_PUBLIC_FAILURE)
            if refreshes_private_inventory:
                state["inventory_status"] = "failed"
            publish_terminal()
            return SyncResult(
                ok=False, warnings=(_SYNC_PUBLIC_FAILURE,),
                facts={"reason": "source_unavailable"},
            )

    def synchronize(self, request: SyncRequest, control: Any = None) -> SyncResult:
        # An omitted identity must never turn a nominal "Sync" into an
        # unpreviewed batch across all provider accounts.
        if not isinstance(request, SyncRequest) or (
            type(request.identity_id) is not str or not request.identity_id.strip()
        ):
            return SyncResult(ok=False, changed=0, warnings=("explicit identity required",),
                              facts={"reason": "identity_required"})
        if (
            type(request.deep) is not bool or type(request.scopes) is not tuple
            or request.scopes or not isinstance(request.options, Mapping)
            or bool(request.options)
        ):
            return SyncResult(ok=False, changed=0, warnings=("unsupported batch scope",),
                              facts={"reason": "unsupported_scope"})
        sources = [row for row in self.sources(request.identity_id) if row.enabled and row.connected and row.sync_capable]
        total = 0; warnings: list[str] = []; facts: dict[str, Any] = {"sources": {}}
        for index, source in enumerate(sources, 1):
            if control is not None and callable(getattr(control, "check_cancelled", None)):
                control.check_cancelled()
            if control is not None and callable(getattr(control, "report", None)):
                control.report(current=index - 1, total=len(sources), message="Synchronisation d’une source")
            result = self.synchronize_source(source.source_id, request, control)
            total += result.changed
            warnings.extend(result.warnings)
            facts["sources"][source.source_id] = dict(result.facts)
        if control is not None and callable(getattr(control, "report", None)):
            control.report(current=len(sources), total=len(sources), message="Synchronisation terminée")
        return SyncResult(ok=not warnings, changed=total, warnings=tuple(warnings), facts=facts)

    def subscribe(self, callback: Any):
        if not callable(callback):
            raise TypeError("callback must be callable")
        assert self._subscribers is not None
        self._subscribers.append(callback)
        active = True
        def cancel():
            nonlocal active
            if active:
                active = False
                try: self._subscribers.remove(callback)
                except ValueError: pass
        return cancel

    def _notify(self) -> None:
        for callback in tuple(self._subscribers or ()):
            try: callback()
            except Exception: pass


@dataclass(slots=True)
class MetadataBrokerImpl:
    service: Any
    def library_entries(
        self, *, identity_id: str, scan: bool = False,
    ) -> list[dict[str, Any]]:
        """Private library projection requires a caller-owned exact identity.

        A metadata plugin is never entitled to infer the current GTK profile
        from an omitted argument. Validate before touching Core/Storage and
        forward only the two installed, public projection options.
        """
        if type(identity_id) is not str or not identity_id.strip():
            raise ValueError("identity_id_required")
        if type(scan) is not bool:
            raise ValueError("library_scan_flag_invalid")
        return self.service.library_entries(identity_id=identity_id, scan=scan)

    def library_documentary_entries(self, *, identity_id: str) -> list[dict[str, Any]]:
        """Optional worker-only read of exact local-origin public C labels."""
        if (type(identity_id) is not str or not 0 < len(identity_id) <= 256
                or identity_id != identity_id.strip() or not identity_id.isprintable()):
            raise ValueError("identity_id_required")
        return self.service.library_documentary_entries(identity_id=identity_id)

    def scan(self, **options: Any): return self.service.catalog_scan(**options)
    def reading_preference_snapshot(self, *, identity_id: str):
        """Optional Core-only opt-in feedback snapshot, active identity required.

        Plugins may request this only on an explicit preference-enabled path;
        there is no automatic feedback ingestion from book or provider data.
        """
        return self.service.reading_preference_snapshot(identity_id=identity_id)

    def change_reading_preference(
        self, *, identity_id: str, library_key: str | None = None,
        preference: str | None = None, expected_revision: int,
        user_confirmed: bool = False, clear_all: bool = False,
    ):
        """#4681: explicit feedback writer; Core enforces identity, exact key and CAS.

        Optional additive broker method. A plugin cannot bypass the live
        identity owner, claim a preference from provider metadata, or recover
        from a stale revision by silently retrying.
        """
        return self.service.change_reading_preference(
            identity_id=identity_id, library_key=library_key,
            preference=preference, expected_revision=expected_revision,
            user_confirmed=user_confirmed, clear_all=clear_all,
        )


@dataclass(slots=True)
class ReconciliationBrokerImpl:
    service: Any
    def reconcile_acquisitions(self): return self.service.reconcile_acquisitions()


@dataclass(slots=True)
class IdentityBrokerImpl:
    service: Any
    def identities(self):
        rows=[]
        for identity in getattr(self.service, "identities", ()) or ():
            rows.append({"identity_id": getattr(identity, "identity_id", ""), "name": getattr(identity, "name", ""), "label": getattr(identity, "label", "")})
        return rows
    def select(self, identity_id: str): return self.service.select_identity(identity_id)
    def accounts(self, identity_id: str):
        # Callers must pin identity at entry. No implicit read from the UI
        # selection may influence worker requests or enumerate other profiles.
        if type(identity_id) is not str or not identity_id.strip():
            raise ValueError("identity_id_required")
        return tuple(
            _account_ref(self.service, row)
            for row in self.service.accounts_for_identity(identity_id)
        )
    def statistics(self, identity_id: str, *, window_seconds: int = 2592000):
        # Identical native scope contract as the Core producer. Never pass an
        # omitted/hostile coordinate into a plugin-visible statistics query.
        if (type(identity_id) is not str or not 0 < len(identity_id) <= 256
                or not identity_id.isprintable()
                or identity_id != identity_id.strip()):
            raise ValueError("identity_id_required")
        return self.service.identity_statistics(identity_id, window_seconds=window_seconds)
    def digital_loan_availability(self, identity_id: str):
        # Additive, read-only broker facet; no UI-selected identity fallback,
        # provider GET, session refresh or SQLite mutation at Home rendering.
        from .core.digital_loan_availability import digital_loan_availability
        return digital_loan_availability(self.service, identity_id)
    def consultation_loan_capacity(self, *, kind: str, key: str | None = None):
        from .core.consultation_capacity_view import consultation_capacity_view
        return consultation_capacity_view(self.service, kind=kind, key=key)


@dataclass(slots=True)
class RuntimeCapabilitiesBrokerImpl:
    service: Any

    @staticmethod
    def _formats(download: Any, fallback: Any) -> tuple[str, ...]:
        """Project bounded public format tokens, never runtime objects or prose."""
        values: list[str] = []

        def append(items: Any) -> None:
            if type(items) not in (list, tuple) or len(values) >= 64:
                return
            for value in items[:64]:
                if len(values) >= 64:
                    return
                if type(value) is not str:
                    continue
                normalized = value.strip().casefold()
                if (0 < len(normalized) <= 64 and normalized.isascii()
                        and all(ch.isalnum() or ch in ".+/-_" for ch in normalized)
                        and normalized not in values):
                    values.append(normalized)
                    if len(values) == 64:
                        return

        if type(download) is dict:
            # All declared recipes are eligible; never select by provider name.
            for row in tuple(download.values())[:64]:
                if type(row) is dict:
                    append(row.get("formats"))
        append(fallback)
        return tuple(values)

    def acquisition(self, provider_id: str, *, refresh: bool = False) -> RuntimeAcquisitionCapabilities:
        provider = str(provider_id or "").strip().casefold()
        # Optional Core-owned, source-attested producer. This is NOT a
        # provider plugin callback: Core must verify service ownership before
        # issuing a state bearing provider_attested=True.
        try:
            state_for_provider = getattr(self.service, "runtime_acquisition_state", None)
        except Exception:
            return RuntimeAcquisitionCapabilities(provider_id=provider)
        if not callable(state_for_provider):
            return RuntimeAcquisitionCapabilities(provider_id=provider)
        try:
            state = state_for_provider(provider, force=bool(refresh))
        except Exception:
            # Absent or failed attested producer: never try a foreign runtime.
            return RuntimeAcquisitionCapabilities(provider_id=provider)
        if (type(state) is not dict
                or state.get("provider_attested") is not True
                or type(state.get("provider_id")) is not str
                or state["provider_id"] != provider):
            return RuntimeAcquisitionCapabilities(provider_id=provider)
        caps = state.get("capabilities") if type(state.get("capabilities")) is dict else {}
        download = caps.get("download") if type(caps.get("download")) is dict else {}

        modes: list[str] = []
        declared_modes = state.get("modes")
        if type(declared_modes) in (tuple, list):
            # An attested source can publish its exact modes without a
            # provider-specific decision in the broker's projection.
            for mode in declared_modes[:32]:
                if (type(mode) is str and 0 < len(mode) <= 64
                        and mode.isascii() and mode.replace("_", "").isalnum()
                        and mode not in modes):
                    modes.append(mode)

        try:
            contract_version = int(state.get("contract_version")) if state.get("contract_version") is not None else None
        except (TypeError, ValueError):
            contract_version = None

        return RuntimeAcquisitionCapabilities(
            provider_id=provider,
            available=state.get("available") is True,
            compatible=state.get("compatible") is True,
            operational=state.get("operational") is True,
            contract_version=contract_version,
            modes=tuple(modes),
            formats=self._formats(download, state.get("formats")),
            software_version=(
                state["software_version"][:80]
                if type(state.get("software_version")) is str else ""
            ),
        )


@dataclass(slots=True)
class AdeptProfileBrokerImpl:
    service: Any

    @staticmethod
    def _payload(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        nested = value.get("profile")
        return dict(nested) if isinstance(nested, dict) else dict(value)

    @staticmethod
    def _profile_token(value: Any) -> str:
        # Never stringify arbitrary plugin objects into an identity-binding
        # coordinate. A runtime may return malformed or hostile field values.
        if type(value) is not str or not 0 < len(value) <= 256:
            return ""
        # Reject controls in the original runtime/client value, before strip()
        # could silently erase a trailing newline or tab from an identity key.
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            return ""
        token = value.strip()
        return token

    @classmethod
    def _coherent_profile_field(cls, row: dict[str, Any], canonical: str, alias: str) -> str:
        # Old runtimes may publish either spelling. When both are present
        # their native, bounded values must attest the same coordinate.
        present = [row[key] for key in (canonical, alias) if key in row and row[key] is not None]
        values = [cls._profile_token(value) for value in present]
        if not values or any(not value or value != values[0] for value in values):
            return ""
        return values[0]

    def _ref(self, row: dict[str, Any]) -> AdeptProfileRef:
        stable = self._coherent_profile_field(row, "profile_id", "id")
        name = self._coherent_profile_field(row, "name", "profile")
        if not stable or not name:
            raise AttentionRequired(
                "Le runtime ADEPT ne publie pas de référence de profil stable.",
                code="adept_profile_stable_id_required",
            )
        provisioning = row.get("provisioning") if isinstance(row.get("provisioning"), dict) else {}
        return AdeptProfileRef(
            profile_id=stable,
            name=name,
            complete=row.get("complete") is True,
            fetch_capable=row.get("fetch_capable") is True,
            acsm_fetch_ready=provisioning.get("acsm_fetch_ready") is True,
        )

    def _runtime(self):
        # Runtime acquisition/provisioning is supplied by the installed plugin,
        # not by the historical Kobo-specific LibraryService adapter seam.
        return self.service._required_plugin_service("runtime.kobo-adept")

    def _profile_rows(self) -> list[dict[str, Any]]:
        payload = self._runtime().profiles()
        rows = payload.get("profiles") if type(payload) is dict else None
        # A runtime response is untrusted input, even when produced by an
        # installed plugin. Bound it before iterating/copying any profile rows.
        if type(rows) is list and len(rows) > 2048:
            raise AttentionRequired(
                "Inventaire des profils ADEPT trop volumineux.",
                code="adept_profile_inventory_invalid",
            )
        return [dict(row) for row in rows if type(row) is dict] if type(rows) is list else []

    def profiles(self) -> tuple[AdeptProfileRef, ...]:
        return tuple(self._ref(row) for row in self._profile_rows())

    def _find(self, profile_id: str) -> AdeptProfileRef:
        wanted = self._profile_token(profile_id)
        if not wanted:
            raise AttentionRequired("Profil ADEPT absent ou ambigu.", code="adept_origin_profile_missing")
        matches = [row for row in self.profiles() if row.profile_id == wanted]
        if len(matches) != 1:
            raise AttentionRequired("Profil ADEPT absent ou ambigu.", code="adept_origin_profile_missing")
        return matches[0]

    def bound(self, identity_id: str) -> AdeptProfileRef | None:
        identity = self.service.identity_by_id(str(identity_id or ""))
        if identity is None:
            raise ValueError("unknown identity")
        stable = self.service.storage.adept_profile_binding_get("identity", identity.identity_id)
        return self._find(stable) if stable else None

    def resolve_name(self, profile_id: str) -> str:
        return self._find(profile_id).name

    def bind(self, identity_id: str, profile_id: str) -> AdeptProfileRef:
        identity = self.service.identity_by_id(str(identity_id or ""))
        if identity is None:
            raise ValueError("unknown identity")
        runtime = self._runtime()
        profile = self._find(profile_id)
        if not (profile.complete and profile.fetch_capable and profile.acsm_fetch_ready):
            raise AttentionRequired(
                "Le profil ADEPT n’est pas prêt pour les ACSM.",
                code="adept_profile_not_ready",
            )
        # The installed runtime or local identity may have changed while the
        # inventory was read. Never commit a reference observed under a stale
        # runtime or into an identity that no longer exists.
        if (self._runtime() is not runtime
                or self.service.identity_by_id(identity.identity_id) is not identity):
            raise AttentionRequired(
                "La liaison du profil ADEPT doit être vérifiée à nouveau.",
                code="adept_profile_binding_stale",
            )
        self.service.storage.adept_profile_binding_set("identity", identity.identity_id, profile.profile_id)
        return profile

    def provision(self, name: str, username: str, *, identity_id: str | None = None) -> AdeptProfileRef:
        identity = self.service.identity_by_id(str(identity_id)) if identity_id is not None else None
        if identity_id is not None and identity is None:
            raise ValueError("unknown identity")
        runtime = self._runtime()
        provision = getattr(runtime, "provision_profile", None)
        if not callable(provision):
            raise AttentionRequired(
                "Provisioning de profil ADEPT indisponible.",
                code="adept_profile_provisioning_unsupported",
            )
        shown = self._payload(provision(name, username))
        refresh_capabilities = getattr(runtime, "capabilities", None)
        if callable(refresh_capabilities):
            refresh_capabilities()
        rows = self._profile_rows()
        shown_name = (
            self._coherent_profile_field(shown, "name", "profile")
            if "name" in shown or "profile" in shown
            else self._profile_token(name)
        )
        candidates = [
            row for row in rows
            if shown_name and self._coherent_profile_field(row, "name", "profile") == shown_name
        ]
        # The creation acknowledgement is not an authority to bind a profile.
        # Only one freshly enumerated runtime row can attest its stable ID.
        if len(candidates) != 1:
            raise AttentionRequired(
                "Le profil ADEPT créé est absent ou ambigu.",
                code="adept_profile_provisioning_incomplete",
            )
        profile = self._ref(candidates[0])
        if sum(
            1 for row in rows
            if self._coherent_profile_field(row, "profile_id", "id") == profile.profile_id
        ) != 1:
            raise AttentionRequired(
                "L'identifiant du profil ADEPT est ambigu dans l'inventaire.",
                code="adept_profile_provisioning_incomplete",
            )
        has_ack_id = "profile_id" in shown or "id" in shown
        acknowledged_id = self._coherent_profile_field(shown, "profile_id", "id") if has_ack_id else ""
        if has_ack_id and acknowledged_id != profile.profile_id:
            raise AttentionRequired(
                "Le profil ADEPT créé ne correspond pas au profil observé.",
                code="adept_profile_provisioning_incomplete",
            )
        if not (profile.complete and profile.fetch_capable and profile.acsm_fetch_ready):
            raise AttentionRequired(
                "Le profil ADEPT a été créé mais n’est pas prêt pour les ACSM.",
                code="adept_profile_provisioning_incomplete",
            )
        # A runtime manager may rebind the service during provisioning or
        # capability refresh. Never persist an observation from a stale runtime.
        if self._runtime() is not runtime:
            raise AttentionRequired(
                "Le runtime ADEPT a changé pendant la création du profil.",
                code="adept_profile_provisioning_incomplete",
            )
        if identity is not None:
            # A profile may have been provisioned while local identities were
            # reloaded or removed. Never bind it to a replacement identity
            # with the same string identifier.
            if self.service.identity_by_id(identity.identity_id) is not identity:
                raise AttentionRequired(
                    "L’identité ADEPT a changé pendant la création du profil.",
                    code="adept_profile_provisioning_incomplete",
                )
            self.service.storage.adept_profile_binding_set("identity", identity.identity_id, profile.profile_id)
        return profile


@dataclass(slots=True)
class AdeptLoanBrokerImpl:
    """Public facade over ADEPT binding and read-only loan reconciliation."""

    service: Any

    @staticmethod
    def _profiles(profile_ids: tuple[str, ...]) -> list[str] | None:
        # Empty scope is the only request for Core's origin-based discovery.
        # A malformed explicit scope must never collapse to that unscoped path.
        if type(profile_ids) is not tuple or len(profile_ids) > 2048:
            raise AttentionRequired(
                "Références de profils ADEPT invalides.",
                code="adept_profile_scope_invalid",
            )
        values = []
        for raw in profile_ids:
            profile_id = AdeptProfileBrokerImpl._profile_token(raw)
            if not profile_id:
                raise AttentionRequired(
                    "Références de profils ADEPT invalides.",
                    code="adept_profile_scope_invalid",
                )
            if profile_id not in values:
                values.append(profile_id)
        return values or None

    def reconcile(self, acquisition_id: str, *, profile_ids: tuple[str, ...] = ()):
        return self.service.reconcile_adept_acquisition(
            str(acquisition_id),
            profile_references=self._profiles(profile_ids),
        )

    def choices(self, acquisition_id: str, *, profile_ids: tuple[str, ...] = ()):
        return self.service.adept_loan_choices(
            str(acquisition_id),
            profile_references=self._profiles(profile_ids),
        )

    def attach(self, acquisition_id: str, profile_id: str, adept_loan_id: str):
        return self.service.attach_adept_loan(
            str(acquisition_id),
            str(profile_id),
            str(adept_loan_id),
        )

@dataclass(slots=True)
class DiagnosticsBrokerImpl:
    service: Any

    def snapshot(self):
        """Recent structured events from the one persistent journal."""
        from .core.diagnostic_journal import recent_diagnostics_snapshot
        from .paths import log_file
        return recent_diagnostics_snapshot(log_file())

    def events(
        self, *, source: str = "journal", module: str = "", severity: str = "",
        provider_id: str = "", domain: str = "",
        since: str | None = None, until: str | None = None,
        limit: int = 50, offset: int = 0, reason_code: str = "",
        search: str = "", sort_order: str = "asc",
    ) -> dict[str, Any]:
        """Read only the canonical physical journal, never the memory cache.

        Historical source spellings are temporary aliases, not distinct feeds
        and cannot cause another read or duplicate physical occurrences.
        """
        from .core.diagnostic_journal import query_journal
        from .paths import log_file

        if source not in ("journal", "all", "core_events", "app_log"):
            raise ValueError("unknown diagnostic source")
        if domain or reason_code:
            raise ValueError(
                "legacy domain/reason filters unavailable on canonical journal"
            )
        return query_journal(
            log_file(), search=search, module=module, severity=severity,
            provider_id=provider_id, since=since, until=until,
            limit=limit, offset=offset, sort_order=sort_order,
        )

    def http_trace_status(self):
        from .http_trace import HTTP_TRACE
        return HTTP_TRACE.status()

    def export_http_trace(self, destination: str) -> str:
        from .http_trace import HTTP_TRACE
        return str(HTTP_TRACE.export(destination))

    def export_raw_journal(self) -> bytes:
        """Explicit local export; no provider interaction, no GUI masking."""
        from .core.diagnostic_journal import export_raw_journal
        from .paths import log_file
        return export_raw_journal(log_file())

    def export_raw_journal_file(self, destination: str, *, cancelled=None) -> str:
        """Explicit exclusive local JSON publication using the canonical reader."""
        from .core.diagnostic_journal import write_raw_journal_file
        return str(write_raw_journal_file(self.export_raw_journal, destination, cancelled=cancelled))

    def export_today_journal_zip(self, destination: str, *, cancelled=None) -> str:
        """#3649: create an exclusive private ZIP of today's local journal."""
        from .core.diagnostic_journal_zip import export_daily_journal_zip
        from .paths import log_file
        return str(export_daily_journal_zip(
            log_file(), destination, cancelled=cancelled,
        ))

    def system_status(self):
        from .system_status import system_status
        return system_status(getattr(self.service, "plugin_manager", None))

    def inventory(self) -> tuple[dict[str, Any], ...]:
        """Return the versions and states of the plugin manifests actually loaded."""
        manager = getattr(self.service, "plugin_manager", None) or getattr(self.service, "_plugin_manager", None)
        if manager is None:
            return ()
        rows = []
        for raw in manager.diagnostic():
            row = {
                "plugin_id": str(raw.get("plugin_id") or ""),
                "display_name": str(raw.get("display_name") or raw.get("plugin_id") or ""),
                "type": str(raw.get("type") or ""),
                "version": str(raw.get("version") or ""),
                "package_id": str(raw.get("package_id") or ""),
                "package_version": str(raw.get("package_version") or ""),
                "expected_package_version": str(raw.get("expected_package_version") or ""),
                "package_freshness": str(raw.get("package_freshness") or "unknown"),
                "package_freshness_reason": str(raw.get("package_freshness_reason") or ""),
                "enabled": bool(raw.get("enabled")),
                "state": str(raw.get("state") or "unknown"),
                "builtin": bool(raw.get("builtin")),
                "installed_at": raw.get("installed_at"),
                "reason_code": str(raw.get("reason_code") or ""),
                "capabilities": tuple(str(value) for value in (raw.get("capabilities") or ())),
            }
            rows.append(row)
        return tuple(rows)

    def runtime_diagnostic(self, plugin_id: str) -> dict[str, Any]:
        """Expose bounded process metadata without changing its original values."""
        getter = getattr(self.service, "runtime_diagnostic", None)
        if not callable(getter):
            return {}
        raw = getter(str(plugin_id or ""))
        if not isinstance(raw, dict):
            return {}
        allowed = {
            "operation", "duration_ms", "stdout_bytes", "stderr_bytes",
            "stderr_summary", "returncode", "stdout_mode", "stdout_summary",
            "json_line", "json_column", "launch_error",
        }
        bounded: dict[str, Any] = {}
        for key in allowed:
            if key not in raw:
                continue
            value = raw[key]
            if isinstance(value, str):
                bounded[key] = value[:240]
            elif isinstance(value, (int, float, bool)) or value is None:
                bounded[key] = value
        return bounded

    def active_checks(self) -> tuple[HealthCheckResult, ...]:
        rows: list[HealthCheckResult] = []
        try:
            # Health checks describe the whole local installation, not the
            # profile currently displayed in GTK. A missing scope is
            # deny-empty in LibraryService.accounts_for_identity; enumerate
            # the registered owners explicitly instead of reporting a false
            # healthy zero-source inventory.
            broker = SynchronizationBrokerImpl(self.service)
            identity_ids = tuple(
                identity.identity_id for identity in self.service.identities
            )
            if (any(type(key) is not str or not key.strip() for key in identity_ids)
                    or len(set(identity_ids)) != len(identity_ids)):
                raise ValueError("invalid_diagnostic_identity_inventory")
            sources = tuple(
                source for identity_id in identity_ids
                for source in broker.sources(identity_id)
            )
            if not sources:
                rows.append(HealthCheckResult(
                    "core.sync.sources",
                    "sync",
                    "ok",
                    "Sources configurées",
                    {"count": 0},
                    "core",
                ))
            for source in sources:
                error = str(source.error or "")
                connected = bool(source.connected)
                capable = bool(source.sync_capable)
                status = "error" if error else ("ok" if connected and capable else "warning")
                rows.append(HealthCheckResult(
                    f"core.sync.{source.source_id}",
                    str(source.provider_id or "sync"),
                    status,
                    "Source " + str(source.label or source.provider_id or "configurée"),
                    {
                        "provider_id": source.provider_id,
                        "connected": connected,
                        "sync_capable": capable,
                        "enabled": bool(source.enabled),
                        "last_success": source.last_success,
                        "error": error[:240] if error else "",
                    },
                    "core",
                ))
        except Exception:
            rows.append(HealthCheckResult(
                "core.sync.sources",
                "sync",
                "error",
                "Sources configurées",
                {"code": "sync_sources_unavailable"},
                "core",
            ))

        manager = getattr(self.service, "plugin_manager", None)
        if manager is None:
            manager = getattr(self.service, "_plugin_manager", None)
        if manager is None:
            rows.append(HealthCheckResult(
                "core.plugins",
                "plugins",
                "warning",
                "Plugins",
                {"reason": "plugin manager indisponible"},
                "core",
            ))
            return tuple(rows)

        try:
            providers = tuple(manager.services("provider.library"))
            rows.append(HealthCheckResult(
                "core.providers.loaded",
                "provider.library",
                "ok",
                "Providers chargés",
                {"count": len(providers)},
                "core",
            ))
        except Exception:
            rows.append(HealthCheckResult(
                "core.providers.loaded",
                "provider.library",
                "error",
                "Providers chargés",
                {"code": "providers_unavailable"},
                "core",
            ))

        try:
            contributions = tuple(manager.services("diagnostics.check"))
        except Exception:
            rows.append(HealthCheckResult(
                "core.diagnostics.contributions",
                "diagnostics.check",
                "error",
                "Vérifications plugins",
                {"code": "diagnostic_contributions_unavailable"},
                "core",
            ))
            contributions = ()

        allowed_status = {"ok", "warning", "error", "unknown"}
        for resolved in contributions:
            try:
                checks = tuple(resolved.service.checks())
            except Exception:
                rows.append(HealthCheckResult(
                    f"{resolved.plugin_id}.check",
                    resolved.plugin_id,
                    "error",
                    resolved.plugin_id,
                    {"code": "diagnostic_check_failed"},
                    "plugin",
                ))
                continue
            for item in checks:
                if not isinstance(item, HealthCheckResult):
                    rows.append(HealthCheckResult(
                        f"{resolved.plugin_id}.invalid",
                        resolved.plugin_id,
                        "error",
                        "Résultat de diagnostic invalide",
                        {"code": "invalid_diagnostic_result"},
                        "plugin",
                    ))
                    continue
                status = item.status if item.status in allowed_status else "unknown"
                rows.append(HealthCheckResult(
                    str(item.check_id or resolved.plugin_id)[:160],
                    str(item.component or resolved.plugin_id)[:160],
                    status,
                    str(item.message or item.component or resolved.plugin_id)[:300],
                    dict(item.detail or {}),
                    str(item.scope or "plugin")[:80],
                ))
        return tuple(rows)

    def export_text(self) -> str:
        """Legacy text endpoint, backed by the unmodified persistent journal."""
        from . import __version__
        from .core.diagnostic_journal import journal_text_export
        from .paths import log_file
        return journal_text_export(log_file(), version=__version__)

    def support_report(
        self, *, verbose: bool = False, include_checks: bool = True,
    ):
        from .support_diagnostic import build_support_report
        return build_support_report(
            self.service, verbose=verbose, include_checks=include_checks,
        )

    def export_support_text(self, *, verbose: bool = False) -> str:
        from .support_diagnostic import support_report_text
        return support_report_text(self.service, verbose=verbose)


class DiagnosticsPageBrokerImpl(DiagnosticsBrokerImpl):
    """Page-only diagnostic preferences and scoped passive observations."""

    def provider_health_observations(self, identity_id: str):
        from .core.provider_health_inventory import diagnostic_health_observations
        return diagnostic_health_observations(self.service, identity_id)

    def provider_health_active_observations(self):
        from .core.provider_health_inventory import diagnostic_health_active_observations
        return diagnostic_health_active_observations(self.service)

    def provider_health_selection_current(self, scope, capability, evidence_ref,
                                          capture_id, generation):
        from .core.provider_health_inventory import diagnostic_health_selection_current
        return diagnostic_health_selection_current(
            self.service, scope, capability, evidence_ref, capture_id, generation)

    def provider_health_recipe_options(self):
        from .core.provider_health_recipe import recipe_options
        return recipe_options(self.service)

    def run_provider_health_recipe(self, scope, generation, *, confirmed=False, control=None):
        from .core.provider_health_recipe import run_recipe
        return run_recipe(self.service, scope, generation, confirmed=confirmed, control=control)

    def set_http_trace_include_binary(self, value: bool) -> bool:
        from copy import deepcopy
        from .http_trace import HTTP_TRACE, HTTP_CAPTURE_INCLUDE_BINARY
        from .locking import InterProcessLock
        from .paths import acquisition_lock_file
        if type(value) is not bool:
            raise ValueError("http_capture_preference_invalid")
        with InterProcessLock(acquisition_lock_file()):
            cfg = self.service.config
            draft = deepcopy(cfg)
            draft.set(HTTP_CAPTURE_INCLUDE_BINARY, value)
            draft.save()
            cfg.data = draft.data
            HTTP_TRACE.set_include_binary(value)
        return value


    def capture_retention_policy(self):
        from .core.capture_vault_service import validate_retention_policy
        cfg = self.service.config
        days, volume = validate_retention_policy(
            cfg.get("diagnostics.capture_retention_days", 90),
            cfg.get("diagnostics.capture_retention_bytes", 128 * 1024 * 1024),
        )
        return {"days": days, "volume_bytes": volume}

    def set_capture_retention_policy(self, days: int, volume_bytes: int):
        from copy import deepcopy
        from .core.capture_vault_service import validate_retention_policy
        from .locking import InterProcessLock
        from .paths import acquisition_lock_file
        days, volume_bytes = validate_retention_policy(days, volume_bytes)
        with InterProcessLock(acquisition_lock_file()):
            cfg = self.service.config
            draft = deepcopy(cfg)
            draft.set("diagnostics.capture_retention_days", days)
            draft.set("diagnostics.capture_retention_bytes", volume_bytes)
            draft.save()
            cfg.data = draft.data
        return {"days": days, "volume_bytes": volume_bytes}


class DiagnosticsBrokerFactory(DiagnosticsBrokerImpl):
    """Do not publish the preference writer or the scoping factory to others."""

    def for_plugin(self, plugin_id: str, *, trusted: bool = False):
        cls = DiagnosticsPageBrokerImpl if plugin_id == "ui.page.diagnostics" else DiagnosticsBrokerImpl
        return cls(self.service)


@dataclass(slots=True)
class LibraryNamingBrokerImpl:
    service: Any
    def preview(self, *, title: str, author: str = "", series: str = "", index: str = "", extension: str = "epub") -> str:
        if hasattr(self.service, "preview_library_filename"):
            return self.service.preview_library_filename(title=title, author=author, series=series, index=index, extension=extension)
        stem = f"{author} - {title}" if author else title
        safe = self.service.acquisition._safe_filename(stem or "document")
        ext = str(extension or "epub").lstrip(".")
        return f"{safe}.{ext}"


    def audit_placements(self, *, identity_id: str, control=None):
        from .core.library_physical_naming_audit import audit_physical_names
        return audit_physical_names(self.service, identity_id=identity_id, control=control)


def build_public_brokers(service: Any, *, task_admission=None) -> dict[str, object]:
    from .http_trace import HTTPX_TRANSPORT
    from .core.http_plain_delivery import PublicDownloadBroker
    from .core.library_audit_broker import LibraryReconciliationReadBrokerImpl
    from .core.device_usb_execution_broker import ReaderUsbExecutionBrokerImpl
    artifact_execution = ArtifactExecutionBrokerImpl(service)
    return {
        "catalog": CatalogBrokerImpl(service),
        "acquisition": AcquisitionBrokerImpl(service),
        "sync": SynchronizationBrokerImpl(service),
        "metadata": MetadataBrokerImpl(service),
        "reconciliation": ReconciliationBrokerImpl(service),
        "identities": IdentityBrokerImpl(service),
        "runtime.capabilities": RuntimeCapabilitiesBrokerImpl(service),
        "adept.profiles": AdeptProfileBrokerImpl(service),
        "adept.loans": AdeptLoanBrokerImpl(service),
        "diagnostics": DiagnosticsBrokerFactory(service),
        "httpx": HTTPX_TRANSPORT,
        "http.public_download": PublicDownloadBroker(service),
        "library.naming": LibraryNamingBrokerImpl(service),
        "artifact.execution": artifact_execution,
        "library.read": LibraryReadBrokerImpl(service),
        "library.reconciliation.read": LibraryReconciliationReadBrokerImpl(service),
        "library.maintenance": LibraryMaintenanceBrokerImpl(service),
        "artifact.routing": ArtifactRoutingBrokerImpl(service, artifact_execution),
        # P1 #4985: Core-only USB execution, no provider rights inferred.
        "reader.usb": ReaderUsbExecutionBrokerImpl(service),
        "cache": CacheBrokerImpl(service),
        "tasks": TaskBrokerImpl(service, shared_admission=task_admission),
    }
