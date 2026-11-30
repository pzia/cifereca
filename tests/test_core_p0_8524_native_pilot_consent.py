"""#8524: native consent composition with the real installed Organizer.

A positive exact confirmation reaches the real policy hold. This is not
a positive writer recipe or an override of the independent consumer fence.
"""
from threading import Event

import pytest

from cifereca.core import library_organizer_execution as execution
from cifereca.core import library_organizer_pilot_manifest as manifest
from cifereca.core.library_organizer_broker import take_native_organizer_rename
from cifereca.locking import InterProcessLock
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot
from tests.test_core_p0_8524_pilot_manifest import pilot_core
from tests.test_core_p0_8507_isolated_organizer_authority import _durable_authority


@pytest.mark.parametrize("case", [
    "exact", "wrong", "expired", "changed_bytes", "collision",
    "view_revoked", "activation_revoked", "sqlite_changed", "strict_lease_busy",
])
def test_native_exact_consent_handoff(pilot_core, tmp_path, monkeypatch, case):
    core, root, source, lock_path = pilot_core
    service = core.library
    owner = service.current_identity
    row = core.storage.placement_for_path(source)
    entry, = core.storage.catalog_entries(placement_id=row["placement_id"])
    core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
    manager = PluginManager(
        package_store=PackageStore(tmp_path / "organizer-packages"),
        state_store=PluginStateStore(tmp_path / "organizer-state.json"),
        brokers={"library.organizer.read": core.brokers["library.organizer.read"]},
    )
    view = Event()
    view.set()
    blocked = {"status": "blocked", "changed": 0}
    try:
        manager.install(archive(tmp_path, TOOLS[0]))
        resolved, = manager.services("maintenance.tool")
        broker = resolved.service.broker
        page = broker.preview(identity_id=owner.identity_id, confirmed=True)
        page = broker.prepare_dry_run(token=page.token, confirmed=True, rename_only=True)
        assert page is not None and page.dry_run_state == "prepared"
        page = broker.confirm_dry_run(token=page.token, confirmed=True)
        assert page is not None and not page.mutation_authorized
        before = _snapshot(core, root)
        authority = _durable_authority(core.storage)
        lock_bytes = lock_path.read_bytes()
        session = execution._prepare_native_pilot_rename(
            manager, resolved, page, service=service, identity_id=owner.identity_id,
            view_current=view.is_set)
        assert session is not None
        observed, = session.entries
        assert observed.placement == row["placement_id"]
        assert observed.artifact == row["artifact_id"]
        destination = root / owner.directory_name / observed.destination
        assert source == root / owner.directory_name / observed.source
        assert not destination.exists()
        assert _snapshot(core, root) == before
        # The private native handoff was consumed; no lease survives the
        # confirmation dialog, and the same page cannot be reused.
        assert take_native_organizer_rename(
            manager, resolved, page, service=service,
            identity_id=owner.identity_id) is None
        with InterProcessLock(lock_path, existing_nofollow=True) as lease:
            assert lease.strict_current()
        if case == "expired":
            monkeypatch.setattr(manifest, "monotonic", lambda: session._manifest._expires)
        elif case == "changed_bytes":
            source.write_bytes(b"changed")
        elif case == "collision":
            destination.write_bytes(b"occupied")
        elif case == "view_revoked":
            view.clear()
        elif case == "activation_revoked":
            manager.set_enabled(resolved.plugin_id, False)
        elif case == "sqlite_changed":
            core.storage.catalog_entry_put({**entry, "title": "Changed"})
        after = _snapshot(core, root)
        if case == "strict_lease_busy":
            # A strict lease cannot be reacquired by the same thread.
            with InterProcessLock(lock_path, existing_nofollow=True) as lease:
                assert session.execute(session.challenge) == blocked
                assert lease.strict_current()
        else:
            challenge = "0" * 64 if case == "wrong" else session.challenge
            expected = ({**blocked, "reason": "production_fence_held"}
                        if case == "exact" else blocked)
            assert session.execute(challenge) == expected
        view.set()
        assert session.execute(session.challenge) == blocked
        assert _snapshot(core, root) == after
        assert _durable_authority(core.storage) == authority
        assert lock_path.read_bytes() == lock_bytes
    finally:
        manager.close()
