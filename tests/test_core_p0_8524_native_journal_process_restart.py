"""Process-exit qualification of the native manifest + write-ahead journal.

The child creates its own fresh disposable Core. The parent reopens only that
fixture as an ordinary (held) Core and reads the journal classifier under a
fresh strict lease. Restart must never re-enroll the old writer authority.
"""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

from cifereca.core import library_organizer_execution as execution
from cifereca.core.library_organizer_disposable import disposable_organizer_runtime
from cifereca.core.library_organizer_review import admit_organizer_review
from cifereca.core.library_organizer_recovery_journal import (
    _inspect, _records, acknowledge_clean_recovery, inspect_disposable_recovery,
    inspect_recovery_receipts,
)
from cifereca.core.library_inventory import _open_root
from cifereca.core.runtime import CiferecaCore
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot


def _isolate(base):
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        os.environ["XDG_" + name + "_HOME"] = str(base / name.lower())


def crash_native(boundary, operation):
    with disposable_organizer_runtime() as (base, open_core):
        _isolate(base)
        with open_core() as core:
            service = core.library
            owner = service.current_identity
            old = base / "library" / owner.directory_name / "Acquisitions" / "opaque.epub"
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_bytes(_book(TYPED).getvalue())
            assert service.catalog_index_path(
                old, title="Roman commun", item_id="isolated-local-occurrence",
                identity_id=owner.identity_id, provider_id="local")["status"] == "indexed"
            row = core.storage.placement_for_path(old)
            entry, = core.storage.catalog_entries(placement_id=row["placement_id"])
            core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
            with InterProcessLock(acquisition_lock_file()):
                pass
            manager = PluginManager(
                package_store=PackageStore(base / "organizer-packages"),
                state_store=PluginStateStore(base / "organizer-state.json"),
                brokers={"library.organizer.read": core.brokers["library.organizer.read"]},
            )
            manager.install(archive(base, TOOLS[0]))
            resolved, = manager.services("maintenance.tool")
            broker = resolved.service.broker
            page = broker.preview(identity_id=owner.identity_id, confirmed=True)
            page = broker.prepare_dry_run(token=page.token, confirmed=True,
                                          rename_only=operation == "rename")
            assert page.dry_run_state == "prepared"
            page = broker.confirm_dry_run(token=page.token, confirmed=True)
            view = Event()
            view.set()
            session = execution._prepare_native_pilot_rename(
                manager, resolved, page, service=service, identity_id=owner.identity_id,
                view_current=view.is_set)
            assert session is not None
            observed, = session.entries
            assert observed.operation == operation
            relocate = core.storage.relocate_local_path
            if boundary == "before_commit":
                def interrupt(*args, **kwargs):
                    def trace(statement):
                        if statement == "COMMIT":
                            os._exit(41)
                    core.storage._connect().set_trace_callback(trace)
                    relocate(*args, **kwargs)
                core.storage.relocate_local_path = interrupt
            elif boundary == "after_commit":
                def interrupt(*args, **kwargs):
                    relocate(*args, **kwargs)
                    os._exit(42)
                core.storage.relocate_local_path = interrupt
            else:
                unlink = Path.unlink
                def interrupt(path, *args, **kwargs):
                    unlink(path, *args, **kwargs)
                    if path == old:
                        os._exit(43)
                Path.unlink = interrupt
            result = session.execute(session.challenge)
            raise AssertionError(("native writer failed to reach interruption", result))


@pytest.fixture
def recovery_sandbox():
    from cifereca.core.library_organizer_disposable_recovery import disposable_recovery_sandbox
    with disposable_recovery_sandbox() as sandbox:
        yield sandbox


@pytest.mark.parametrize("operation", ["rename", "classify"])
@pytest.mark.parametrize("boundary,code,expected,external_hold", [
    ("before_commit", 41, "staged_before_commit", False),
    ("after_commit", 42, "committed_cleanup_pending", False),
    ("after_cleanup", 43, "committed_clean", False),
    ("before_commit", 41, "staged_before_commit", True),
    ("after_commit", 42, "committed_cleanup_pending", True),
])
def test_native_manifest_journal_survives_process_exit(tmp_path, monkeypatch,
                                                       operation, boundary, code, expected, external_hold, recovery_sandbox):
    scratch, resolve = recovery_sandbox
    repo = Path(__file__).resolve().parents[1]
    environment = {
        **os.environ,
        "TMPDIR": str(scratch),
        "PYTHONPATH": os.pathsep.join((str(repo / "src"), *sys.path)),
    }
    child = subprocess.run(
        [sys.executable, "-c",
         "import sys; from tests.test_core_p0_8524_native_journal_process_restart "
         "import crash_native; crash_native(sys.argv[1], sys.argv[2])",
         boundary, operation],
        cwd=repo, env=environment, capture_output=True, text=True, timeout=40)
    assert child.returncode == code, (child.stdout, child.stderr)
    base, = scratch.glob("cifereca-organizer-*")
    root = base / "library"
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
    journal = base / "organizer-recovery"
    intent, = journal.glob("*.intent")
    raw = intent.read_bytes()
    assert not list(journal.glob("*.complete"))
    assert sha256(raw).hexdigest() == intent.stem
    with CiferecaCore.open(
        config_path=base / "config.json", database_path=base / "state.sqlite",
        builtin_ui=False, no_plugins=True, activate_plugins=False,
        diagnostics_enabled=False,
    ) as core:
        scope = admit_organizer_review(core.library)
        assert scope is not None
        before = _snapshot(core, root)
        if external_hold:
            from cifereca.core.local_placement_open_guard import local_reader_lease
            from cifereca.core.library_external_reader_hold import record_external_reader_handoff
            with local_reader_lease() as reader:
                record_external_reader_handoff(reader)
        with InterProcessLock(acquisition_lock_file(create=False), existing_nofollow=True) as lease:
            assert execution._execution_fence_current(scope, lease) is False
            # Reopened Core has NO disposable write authority.
            assert inspect_disposable_recovery(scope, lease) is None
            fd = _open_root(journal)
            try:
                intents, complete = _records(fd)
                assert not complete and set(intents) == {intent.stem}
                record = intents[intent.stem]
                assert record["schema"] == 2
                assert len(record["attempt"]) == 32
                assert _inspect(scope, record) == expected
            finally:
                os.close(fd)
            owner = root / scope.directory
            old, new = owner / record["source"], owner / record["destination"]
            authoritative = old if boundary == "before_commit" else new
            placement = core.storage.placement_get(record["placement"])
            assert placement["path"] == str(authoritative)
            assert placement["artifact_id"] == record["artifact"]
            assert placement["source_item_id"] == "isolated-local-occurrence"
            assert placement["identity_id"] == scope.identity
            assert sha256(authoritative.read_bytes()).hexdigest() == record["artifact"][7:]
            entry, = core.storage.catalog_entries(placement_id=record["placement"])
            assert entry["metadata"]["path"] == str(authoritative)
            assert core.storage.placement_for_path(new if authoritative == old else old) is None
            if boundary == "after_cleanup":
                assert not old.exists()
            else:
                assert old.samefile(new)
            assert core.storage.entitlements() == [] and core.storage.acquisitions() == []
            assert _snapshot(core, root) == before
            assert intent.read_bytes() == raw and not list(journal.glob("*.complete"))
            assert lease.strict_current()
            # The reopened Core may seal a verified clean receipt, but
            # never gains the independent native writer grant.
            from cifereca.core.library_organizer_disposable import _disposable_authority
            assert _disposable_authority(scope, lease) is None
            assert inspect_recovery_receipts(scope, lease) == ((intent.stem, expected),)
            with monkeypatch.context() as environment:
                environment.setenv('XDG_CACHE_HOME', str(tmp_path / 'outside'))
                assert inspect_recovery_receipts(scope, lease) is None
                assert not acknowledge_clean_recovery(
                    scope, lease, intent.stem, confirmed_token=intent.stem)
            assert not acknowledge_clean_recovery(
                scope, lease, intent.stem, confirmed_token="0" * 64)
            resolved = acknowledge_clean_recovery(
                scope, lease, intent.stem, confirmed_token=intent.stem)
            assert resolved is (boundary == "after_cleanup")
            if resolved:
                receipt, = journal.glob("*.complete")
                assert receipt.stem == intent.stem and receipt.read_text() == intent.stem
                assert not acknowledge_clean_recovery(
                    scope, lease, intent.stem, confirmed_token=intent.stem)
            else:
                assert not list(journal.glob("*.complete"))
            assert inspect_recovery_receipts(scope, lease) == (
                () if resolved else ((intent.stem, expected),))
            assert _disposable_authority(scope, lease) is None
            assert execution._execution_fence_current(scope, lease) is False
            assert _snapshot(core, root) == before
            assert intent.read_bytes() == raw
            assert lease.strict_current()

            if boundary != "after_cleanup":
                from cifereca.core.library_organizer_disposable_recovery import disposable_recovery_sandbox
                redundant = new if authoritative == old else old
                keep_inode = authoritative.stat().st_ino
                keep_bytes = authoritative.read_bytes()
                if external_hold:
                    assert not resolve(scope, lease, intent.stem,
                        confirmed_token=intent.stem, confirmed_state=expected)
                    assert redundant.samefile(authoritative)
                    assert _snapshot(core, root) == before
                    assert not list(journal.glob("*.aborted"))
                    assert not list(journal.glob("*.complete"))
                    assert inspect_recovery_receipts(scope, lease) == ((intent.stem, expected),)
                    return
                with disposable_recovery_sandbox() as (_, foreign_resolve):
                    assert not foreign_resolve(scope, lease, intent.stem,
                        confirmed_token=intent.stem, confirmed_state=expected)
                assert not resolve(scope, lease, intent.stem,
                    confirmed_token="0" * 64, confirmed_state=expected)
                assert not resolve(scope, lease, intent.stem,
                    confirmed_token=intent.stem, confirmed_state="committed_clean")
                # A non-cooperating preexisting descriptor vetoes cleanup
                # even though the cooperative lock and journal are exact.
                with authoritative.open("rb") as reader:
                    assert not resolve(scope, lease, intent.stem,
                        confirmed_token=intent.stem, confirmed_state=expected)
                    assert reader.read() == keep_bytes
                    assert redundant.samefile(authoritative)
                    assert _snapshot(core, root) == before
                extra = authoritative.with_name("third.epub")
                os.link(authoritative, extra)
                assert not resolve(scope, lease, intent.stem,
                    confirmed_token=intent.stem, confirmed_state=expected)
                extra.unlink()
                assert _snapshot(core, root) == before
                assert not list(journal.glob("*.aborted"))
                assert not list(journal.glob("*.complete"))
                # A path independently retained in SQLite is a veto even
                # though the journal and the two physical names are exact.
                core.storage.metadata_set("synthetic-recovery-dependency", str(redundant))
                assert not resolve(scope, lease, intent.stem,
                    confirmed_token=intent.stem, confirmed_state=expected)
                assert redundant.samefile(authoritative)
                with core.storage._lock, core.storage._connect() as db:
                    db.execute("DELETE FROM metadata WHERE key=?",
                               ("synthetic-recovery-dependency",))
                if operation == "classify":
                    # Simulate the receipt write failing AFTER successful
                    # redundant-name cleanup. A fresh exact state can seal
                    # the original intent without a second unlink.
                    from cifereca.core import library_organizer_disposable_recovery as recovery
                    def fail_receipt(*args, **kwargs):
                        raise OSError("synthetic recovery receipt failure")
                    with monkeypatch.context() as fault:
                        fault.setattr(recovery, "_write", fail_receipt)
                        from cifereca.core import library_organizer_recovery_journal as journal_module
                        fault.setattr(journal_module, "_write", fail_receipt)
                        assert not resolve(scope, lease, intent.stem,
                            confirmed_token=intent.stem, confirmed_state=expected)
                    assert not redundant.exists()
                    clean = "unstarted" if boundary == "before_commit" else "committed_clean"
                    assert inspect_recovery_receipts(scope, lease) == ((intent.stem, clean),)
                    assert resolve(scope, lease, intent.stem,
                        confirmed_token=intent.stem, confirmed_state=clean)
                else:
                    assert resolve(scope, lease, intent.stem,
                        confirmed_token=intent.stem, confirmed_state=expected)
                assert authoritative.read_bytes() == keep_bytes
                assert authoritative.stat().st_ino == keep_inode
                assert not redundant.exists()
                after = _snapshot(core, root)
                assert after[1:] == before[1:]
                assert set(after[0]) == set(before[0]) - {redundant.relative_to(root)}
                suffix = "aborted" if boundary == "before_commit" else "complete"
                receipt, = journal.glob("*." + suffix)
                assert receipt.stem == intent.stem and receipt.read_text() == intent.stem
                assert inspect_recovery_receipts(scope, lease) == ()
                assert not resolve(scope, lease, intent.stem,
                    confirmed_token=intent.stem, confirmed_state=expected)
                assert _snapshot(core, root) == after
                assert _disposable_authority(scope, lease) is None
                assert execution._execution_fence_current(scope, lease) is False
                assert lease.strict_current()
