"""#8524: explicit reader handoff competes with the native strict lease.

No real OS reader is launched. The actual GUI callback and Core witness
are exercised with genuine file locks; the launcher endpoint is a test
double, not evidence about an external application's lifetime.
"""
from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.core.local_placement_open_guard import local_reader_lease
from cifereca.core.library_external_reader_hold import (
    external_reader_handoff_clear, record_external_reader_handoff,
)
from cifereca.core.notice_epub_witness import (
    EpubWitnessProposal, PARSER, local_epub_witness,
)
from cifereca.core.notice_parse_witness_store import read_approved_parse_witness
from cifereca.core.search_orchestration import capture_search_read_scope
from cifereca.gui.local_book_action_controller import add_local_book_actions
from cifereca.locking import InterProcessLock, LockBusyError
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot
from tests.test_core_p0_8524_pilot_manifest import pilot_core
from tests.test_core_ui_1129_local_book_actions import _environment


@pytest.mark.parametrize("other_thread", [False, True])
def test_explicit_launch_refuses_native_lease_and_holds_ordinary_lease(
        pilot_core, other_thread):
    core, root, source, lock_path = pilot_core
    service = core.library
    owner = service.current_identity.identity_id
    placement = core.storage.placement_for_path(source)
    item = {"placement_id": placement["placement_id"], "identity_id": owner,
            "provider_id": "local", "item_id": "isolated-local-occurrence",
            "local": True}
    window, _, detail, actions, events, _, launched, deps = _environment(
        item=item, identities=(owner,))
    window.service = service

    def launch(uri, _context):
        assert uri == source.as_uri()
        marker = lock_path.parent / "organizer-external-reader-held"
        assert marker.read_bytes() == b"external-reader-lifetime-unverified-v1\n"
        with pytest.raises(LockBusyError):
            with InterProcessLock(lock_path, existing_nofollow=True):
                pytest.fail("strict writer admitted during OS handoff")
        launched.append(uri)

    deps["Gio"].AppInfo.launch_default_for_uri = launch
    add_local_book_actions(window, detail, item, **deps)
    opening = next(button for button in actions
                   if button._cifereca_action_id == "open-local")
    before = _snapshot(core, root)
    lock_bytes = lock_path.read_bytes()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with InterProcessLock(lock_path, existing_nofollow=True) as strict:
            if other_thread:
                pool.submit(opening.click).result(timeout=10)
            else:
                opening.click()
            assert not launched
            assert events[-1] == ("error", "Ouverture du livre impossible")
            assert strict.strict_current()
            assert lock_path.read_bytes() == lock_bytes
        opening.click()
    assert launched == [source.as_uri()]
    assert _snapshot(core, root) == before
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        assert strict.strict_current()
        assert not external_reader_handoff_clear(strict)


@pytest.mark.parametrize("other_thread", [False, True])
def test_epub_witness_refuses_native_lease_and_resumes_after_release(
        pilot_core, other_thread):
    core, root, source, lock_path = pilot_core
    service = core.library
    owner = service.current_identity.identity_id
    placement = core.storage.placement_for_path(source)["placement_id"]
    scope = capture_search_read_scope(service, owner)
    proposal = local_epub_witness(service, placement_id=placement, scope=scope)
    assert type(proposal) is EpubWitnessProposal
    before = _snapshot(core, root)
    lock_bytes = lock_path.read_bytes()

    def approve():
        return local_epub_witness(service, placement_id=placement, scope=scope,
                                  approved=proposal)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with InterProcessLock(lock_path, existing_nofollow=True) as strict:
            result = pool.submit(approve).result(timeout=10) if other_thread else approve()
            assert result is None
            assert read_approved_parse_witness(core.storage, key=proposal.key,
                                               parser_id=PARSER) is None
            assert strict.strict_current()
            assert lock_path.read_bytes() == lock_bytes
            assert _snapshot(core, root) == before
        pin = approve()
    assert pin is not None and pin.generation == 1
    assert _snapshot(core, root) == before


def test_reader_lineage_is_not_borrowable_by_native_writer(pilot_core):
    _, _, _, lock_path = pilot_core
    with local_reader_lease() as reader:
        assert reader.consumer_current()
        with local_reader_lease() as nested:
            assert nested.consumer_current()
            assert not nested.strict_current()
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(reader.consumer_current).result(timeout=10) is False
        with pytest.raises(LockBusyError):
            with InterProcessLock(lock_path, existing_nofollow=True):
                pytest.fail("native writer admitted while consumer is current")
    assert not reader.consumer_current()
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        with pytest.raises(LockBusyError):
            with local_reader_lease():
                pytest.fail("consumer borrowed native strict lease")
        assert strict.strict_current()


def test_external_hold_survives_process_boundary_and_refuses_unknown_marker(pilot_core):
    import os
    from pathlib import Path
    import subprocess
    import sys

    _, _, _, lock_path = pilot_core
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        assert external_reader_handoff_clear(strict)
    with local_reader_lease() as reader:
        record_external_reader_handoff(reader)
        record_external_reader_handoff(reader)
    # A new process with a new genuine flock must still see the hold.
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c",
         "from pathlib import Path; import sys; "
         "from cifereca.locking import InterProcessLock; "
         "from cifereca.core.library_external_reader_hold import external_reader_handoff_clear; "
         "lock=InterProcessLock(Path(sys.argv[1]),existing_nofollow=True); "
         "lock.acquire(); assert not external_reader_handoff_clear(lock); lock.release()",
         str(lock_path)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(repo / "src"), *sys.path))},
        cwd=repo, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, (result.stdout, result.stderr)
    marker = lock_path.parent / "organizer-external-reader-held"
    marker.write_bytes(b"corrupt")
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        assert not external_reader_handoff_clear(strict)
    with local_reader_lease() as reader:
        with pytest.raises(ValueError, match="external_reader_hold_invalid"):
            record_external_reader_handoff(reader)
    assert marker.read_bytes() == b"corrupt"


def test_native_manifest_cannot_override_durable_external_handoff(monkeypatch):
    from threading import Event
    from cifereca.core import library_organizer_execution as execution
    from cifereca.core.library_organizer_disposable import disposable_organizer_runtime
    from cifereca.paths import acquisition_lock_file
    from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
    from tests.test_core_p0_2835_epub_layout import _book
    from tests.test_core_p0_3176_classified_path import TYPED
    from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS

    with disposable_organizer_runtime() as (base, open_core):
        with monkeypatch.context() as environment:
            for name in ("CONFIG", "DATA", "CACHE", "STATE"):
                environment.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
            with open_core() as core:
                service = core.library
                owner = service.current_identity
                root = base / "library"
                old = root / owner.directory_name / "Acquisitions" / "opaque.epub"
                old.parent.mkdir(parents=True, exist_ok=True)
                old.write_bytes(_book(TYPED).getvalue())
                assert service.catalog_index_path(
                    old, title="Roman commun", item_id="isolated-local-occurrence",
                    identity_id=owner.identity_id, provider_id="local")["status"] == "indexed"
                row = core.storage.placement_for_path(old)
                entry, = core.storage.catalog_entries(placement_id=row["placement_id"])
                core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
                lock_path = acquisition_lock_file()
                with local_reader_lease() as reader:
                    record_external_reader_handoff(reader)
                manager = PluginManager(
                    package_store=PackageStore(base / "organizer-packages"),
                    state_store=PluginStateStore(base / "organizer-state.json"),
                    brokers={"library.organizer.read": core.brokers["library.organizer.read"]},
                )
                try:
                    manager.install(archive(base, TOOLS[0]))
                    resolved, = manager.services("maintenance.tool")
                    broker = resolved.service.broker
                    page = broker.preview(identity_id=owner.identity_id, confirmed=True)
                    page = broker.prepare_dry_run(token=page.token, confirmed=True, rename_only=True)
                    page = broker.confirm_dry_run(token=page.token, confirmed=True)
                    live = Event()
                    live.set()
                    session = execution._prepare_native_pilot_rename(
                        manager, resolved, page, service=service,
                        identity_id=owner.identity_id, view_current=live.is_set)
                    assert session is not None
                    before = _snapshot(core, root)
                    assert session.execute(session.challenge) == {
                        "status": "blocked", "changed": 0, "reason": "production_fence_held"}
                    assert _snapshot(core, root) == before
                    assert not (base / "organizer-recovery").exists()
                    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
                        assert not external_reader_handoff_clear(strict)
                finally:
                    manager.close()


def test_external_hold_refuses_foreign_strict_lock_and_symlink(pilot_core):
    _, _, _, lock_path = pilot_core
    other = lock_path.with_name("unrelated.lock")
    with InterProcessLock(other):
        pass
    with InterProcessLock(other, existing_nofollow=True) as strict:
        assert strict.strict_current()
        assert not external_reader_handoff_clear(strict)
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        assert external_reader_handoff_clear(strict)
    marker = lock_path.parent / "organizer-external-reader-held"
    marker.symlink_to(lock_path.parent / "absent-target")
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        assert not external_reader_handoff_clear(strict)
    assert marker.is_symlink()
