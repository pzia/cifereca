"""#8524: exact, expiring, one-shot pilot confirmation on disposable Core."""
from dataclasses import replace

import pytest

from cifereca.core import library_organizer_pilot_manifest as manifest
from cifereca.core.library_organizer_execution import _execution_fence_current
from cifereca.core.library_organizer_plan import (
    prepare_organizer_dry_run, confirm_organizer_dry_run,
)
from cifereca.core.library_organizer_review import (
    admit_organizer_review, run_organizer_review,
)
from cifereca.locking import InterProcessLock
from tests.test_core_p0_8524_pilot_consumer_contention import pilot_core, _snapshot
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from cifereca.core.library_organizer_broker import take_native_organizer_rename


@pytest.mark.parametrize("case", [
    "exact", "wrong", "expired", "changed_bytes", "collision",
    "sqlite_changed", "unconfirmed", "symlink",
])
def test_manifest_is_exact_and_never_opens_production_fence(pilot_core, monkeypatch, tmp_path, case):
    core, root, source, pending, lock_path = pilot_core
    # Remove the unrelated disposable file from the contention fixture.
    pending.unlink()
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
        assert page is not None and page.dry_run_state == "prepared"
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
            assert observed.source == str(source.relative_to(root / "A"))
            destination = root / "A" / observed.destination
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
            assert prepared.confirm(challenge) is (case == "exact")
            assert not prepared.confirm(prepared.challenge)
            assert _snapshot(core, root) == after
            assert lease.strict_current()
            assert _execution_fence_current(scope, lease) is False

    finally:
        manager.close()
