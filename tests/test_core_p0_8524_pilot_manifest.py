"""#8524: exact, expiring, one-shot pilot confirmation on disposable Core."""
from dataclasses import replace

import pytest

from cifereca.core import library_organizer_pilot_manifest as manifest
from cifereca.core.library_organizer_execution import _execution_fence_current
from cifereca.locking import InterProcessLock
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot
from cifereca.config import Config
from cifereca.core.runtime import CiferecaCore
from cifereca.paths import acquisition_lock_file
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from cifereca.core.library_organizer_broker import take_native_organizer_rename


@pytest.fixture
def pilot_core(tmp_path, monkeypatch):
    # Match the already qualified single-owner #8507 fixture exactly.
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv("XDG_" + name + "_HOME", str(tmp_path / name.lower()))
    root = tmp_path / "library"
    root.mkdir()
    config_path = tmp_path / "config.json"
    config = Config(config_path)
    config.set("library.directory", str(root))
    config.set("providers.accounts", [])
    config.set("identities", [{"id": "A", "label": "A", "directory_name": "A"}])
    config.save()
    with CiferecaCore.open(
        config_path=config_path, database_path=tmp_path / "state.sqlite",
        builtin_ui=False, no_plugins=True, activate_plugins=False,
        diagnostics_enabled=False,
    ) as core:
        owner = core.library.current_identity
        source = root / owner.directory_name / "Acquisitions" / "opaque.epub"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(_book(TYPED).getvalue())
        assert core.library.catalog_index_path(
            source, title="Roman commun", item_id="isolated-local-occurrence",
            identity_id=owner.identity_id, provider_id="local")["status"] == "indexed"
        lock_path = acquisition_lock_file()
        with InterProcessLock(lock_path):
            pass
        yield core, root, source, lock_path


@pytest.mark.parametrize("case", [
    "exact", "wrong", "expired", "changed_bytes", "collision",
    "sqlite_changed", "unconfirmed", "symlink", "late_collision", "late_bytes",
])
def test_manifest_is_exact_and_never_opens_production_fence(pilot_core, monkeypatch, tmp_path, case):
    core, root, source, lock_path = pilot_core
    service = core.library
    placement = core.storage.placement_for_path(source)
    entry, = core.storage.catalog_entries(placement_id=placement["placement_id"])
    core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
    manager = PluginManager(
        package_store=PackageStore(tmp_path / "organizer-packages"),
        state_store=PluginStateStore(tmp_path / "organizer-state.json"),
        brokers={"library.organizer.read": core.brokers["library.organizer.read"]},
    )
    try:
        manager.install(archive(tmp_path, TOOLS[0]))
        resolved, = manager.services("maintenance.tool")
        broker = resolved.service.broker
        page = broker.preview(identity_id="A", confirmed=True)
        page = broker.prepare_dry_run(token=page.token, confirmed=True, rename_only=True)
        assert page is not None and page.dry_run_state == "prepared", (
            None if page is None else (page.dry_run_state, page.dry_run_entries))
        page = broker.confirm_dry_run(token=page.token, confirmed=True)
        pending = take_native_organizer_rename(
            manager, resolved, page, service=service, identity_id="A")
        assert pending is not None
        scope, report, confirmed, handoff = pending
        plan = replace(confirmed, confirmed=False)
        assert len(confirmed.entries) == 1
        before = _snapshot(core, root)
        with InterProcessLock(lock_path, existing_nofollow=True) as lease:
            assert manifest.prepare_pilot_manifest(scope, report, plan) is None
            if case == "unconfirmed":
                assert manifest.prepare_pilot_manifest(
                    scope, report, replace(confirmed, confirmed=False)) is None
                return
            prepared = manifest.prepare_pilot_manifest(scope, report, confirmed)
            assert prepared is not None
            observed, = prepared.entries
            assert observed.placement == placement["placement_id"]
            assert observed.artifact == placement["artifact_id"]
            assert observed.source == str(source.relative_to(root / scope.directory))
            destination = root / scope.directory / observed.destination
            assert destination != source and not destination.exists()
            assert _snapshot(core, root) == before
            if case == "expired":
                monkeypatch.setattr(manifest, "monotonic", lambda: prepared._expires)
            elif case == "changed_bytes":
                source.write_bytes(b"changed")
            elif case == "collision":
                destination.write_bytes(b"occupied")
            elif case == "symlink":
                destination.symlink_to(source)
            elif case == "sqlite_changed":
                core.storage.catalog_entry_put({**entry, "title": "Changed"})
            after = _snapshot(core, root)
            challenge = "0" * 64 if case == "wrong" else prepared.challenge
            assert not prepared.entry_current(scope, confirmed, confirmed.entries[0])
            positive = case in ("exact", "late_collision", "late_bytes")
            assert prepared.confirm(challenge) is positive
            assert prepared.entry_current(scope, confirmed, confirmed.entries[0]) is positive
            assert not prepared.confirm(prepared.challenge)
            assert _snapshot(core, root) == after
            if case == "exact":
                from cifereca.core.library_organizer_file_lease import _RelocationFileLease
                physical = _RelocationFileLease(tmp_path.resolve(), source, destination)
                try:
                    assert prepared.entry_current(
                        scope, confirmed, confirmed.entries[0], _leased_file=physical)
                    assert physical.current()
                finally:
                    physical.close()
            if case == "late_collision":
                destination.write_bytes(b"occupied after consent")
            elif case == "late_bytes":
                source.write_bytes(b"changed after consent")
            if case in ("late_collision", "late_bytes"):
                assert not prepared.entry_current(scope, confirmed, confirmed.entries[0])
            assert lease.strict_current()
            assert _execution_fence_current(scope, lease) is False

    finally:
        manager.close()
