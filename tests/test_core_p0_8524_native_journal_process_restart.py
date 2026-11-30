"""Process-exit qualification of the native manifest + write-ahead journal.

The child creates its own fresh disposable Core. The parent reopens only that
fixture as an ordinary (held) Core and reads the journal classifier under a
fresh strict lease. Restart must never re-enroll the old writer authority.
"""
from contextlib import nullcontext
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


def crash_native(boundary, operation, *, allocated=None):
    with (disposable_organizer_runtime() if allocated is None
          else nullcontext(allocated)) as (base, open_core):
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


@pytest.mark.parametrize("operation", ["rename", "classify"])
@pytest.mark.parametrize("boundary,code,expected", [
    ("before_commit", 41, "staged_before_commit"),
    ("after_commit", 42, "committed_cleanup_pending"),
    ("after_cleanup", 43, "committed_clean"),
])
def test_native_manifest_journal_survives_process_exit(tmp_path, monkeypatch,
                                                       operation, boundary, code, expected):
    repo = Path(__file__).resolve().parents[1]
    environment = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "PYTHONPATH": os.pathsep.join((str(repo / "src"), *sys.path)),
    }
    child = subprocess.run(
        [sys.executable, "-c",
         "import sys; from tests.test_core_p0_8524_native_journal_process_restart "
         "import crash_native; crash_native(sys.argv[1], sys.argv[2])",
         boundary, operation],
        cwd=repo, env=environment, capture_output=True, text=True, timeout=40)
    assert child.returncode == code, (child.stdout, child.stderr)
    base, = tmp_path.glob("cifereca-organizer-*")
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
        with InterProcessLock(acquisition_lock_file(create=False), existing_nofollow=True) as lease:
            assert execution._execution_fence_current(scope, lease) is False
            # Reopened Core has NO disposable write authority.
            assert inspect_disposable_recovery(scope, lease) is None
            fd = _open_root(journal)
            try:
                intents, complete = _records(fd)
                assert not complete and set(intents) == {intent.stem}
                record = intents[intent.stem]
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



def supervise_crash_recovery(boundary, operation, fault):
    """Dedicated process owns allocation; only worker exits at real boundary."""
    from cifereca.core.library_organizer_disposable import (
        _disposable_authority, _disposable_cleanup_authority,
        supervised_disposable_recovery,
    )
    from cifereca.core.library_organizer_recovery_journal import resolve_disposable_recovery
    from tests.test_core_p0_8507_isolated_organizer_authority import _durable_authority

    with supervised_disposable_recovery() as (base, open_core, reopen):
        _isolate(base)
        pid = os.fork()
        if pid == 0:
            try:
                crash_native(boundary, operation, allocated=(base, open_core))
            except BaseException:
                import traceback
                traceback.print_exc()
            os._exit(90)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == (41 if boundary == "before_commit" else 42)
        journal = base / "organizer-recovery"
        intent, = journal.glob("*.intent")
        body = intent.read_bytes()
        with reopen() as core:
            scope = admit_organizer_review(core.library)
            expected = ("staged_before_commit" if boundary == "before_commit"
                        else "committed_cleanup_pending")
            with InterProcessLock(acquisition_lock_file(create=False), existing_nofollow=True) as lease:
                assert _disposable_authority(scope, lease) is None
                assert _disposable_cleanup_authority(scope, lease) is not None
                assert inspect_recovery_receipts(scope, lease) == ((intent.stem, expected),)
                fd = _open_root(journal)
                try:
                    records, done = _records(fd)
                    assert not done
                    record = records[intent.stem]
                finally:
                    os.close(fd)
                assert record["schema"] == 2
                owner = scope.root / scope.directory
                old, new = owner / record["source"], owner / record["destination"]
                keep, extra = (old, new) if boundary == "before_commit" else (new, old)
                assert old.samefile(new)
                if fault == "third_link":
                    os.link(keep, keep.with_name("unrelated.epub"))
                elif fault == "dependency":
                    core.storage.metadata_set("organizer-test-independent-reference", str(extra))
                elif fault == "replacement":
                    data = keep.read_bytes()
                    extra.unlink()
                    keep.unlink()
                    keep.write_bytes(data)
                    os.link(keep, extra)
                before = _snapshot(core, scope.root)
                rights = _durable_authority(core.storage)
                assert not resolve_disposable_recovery(
                    scope, lease, intent.stem, confirmed_token="0" * 64, confirmed_state=expected)
                assert not resolve_disposable_recovery(
                    scope, lease, intent.stem, confirmed_token=intent.stem,
                    confirmed_state="committed_clean")
                assert _snapshot(core, scope.root) == before
                result = resolve_disposable_recovery(
                    scope, lease, intent.stem, confirmed_token=intent.stem, confirmed_state=expected)
                assert result is (fault == "none")
                if fault == "none":
                    assert keep.is_file() and not extra.exists()
                    assert sha256(keep.read_bytes()).hexdigest() == record["artifact"][7:]
                    assert core.storage.placement_get(record["placement"])["path"] == str(keep)
                    suffix = "aborted" if boundary == "before_commit" else "complete"
                    assert (journal / (intent.stem + "." + suffix)).read_text() == intent.stem
                    assert inspect_recovery_receipts(scope, lease) == ()
                    assert not resolve_disposable_recovery(
                        scope, lease, intent.stem, confirmed_token=intent.stem, confirmed_state=expected)
                else:
                    assert _snapshot(core, scope.root) == before
                    assert not list(journal.glob("*.complete")) and not list(journal.glob("*.aborted"))
                assert _durable_authority(core.storage) == rights
                assert intent.read_bytes() == body
                assert _disposable_authority(scope, lease) is None
                assert execution._execution_fence_current(scope, lease) is False
                assert lease.strict_current()


@pytest.mark.parametrize("operation", ["rename", "classify"])
@pytest.mark.parametrize("boundary", ["before_commit", "after_commit"])
@pytest.mark.parametrize("fault", ["none", "third_link", "dependency", "replacement"])
def test_supervised_process_exit_recovery_never_reenrolls_writer(tmp_path, operation, boundary, fault):
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from tests.test_core_p0_8524_native_journal_process_restart "
         "import supervise_crash_recovery; supervise_crash_recovery(*sys.argv[1:])",
         boundary, operation, fault],
        cwd=repo, env={**os.environ, "TMPDIR": str(tmp_path),
                       "PYTHONPATH": os.pathsep.join((str(repo / "src"), *sys.path))},
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, (result.stdout, result.stderr)
