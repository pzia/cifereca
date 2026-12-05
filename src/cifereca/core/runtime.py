from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

from ..config import Config
from ..diagnostics import Diagnostics
from ..plugins import PackageStore, PluginConfigStore, PluginManager, PluginStateStore
from ..services import LibraryService
from ..brokers import build_public_brokers
from ..storage import Storage
from .llm_service import optional_llm_service
from ..task_admission import SharedTaskAdmission
from .notice_c_work_runtime import NoticeWorkRuntime, validate_notice_work_admission
from .notice_c_reparse_execution import PublicReplayRegistry
from .notice_consolidator_trusted_registry import TrustedConsolidatorRegistry
from .periodic import PeriodicCoordinator


@dataclass(slots=True)
class CiferecaCore:
    """Composition root for the cifereca 0.9.2 core.

    GTK and CLI share one Config/Storage/PluginManager/LibraryService graph.
    Concrete providers, DRM handlers, transports and storage targets are
    supplied only through Plugin API services.
    """

    config: Config
    storage: Storage
    diagnostics: Diagnostics
    library: LibraryService
    plugins: PluginManager
    brokers: dict[str, object] = field(default_factory=dict, repr=False)
    notice_work: NoticeWorkRuntime | None = field(default=None, repr=False)
    _notice_age_hold: object = field(default=None, init=False, repr=False)
    _periodic: PeriodicCoordinator | None = field(default=None, repr=False)

    @classmethod
    def open(
        cls,
        *,
        config_path: Path | None = None,
        database_path: Path | None = None,
        diagnostics_enabled: bool | None = None,
        diagnostics_level: str | None = None,
        builtin_ui: bool = True,
        no_plugins: bool = False,
        force_plugins: tuple[str, ...] = (),
        activate_plugins: bool = True,
        notice_work_admission: SharedTaskAdmission | None = None,
        notice_replay_registry: PublicReplayRegistry | None = None,
        notice_age_registry: TrustedConsolidatorRegistry | None = None,
        notice_age_search_scope: str | None = None,
        notice_age_desktop_config: bool = False,
    ) -> Self:
        # Explicit trusted composition/acceptance option only; ordinary
        # CLI and GTK startup retain their current admission and behavior.
        if notice_replay_registry is not None and (
                type(notice_replay_registry) is not PublicReplayRegistry
                or notice_work_admission is None):
            raise ValueError("notice_reparse_invalid_registry")
        if notice_age_registry is not None and (
                type(notice_age_registry) is not TrustedConsolidatorRegistry
                or notice_work_admission is None or no_plugins
                or not notice_age_registry.public_age_digests()):
            raise ValueError("invalid_trusted_consolidator_archives")
        if notice_age_search_scope is not None:
            from .notice_consolidator_selection import _identifier
            if notice_age_registry is None or not _identifier(notice_age_search_scope, max_len=160):
                raise ValueError("notice_descriptive_invalid_search_scope")
        if notice_work_admission is not None:
            validate_notice_work_admission(notice_work_admission)
        config = Config(config_path) if config_path is not None else Config()
        from ..http_trace import HTTP_TRACE, http_capture_include_binary
        HTTP_TRACE.set_include_binary(http_capture_include_binary(config))
        if notice_age_desktop_config is True:
            if (notice_age_registry is not None or notice_age_search_scope is not None
                    or notice_work_admission is None or no_plugins):
                raise ValueError("notice_descriptive_invalid_desktop_composition")
            from .notice_consolidator_desktop import desktop_age_configuration
            notice_age_registry, notice_age_search_scope = desktop_age_configuration(
                config.get("notice_c.public_age_deployment", None),
            )
        # Normal Search also reviews approved witnesses without the optional
        # work pump; both paths must use the same configured destination.
        capture_directory = None
        configured = config.get("diagnostics.regression_capture_directory", None)
        if configured is not None:
            if type(configured) is not str or not configured.strip() or "\x00" in configured:
                raise ValueError("notice_capture_invalid_directory")
            try:
                capture_directory = Path(configured).expanduser()
            except (ValueError, RuntimeError):
                raise ValueError("notice_capture_invalid_directory") from None
            if not capture_directory.is_absolute():
                raise ValueError("notice_capture_invalid_directory")
        diagnostics = Diagnostics(
            enabled=True if diagnostics_enabled is None else bool(diagnostics_enabled),
            level=str(config.get("diagnostics.level", "normal")) if diagnostics_level is None else diagnostics_level,
        )
        storage = Storage(database_path) if database_path is not None else Storage()
        storage.purge_expired()
        library = LibraryService(config, storage, diagnostics)
        library._notice_regression_capture_directory = capture_directory
        from .provider_health_projection import PassiveHealth
        library._provider_health = PassiveHealth()
        library._provider_health.set_enabled(config.get('diagnostics.provider_health_enabled', False) is True)
        package_store = PackageStore(
            (database_path.parent / "plugins" / "packages") if database_path is not None else None
        )
        state_store = (
            PluginStateStore(config_path.parent / "plugins-state.json")
            if config_path is not None else PluginStateStore()
        )
        plugin_config_store = (
            PluginConfigStore(config_path.parent / "plugins-config.json")
            if config_path is not None else PluginConfigStore()
        )
        brokers = (build_public_brokers(library) if notice_work_admission is None
                   else build_public_brokers(library, task_admission=notice_work_admission))
        from .capture_vault_service import CoreCaptureVault, capture_scope_authorizer
        from .provider_health_inventory import diagnostic_health_selection_current
        from .provider_health_recipe import recipe_options
        from ..paths import data_dir
        capture_root = database_path.parent if database_path is not None else data_dir(create=False)
        from .provider_health_replay import (
            replay_archived_observation, snapshot_published_provider_source,
        )
        from .status import CoreStatus
        periodic = PeriodicCoordinator()
        status = CoreStatus(library, library._provider_health, periodic, brokers["tasks"])
        brokers["status"] = status
        brokers["capture.vault"] = CoreCaptureVault(
            capture_root / "capture-vault-v1", config.path.parent / "capture-secrets",
            authorize_scope=capture_scope_authorizer(library),
            health=library._provider_health,
            periodic=periodic,
            provider_source=lambda provider_id: snapshot_published_provider_source(plugins, library, provider_id),
            provider_replay=lambda *args: replay_archived_observation(plugins, *args, library=library),
            selection_current=lambda *args: diagnostic_health_selection_current(library, *args),
            restore_current=lambda scope, generation: any(
                row["scope"] == scope and row["generation"] == generation
                for row in recipe_options(library)),
            policy=lambda: (config.get('diagnostics.capture_retention_days', 90),
                            config.get('diagnostics.capture_retention_bytes', 128 * 1024 * 1024)),
        )
        # All three tools are optional. Register read factories, not plugin
        # instances, before the manager constructs its activation leases.
        from .maintenance_read_ports import maintenance_read_ports
        brokers.update(maintenance_read_ports(library))
        if builtin_ui:
            # Capability marker only. The actual page mount is the scoped UI
            # host method; no window or execution authority lives in a broker.
            brokers["maintenance.page.host"] = object()
        notice_work = (None if notice_work_admission is None else
                       NoticeWorkRuntime(storage, brokers["tasks"],
                                         replay_registry=notice_replay_registry, diagnostics=diagnostics,
                                         capture_directory=capture_directory))
        if notice_work is not None:
            # Private Core worker port, not a plugin broker.
            library._notice_work_recover_search = notice_work.recover_search_sources
            library._notice_work_search_committed = notice_work.request_tick
        llm = optional_llm_service(config)
        from .notice_descriptive_selection_store import revoke_descriptive_plugin_selections
        plugins = PluginManager(
            builtin_ui=builtin_ui,
            headless=not builtin_ui,
            disable_plugins=no_plugins,
            force_plugins=force_plugins,
            brokers=brokers,
            core_services={"llm": llm} if llm is not None else {},
            package_store=package_store,
            state_store=state_store,
            config_store=plugin_config_store,
            diagnostics=diagnostics,
            before_plugin_retire=lambda ids: revoke_descriptive_plugin_selections(storage, ids),
        )
        if activate_plugins:
            plugins.activate()
        library.attach_plugin_manager(plugins)
        if notice_work is not None and activate_plugins and not no_plugins:
            from .notice_c_purchase_runtime import install_purchase_runtime
            install_purchase_runtime(library, notice_work)
            if notice_replay_registry is None:
                from .notice_c_public_search_replay import qualify_public_search_replay
                from .notice_c_public_search_replay import _anonymous_session

                def register_search_replay(session, source, receipt, identity_id):
                    # The admitted Search producer must still be the exact
                    # registered public singleton, enabled for this profile.
                    provider_id = getattr(session, "provider_id", None)
                    if not _anonymous_session(session, provider_id):
                        return False
                    with library._source_context_lock:
                        key = library._session_key(provider_id, "__public__")
                        if (library._sessions.get(key) is not session
                                or library._provider_enabled_for_identity(
                                    provider_id, identity_id) is not True):
                            return False
                        capability = session.public_search_replay_capability()
                        port = qualify_public_search_replay(session, capability)
                        return notice_work.register_search_replay(source, receipt, port)

                library._notice_work_register_search_replay = register_search_replay
            library._notice_work_request_public_replay = notice_work.request_public_replay
        core = cls(
            config=config,
            storage=storage,
            diagnostics=diagnostics,
            library=library,
            plugins=plugins,
            brokers=brokers,
            notice_work=notice_work,
            _periodic=periodic,
        )
        if notice_age_registry is not None:
            try:
                if not core.install_notice_age_execution(notice_age_registry):
                    raise ValueError("notice_work_invalid_public_age_port")
                if notice_age_search_scope is not None:
                    from .notice_c_public_age_producer import request_current_public_age_txn
                    digests = notice_age_registry.public_age_digests()

                    def request_search_age(db, *, target_edition_id, group_document, now):
                        if notice_work.documentary_revision() is None:
                            return None
                        return request_current_public_age_txn(
                            db, target_edition_id=target_edition_id,
                            scope=notice_age_search_scope, group_document=group_document,
                            now=now, implementation_digests=digests,
                        )

                    library._notice_work_request_search_age_txn = request_search_age
            except Exception:
                core.close()
                raise
        brokers["capture.vault"].start_maintenance()
        status.start()
        return core

    def install_notice_age_execution(self, registry):
        """Trusted startup owner only; explicitly provision independent archives.

        No trust is derived from installed package receipts or plugin config.
        Must run before the first Notice C heartbeat.
        """
        from .notice_c_public_age_execution import prepare_exact_public_age
        from contextlib import contextmanager

        if type(registry) is not TrustedConsolidatorRegistry:
            raise ValueError("invalid_trusted_consolidator_archives")
        if self.notice_work is None or self.plugins._disable_plugins:
            return False
        digests = registry.public_age_digests()
        if not digests:
            return False

        @contextmanager
        def hold(pin):
            with self.plugins.hold_descriptive_lifecycle():
                with registry.hold_selected(self.plugins, pin) as candidate:
                    yield candidate

        installed = self.notice_work.install_public_age_execution(
            lambda spec, control: prepare_exact_public_age(
                self.storage, spec, control, hold_selected=hold,
            ),
            implementation_digests=digests,
        )
        if installed:
            self._notice_age_hold = hold
        return installed

    def read_notice_age(self, *, target_edition_id, scope, group_document=None):
        """Trusted Core consumer; same authority as the admitted worker.

        No reducer execution or scheduling, no interpretation or fallback.
        Call from a Core worker, never synchronously from GTK.
        """
        from .notice_c_public_age_read import PublicAgeRead, read_public_age_result
        from .notice_c_cover_index import canonical_cover_document_ref
        from .notice_consolidator_selection import _identifier

        canonical_cover_document_ref(target_edition_id)
        if not _identifier(scope, max_len=160):
            raise ValueError("notice_descriptive_invalid_read_scope")
        hold = self._notice_age_hold
        if hold is None or self.notice_work is None or self.notice_work.documentary_revision() is None:
            return PublicAgeRead("unavailable")
        return read_public_age_result(
            self.storage, target_edition_id=target_edition_id, scope=scope,
            hold_selected=hold, group_document=group_document,
        )

    def configure_notice_consolidator(
        self, payload, *, expected_sha256, canonical_type, scope,
        selected_plugin_id, selected_version, expected_generation,
    ):
        """Trusted lifecycle owner only; explicit independently verified archive.

        Call on the serialized plugin lifecycle owner, not a plugin broker.
        This selects configuration, never schedules execution.
        """
        from .notice_descriptive_active_config import reconcile_active_descriptive_selection
        with self.plugins.hold_descriptive_lifecycle():
            return reconcile_active_descriptive_selection(
                self.storage, self.plugins, payload, expected_sha256=expected_sha256,
                canonical_type=canonical_type, scope=scope,
                selected_plugin_id=selected_plugin_id, selected_version=selected_version,
                expected_generation=expected_generation,
            )

    @staticmethod
    def abort_directory_migration(*, config_path: Path | None = None, database_path: Path | None = None):
        """Recovery entry point that intentionally does not connect providers."""
        import os
        from ..identities.directory_migration import DirectoryMigration
        from ..locking import InterProcessLock
        from ..paths import acquisition_lock_file
        config = Config(config_path); storage = Storage(database_path)
        root = Path(os.path.expandvars(os.path.expanduser(str(config.get("library.directory", "~/EBooks")))))
        if not root.is_absolute(): root = Path.home() / root
        with InterProcessLock(acquisition_lock_file()):
            return DirectoryMigration(config, storage, root).abort()

    def provider_health_inventory(self):
        from .provider_health_inventory import installed_health
        return installed_health(self.plugins, self.library._provider_health)

    def drain_provider_health_transitions(self):
        return self.library._provider_health.drain_transitions()

    def close(self) -> None:
        self._notice_age_hold = None
        status = self.brokers.get("status")
        if status is not None:
            status.close()
        if self._periodic is not None:
            self._periodic.close()
        health = getattr(self.library, '_provider_health', None)
        if health is not None:
            health.close()
        if self.notice_work is not None:
            self.notice_work.close()
        self.plugins.close()
        seen: set[int] = set()
        for broker in self.brokers.values():
            marker = id(broker)
            if marker in seen:
                continue
            seen.add(marker)
            close = getattr(broker, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        self.library.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
