from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Protocol, TypedDict, runtime_checkable
from .digital_loan_availability import DigitalLoanAvailability
from .models import (
    AccountRef, ActionStatistics, AdeptProfileRef, ArtifactFormat, ArtifactInputLease, ArtifactOutputLease, ArtifactRef, ArtifactRoutePlan,
    ArtifactRouteRequest, ArtifactRouteTarget, ArtifactTransferResult, ArtifactVariant, CacheNamespaceInfo, CachePurgeResult, CatalogSearchBatch, CatalogSearchSummary, CatalogueSourceCapability, LibraryMutationPlan,
    HealthCheckResult, LibraryMutationRequest, LibraryMutationResult, LogicalBookArtifacts, RuntimeAcquisitionCapabilities, SyncRequest, SyncResult, SyncSourceRef,
    TaskControl, TaskHandle, TransformRequest, TransformResult,
    ReleaseInstallationSnapshot, ReleaseUpdatePreview,
)

@runtime_checkable
class ReaderUsbExecutionBroker(Protocol):
    """#4985: trusted CoreUI USB preview and one-book confirmation boundary.

    Confirmation types are validated by the Core executor; the interface
    does not accept GTK-invented copy-rights witnesses or policy callbacks.
    Untrusted plugins are denied via the broker's for_plugin guard.
    """

    def completed_copy_operation(
        self, *, identity_id: str, device_id: str, artifact_id: str,
    ) -> str | None: ...

    def preview(
        self, *, identity_id: str, device_id: str, mountpoint: Path,
    ) -> Any: ...

    def execute_one(
        self, *, confirmation: Any, mountpoint: Path,
        expected_profile_epoch: int,
        check_cancelled: Callable[[], None] | None = None,
    ) -> Any: ...


@runtime_checkable
class ReleaseUpdateReadBroker(Protocol):
    """#1005: optional read-only public broker. No apply operation exists."""
    def installation(self) -> ReleaseInstallationSnapshot: ...
    def preview_release(self, announcement: Mapping[str, object]) -> ReleaseUpdatePreview: ...


@runtime_checkable
class CatalogBroker(Protocol):
    def search(self, query: str, **options: Any) -> list[Any]: ...
    def search_progressive(self, query: str, *, on_batch: Callable[[CatalogSearchBatch], None], control: TaskControl | None = None, **options: Any) -> CatalogSearchSummary: ...
    def holdings(self, item: Any, **options: Any) -> Any: ...
    def searchable_providers(self) -> list[tuple[str, str]]: ...
    def catalog_entries(self, **options: Any) -> list[Mapping[str, Any]]: ...

@runtime_checkable
class KnownPublicNoticeBroker(Protocol):
    """Optional worker-only partial documentary query, never an offer/session."""
    def known_public_notices(
        self, query: str, *, scope: str = "all", provider_ids: tuple[str, ...] = (),
    ) -> list[Any]: ...


@runtime_checkable
class PublicNoticeRankingGroupBroker(Protocol):
    """Optional facet on a reader-scoped catalogue broker.

    Return an opaque equality key for a native, already attested public C
    document at one revision, or None for absent/invalid evidence or a
    revoked scope. Use only within the current ranking computation, never
    as a possession key, action target, live lease or persisted identifier.
    Do not reconstruct keys, merge titles, modify source rows or grant rights.
    No I/O. Original occurrences remain available to their ordinary guards.
    """
    def public_c_ranking_group_key(self, item: object) -> str | None: ...


@runtime_checkable
class LibraryCoverAuditBroker(Protocol):
    """Optional read-only worker facet of the catalog broker (#3995).

    Schema 2: status partial/unavailable, entries, N1 counters
    embedded/origin/catalog/ambiguous/missing/unknown, independent n2
    (same counters plus pending), and n3 (digest_valid, signature_valid,
    not_validated, not_applicable, unknown). Each level sums to entries.
    No population/download, no rights, no cross-identity traversal.
    Unobserved entries (including the bounded probe limit) are unknown.
    """
    def library_cover_audit(self, *, identity_id: str) -> Mapping[str, Any]: ...


@runtime_checkable
class CatalogueSourceInventoryBroker(Protocol):
    """Optional additive read-only facet on the existing catalog broker.

    This is NOT a catalogue refresh or installation capability. Clients must
    feature-detect; historical CatalogBroker remains source-compatible.
    """
    def catalogue_source_capabilities(
        self, identity_id: str | None = None,
    ) -> tuple[CatalogueSourceCapability, ...]: ...


@runtime_checkable
class AcquisitionBroker(Protocol):
    def can_download(self, item: Any) -> bool: ...
    def eligible_accounts(self, item: Any, *, identity_id: str) -> tuple[AccountRef, ...]: ...
    def acquire(self, item: Any, *, identity_id: str | None = None, account_id: str | None = None) -> Any: ...
    def import_acsm(self, path: Any, **options: Any) -> Any: ...

@runtime_checkable
class SynchronizationBroker(Protocol):
    def sources(self, identity_id: str | None = None) -> tuple[SyncSourceRef, ...]: ...
    def set_enabled(self, source_id: str, enabled: bool) -> SyncSourceRef: ...
    def preview_local_materialization(
        self, source_id: str, *, verify_local_files: bool = False,
    ) -> SyncResult: ...
    def audit_local_reconciliation(self, source_id: str) -> SyncResult: ...
    def prepare_local_materialization(self, source_id: str) -> SyncResult: ...
    def materialize_source(self, source_id: str, confirmation_token: str, control: TaskControl | None = None) -> SyncResult: ...
    def synchronize_source(self, source_id: str, request: SyncRequest | None = None, control: Any = None) -> SyncResult: ...
    def synchronize(self, request: SyncRequest, control: Any = None) -> SyncResult: ...
    def subscribe(self, callback: Any) -> Any: ...

@runtime_checkable
class SourceSyncConsentBroker(Protocol):
    """Optional source-wide acquisition ON/OFF, independent of resource IDs.

    Read is local. Set is an explicit user preference, never an inventory
    side effect. Pass the revision returned by read (None on first opt-in).
    A stale revision rejects the update; OFF also advances the generation.
    """
    def source_sync_consent(self, source_id: str) -> Mapping[str, object]: ...
    def set_source_sync_consent(
        self, source_id: str, *, enabled: bool, expected_revision: str | None,
    ) -> Mapping[str, object]: ...


@runtime_checkable
class SourceInventoryRefreshScheduleBroker(Protocol):
    """Optional schedule/dispatch for per-source inventory and rights only."""
    def inventory_refresh_schedule(self, source_id: str) -> Mapping[str, object]: ...
    def set_inventory_refresh_schedule(
        self, source_id: str, mode: str, *, interval_minutes: int = 60,
    ) -> Mapping[str, object]: ...
    def synchronize_scheduled_inventory(
        self, identity_id: str, trigger: str, *, control: TaskControl | None = None,
    ) -> SyncResult: ...


@runtime_checkable
class MetadataBroker(Protocol):
    def library_entries(
        self, *, identity_id: str, scan: bool = False,
    ) -> list[Mapping[str, Any]]:
        """Explicit identity-bound library view, never an implicit UI profile."""
        ...
    def scan(self, **options: Any) -> Mapping[str, Any]: ...

@runtime_checkable
class LibraryDocumentaryReadBroker(Protocol):
    """Optional worker-only extension of the ordinary metadata read.

    The same owner-scoped rows may include public_documentary, a mapping
    containing only subjects and/or series tuples of literal public labels
    from an exactly bound local C. Missing labels mean no qualified evidence,
    not absence of themes. Native metadata, rights and cover priority are
    unchanged. No scan or provider calls; the snapshot is not a live lease.
    """
    def library_documentary_entries(
        self, *, identity_id: str,
    ) -> list[Mapping[str, Any]]: ...


@runtime_checkable
class ReconciliationBroker(Protocol):
    def reconcile_acquisitions(self) -> Mapping[str, Any]: ...

@runtime_checkable
class IdentityBroker(Protocol):
    def identities(self) -> list[Mapping[str, Any]]: ...
    def select(self, identity_id: str) -> Any: ...
    def accounts(self, identity_id: str) -> tuple[AccountRef, ...]:
        """Read only accounts of the explicitly supplied identity.

        Omitted, blank or malformed coordinates cannot inherit a GTK
        navigation selection or enumerate across profiles.
        """
        ...
    def statistics(self, identity_id: str, *, window_seconds: int = 2592000) -> Mapping[str, Any]: ...


@runtime_checkable
class DigitalLoanAvailabilityReadBroker(Protocol):
    """Optional facet on 'identities'; old IdentityBroker remains compatible.

    A no-argument getter is deliberately absent: callers must pin the
    effective profile ID and feature-detect this method.
    """
    def digital_loan_availability(
        self, identity_id: str,
    ) -> tuple[DigitalLoanAvailability, ...]: ...


@runtime_checkable
class RuntimeCapabilitiesBroker(Protocol):
    def acquisition(self, provider_id: str, *, refresh: bool = False) -> RuntimeAcquisitionCapabilities: ...


@runtime_checkable
class AdeptProfileBroker(Protocol):
    def profiles(self) -> tuple[AdeptProfileRef, ...]: ...
    def bound(self, identity_id: str) -> AdeptProfileRef | None: ...
    def resolve_name(self, profile_id: str) -> str: ...
    def bind(self, identity_id: str, profile_id: str) -> AdeptProfileRef: ...
    def provision(self, name: str, username: str, *, identity_id: str | None = None) -> AdeptProfileRef: ...


@runtime_checkable
class AdeptLoanBroker(Protocol):
    def reconcile(self, acquisition_id: str, *, profile_ids: tuple[str, ...] = ()) -> Mapping[str, Any]: ...
    def choices(self, acquisition_id: str, *, profile_ids: tuple[str, ...] = ()) -> Mapping[str, Any]: ...
    def attach(self, acquisition_id: str, profile_id: str, adept_loan_id: str) -> Mapping[str, Any]: ...


@runtime_checkable
class CacheBroker(Protocol):
    def get(self, key: str, default: Any = None) -> Any: ...
    def put(self, key: str, value: Any, *, ttl_seconds: int = 300) -> None: ...
    def delete(self, key: str) -> bool: ...
    def get_or_compute(self, key: str, producer: Callable[[], Any], *, ttl_seconds: int = 300) -> Any: ...
    def namespaces(self) -> tuple[CacheNamespaceInfo, ...]: ...
    def purge(self, namespace_id: str = "", *, expired_only: bool = False) -> CachePurgeResult: ...


@runtime_checkable
class TaskBroker(Protocol):
    def submit(
        self,
        operation: Callable[[TaskControl], Any],
        *,
        priority: int = 40,
        label: str = "",
        kind: str = "plugin",
        on_progress: Callable[[int | None, int | None, str], None] | None = None,
    ) -> TaskHandle: ...

@runtime_checkable
class DiagnosticsBroker(Protocol):
    def snapshot(self) -> tuple[Mapping[str, Any], ...]:
        """Latest structured physical journal occurrences, in chronological order."""
        ...
    def events(
        self, *, source: str = "journal", module: str = "", severity: str = "",
        provider_id: str = "",
        since: str | None = None, until: str | None = None,
        limit: int = 50, offset: int = 0, reason_code: str = "",
        search: str = "", sort_order: str = "asc",
    ) -> Mapping[str, Any]: ...
    def system_status(self) -> Mapping[str, Any]: ...
    def inventory(self) -> tuple[Mapping[str, Any], ...]: ...
    def runtime_diagnostic(self, plugin_id: str) -> Mapping[str, Any]: ...
    def active_checks(self) -> tuple[HealthCheckResult, ...]: ...
    def export_raw_journal(self) -> bytes: ...

    def export_today_journal_zip(
        self, destination: str, *, cancelled: Callable[[], bool] | None = None,
    ) -> str:
        """Optional #3649 local-only Diagnostics capability.

        Creates a 0600 ZIP of the current local day without UI filters or
        overwriting existing files. Older brokers may omit this method.
        """
        ...

    def http_trace_status(self) -> Mapping[str, Any]: ...
    def export_http_trace(self, destination: str) -> str:
        """Explicit confirmed private export, only with effective Trace active.

        Atomically creates a new ZIP; never overwrites an existing file.
        """
        ...
    def export_text(self) -> str: ...
    def support_report(
        self, *, verbose: bool = False, include_checks: bool = True,
    ) -> Mapping[str, Any]: ...
    def export_support_text(self, *, verbose: bool = False) -> str: ...

@runtime_checkable
class DiagnosticsHttpPolicyBroker(Protocol):
    """Optional preference extension supplied only to the Diagnostics page.

    The setting is independent of the effective Trace level. Existing
    DiagnosticsBroker implementations need not implement this extension.
    """

    def set_http_trace_include_binary(self, value: bool) -> bool: ...


@runtime_checkable
class DiagnosticsProviderHealthBroker(Protocol):
    """Optional page-only passive projection; never triggers provider I/O."""

    def provider_health_observations(
        self, identity_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Only the current explicit identity and registered public scopes.

        Rows carry scope coordinates, capability, outcome, version, observation
        time and role. Private uniquely owned evidence may expose opaque
        evidence/capture references and an opaque generation tuple; none is
        permission to archive or export.
        """
        ...

    def provider_health_active_observations(self) -> tuple[Mapping[str, Any], ...]:
        """Resolve the current identity only, for the explicit page refresh."""
        ...

    def provider_health_selection_current(
        self, scope: Any, capability: str, evidence_ref: str,
        capture_id: str | None, generation: tuple,
    ) -> bool:
        """Revalidate the exact selection before consented local work."""
        ...


@runtime_checkable
class DiagnosticsProviderRecipeBroker(Protocol):
    """Page-only explicit read recipe; no activation, reconnection or mutation."""
    def provider_health_recipe_options(self) -> tuple[Mapping[str, Any], ...]: ...
    def run_provider_health_recipe(self, scope: Any, generation: tuple, *,
                                   confirmed: bool = False,
                                   control: TaskControl | None = None) -> tuple[Mapping[str, str], ...]: ...


@runtime_checkable
class DiagnosticsCaptureRetentionBroker(Protocol):
    """Optional Core-owned common capture retention settings."""
    def capture_retention_policy(self) -> Mapping[str, int]: ...
    def set_capture_retention_policy(self, days: int, volume_bytes: int) -> Mapping[str, int]: ...


@runtime_checkable
class LibraryNamingBroker(Protocol):
    def preview(self, *, title: str, author: str = "", series: str = "", index: str = "", extension: str = "epub") -> str: ...

class PhysicalNamingAuditReport(TypedDict):
    physical_schema: Literal[1]
    status: Literal["complete", "partial", "unavailable"]
    total: int
    conforming: int
    deviating: int
    missing: int
    unavailable: int
    ambiguous: int
    unexamined: int


@runtime_checkable
class LibraryPhysicalNamingReadBroker(Protocol):
    """Optional extension of library.naming; no paths, titles or write method."""
    def audit_placements(self, *, identity_id: str,
                         control: TaskControl | None = None) -> PhysicalNamingAuditReport: ...


@runtime_checkable
class ArtifactExecutionBroker(Protocol):
    def input_lease(self, artifact: ArtifactRef, *,
                    identity_id: str | None = None,
                    placement_id: str | None = None) -> ArtifactInputLease: ...
    def output_lease(self, source: ArtifactRef, *, output_format: ArtifactFormat,
                     proposed_filename: str = "", variant_kind: str = "",
                     identity_id: str | None = None,
                     placement_id: str | None = None) -> ArtifactOutputLease: ...
    def commit_variant(self, *, source: ArtifactRef, destination: ArtifactOutputLease, result: TransformResult, transformer_plugin_id: str, profile_plugin_id: str | None = None, options_fingerprint: str = "") -> ArtifactRef: ...
    def abort_output(self, destination: ArtifactOutputLease) -> None: ...
    def execute_transform(self, request: TransformRequest, *, transformer_plugin_id: str = "", control: TaskControl | None = None) -> ArtifactRef: ...
    def variants(self, source: ArtifactRef) -> tuple[ArtifactVariant, ...]: ...

@runtime_checkable
class LibraryReconciliationReadBroker(Protocol):
    """Optional offline counts/progress only; no private cases or repair API."""
    def audit(self, *, identity_id: str, control: TaskControl | None = None) -> Mapping[str, Any]: ...


@runtime_checkable
class LibraryReadBroker(Protocol):
    """Read logical books globally (legacy) or with an explicit identity scope."""
    def book(self, book_id: str, *, identity_id: str | None = None) -> LogicalBookArtifacts | None: ...
    def artifact(self, artifact_id: str, *, identity_id: str | None = None) -> ArtifactRef | None: ...
    def for_artifact(self, artifact_id: str, *, identity_id: str | None = None) -> LogicalBookArtifacts | None: ...
    def preferred_artifact(self, book_id: str, *, purpose: str = "read",
                           identity_id: str | None = None) -> ArtifactRef | None: ...

@runtime_checkable
class LibraryMaintenanceBroker(Protocol):
    def plan(self, request: LibraryMutationRequest) -> LibraryMutationPlan: ...
    def run(self, plan: LibraryMutationPlan, control: TaskControl | None = None) -> LibraryMutationResult: ...

@runtime_checkable
class ArtifactRoutingBroker(Protocol):
    def targets(self, request: ArtifactRouteRequest) -> tuple[ArtifactRouteTarget, ...]: ...
    def plan(self, request: ArtifactRouteRequest) -> ArtifactRoutePlan: ...
    def transfer(self, plan: ArtifactRoutePlan, control: TaskControl | None = None) -> ArtifactTransferResult: ...

__all__ = ["ReleaseUpdateReadBroker", "CatalogBroker", "CatalogueSourceInventoryBroker", "AcquisitionBroker", "SynchronizationBroker", "MetadataBroker", "ReconciliationBroker", "IdentityBroker", "DiagnosticsBroker", "LibraryNamingBroker", "RuntimeCapabilitiesBroker", "AdeptProfileBroker", "AdeptLoanBroker",
    "PhysicalNamingAuditReport", "LibraryPhysicalNamingReadBroker", "ArtifactExecutionBroker", "LibraryReadBroker", "LibraryReconciliationReadBroker", "LibraryMaintenanceBroker", "ArtifactRoutingBroker", "CacheBroker", "TaskBroker"]
