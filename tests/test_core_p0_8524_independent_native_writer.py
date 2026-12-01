"""Actual native writer under a separately constituted synthetic Core and UID."""
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
from threading import Event

import pytest

from cifereca.config import Config
from cifereca.core import library_organizer_execution as execution
from cifereca.core.library_organizer_disposable import (
    _disposable_authority, _independent_organizer_runtime,
)
from cifereca.core.library_organizer_review import admit_organizer_review
from cifereca.core.library_organizer_session_witness import _IndependentSessionWitness
from cifereca.core.runtime import CiferecaCore
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS
from tests.test_core_p0_8507_isolated_organizer_authority import _durable_authority
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot

CASES = ("rename", "classify", "wrong", "revoked", "contention",
         "lock_replaced", "replay")
ROOT = Path(__file__).resolve().parents[1]


def _seed(base):
    root = base / "library"
    root.mkdir(mode=0o700)
    config_path = base / "config.json"
    config = Config(config_path)
    config.set("library.directory", str(root))
    config.set("providers.accounts", [])
    config.set("identities", [{"id": "A", "label": "A", "directory_name": "A"}])
    config.save()
    with CiferecaCore.open(
        config_path=config_path, database_path=base / "state.sqlite",
        builtin_ui=False, no_plugins=True, activate_plugins=False,
        diagnostics_enabled=False,
    ) as core:
        service = core.library
        owner = service.current_identity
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
        with InterProcessLock(lock_path):
            pass
        with InterProcessLock(lock_path, existing_nofollow=True) as lock:
            scope = admit_organizer_review(service)
            assert scope is not None
            assert execution._execution_fence_current(scope, lock) is False
            assert _disposable_authority(scope, lock) is None


def _worker(base, fd, case):
    witness = _IndependentSessionWitness(base, socket.socket(fileno=fd))
    with _independent_organizer_runtime(witness) as core:
        service = core.library
        owner = service.current_identity
        root = base / "library"
        old = root / owner.directory_name / "Acquisitions" / "opaque.epub"
        # The independently seeded EPUB may embed ZIP timestamps. Preserve
        # its actual bytes and validate the indexed content identity.
        body = old.read_bytes()
        row = core.storage.placement_for_path(old)
        assert row is not None
        assert row["artifact_id"] == "sha256:" + sha256(body).hexdigest()
        lock_path = acquisition_lock_file(create=False)
        manager = PluginManager(
            package_store=PackageStore(base / "organizer-packages"),
            state_store=PluginStateStore(base / "organizer-state.json"),
            brokers={"library.organizer.read": core.brokers["library.organizer.read"]},
        )
        view = Event()
        view.set()
        try:
            manager.install(archive(base, TOOLS[0]))
            resolved, = manager.services("maintenance.tool")
            broker = resolved.service.broker

            def page():
                reviewed = broker.preview(identity_id=owner.identity_id, confirmed=True)
                prepared = broker.prepare_dry_run(
                    token=reviewed.token, confirmed=True, rename_only=case != "classify")
                assert prepared is not None and prepared.dry_run_state == "prepared"
                return broker.confirm_dry_run(token=prepared.token, confirmed=True)

            ordinary = execution.admit_native_reviewed_rename(
                manager, resolved, page(), service=service,
                identity_id=owner.identity_id, confirmed=True, view_current=view.is_set)
            assert ordinary() == {"status": "blocked", "changed": 0,
                                  "reason": "production_fence_held"}

            def prepare():
                result = execution._prepare_native_pilot_rename(
                    manager, resolved, page(), service=service,
                    identity_id=owner.identity_id, view_current=view.is_set)
                assert result is not None
                return result

            session = prepare()
            observed, = session.entries
            new = root / owner.directory_name / observed.destination
            assert old == root / owner.directory_name / observed.source
            assert not new.exists()
            before = _snapshot(core, root)
            durable = _durable_authority(core.storage)
            print("INDEPENDENT_READY", flush=True)
            assert sys.stdin.readline().strip() == "execute"
            result = session.execute("0" * 64 if case == "wrong" else session.challenge)
            if case in ("rename", "classify", "replay"):
                assert result == {"status": "classified" if case == "classify"
                                  else "renamed", "changed": 1}
                assert not old.exists() and new.read_bytes() == body
                current = core.storage.placement_get(row["placement_id"])
                assert current["path"] == str(new)
                for field in ("artifact_id", "identity_id", "provider_id",
                              "source_item_id", "state"):
                    assert current[field] == row[field]
                assert core.storage.placement_for_path(old) is None
                updated, = core.storage.catalog_entries(placement_id=row["placement_id"])
                assert updated["metadata"]["path"] == str(new)
                receipts = base / "organizer-recovery"
                intent, = receipts.glob("*.intent")
                complete, = receipts.glob("*.complete")
                assert complete.stem == intent.stem
                assert complete.read_text() == intent.stem
            else:
                assert result["status"] == "blocked" and result["changed"] == 0
                assert _snapshot(core, root) == before
                assert not list((base / "organizer-recovery").glob("*.intent"))
            after = _snapshot(core, root)
            assert session.execute(session.challenge) == {"status": "blocked", "changed": 0}
            assert _snapshot(core, root) == after
            assert _durable_authority(core.storage) == durable
            if case == "replay":
                assert not witness.claim(lock_path)
                assert not witness.current()
        finally:
            manager.close()
    assert not witness.current()


def _child():
    mode, case, base, *rest = sys.argv[1:]
    if mode == "seed":
        _seed(Path(base))
    else:
        _worker(Path(base), int(rest[0]), case)


def _argv(mode, case):
    # The source snapshot is outside the worker-owned allocation.
    code = ("import sys; sys.path[:0] = [" + repr(str(ROOT)) + ", "
            + repr(str(ROOT / "src")) + "]; "
            "from tests.test_core_p0_8524_independent_native_writer import _child; _child()")
    return [sys.executable, "-I", "-B", "-c", code, mode, case]


@contextmanager
def _hold_contending_lock(path):
    # The privileged test supervisor holds the same kernel lock without
    # rewriting the persistent lock's bytes, mode or ownership.
    import fcntl
    with path.open("rb") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@pytest.mark.parametrize("case", CASES)
def test_independent_native_writer(case):
    if sys.platform != "linux" or os.geteuid() != 0:
        pytest.skip("requires dedicated privileged synthetic test runner")
    from tests.organizer_independent_supervisor import _supervised_synthetic_worker, _uid_processes

    # Resolve canonical relative lock using the exact same paths helper,
    # not a duplicated application-directory spelling.
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("XDG_STATE_HOME", "/state")
        lock_relative = acquisition_lock_file(create=False).relative_to("/")
    with _supervised_synthetic_worker(
        _argv("seed", case), _argv("worker", case), lock_relative=lock_relative,
    ) as (worker, supervisor, base, uid):
        assert select.select([worker.stdout], [], [], 60)[0], "worker readiness timeout"
        ready = worker.stdout.readline()
        if not ready:
            _, err = worker.communicate(timeout=10)
            pytest.fail(f"worker exited before admission: {err}")
        assert ready == "INDEPENDENT_READY\n", ready
        assert _uid_processes(uid) == {worker.pid}
        lock_path = base / lock_relative
        if case == "revoked":
            supervisor.close()
        if case == "lock_replaced":
            replacement = lock_path.with_name("replacement.lock")
            replacement.write_bytes(lock_path.read_bytes())
            replacement.chmod(lock_path.stat().st_mode & 0o777)
            os.chown(replacement, uid, uid)
            lock_path.rename(lock_path.with_name("original.lock"))
            replacement.rename(lock_path)
        # A distinct unprivileged UID cannot traverse the allocation; the
        # trusted root supervisor can deliberately hold the canonical lock.
        lock = _hold_contending_lock(lock_path) if case == "contention" else nullcontext()
        with lock:
            stdout, stderr = worker.communicate(input="execute\n", timeout=60)
        assert worker.returncode == 0, (stdout, stderr)
