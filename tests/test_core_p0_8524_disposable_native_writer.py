"""Native end-to-end isolated qualification, no mocked fence or writer."""
from threading import Event

import pytest

from cifereca.core import library_organizer_execution as execution
from cifereca.core.library_organizer_disposable import disposable_organizer_runtime
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS
from tests.test_core_p0_8507_isolated_organizer_authority import _durable_authority
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot


@pytest.mark.parametrize("case", ["rename", "classify", "wrong", "revoked", "changed", "config_replaced", "account_changed"])
def test_real_manifest_worker_on_disposable_core(monkeypatch, case):
    _exercise_manifest_worker(monkeypatch, case, existing=False)


@pytest.mark.parametrize("case", ["rename", "classify", "wrong", "revoked"])
def test_real_manifest_worker_on_preexisting_synthetic_core(monkeypatch, case):
    _exercise_manifest_worker(monkeypatch, case, existing=True)


def _exercise_manifest_worker(monkeypatch, case, *, existing):
    seeded = []

    def seed(core):
        service = core.library
        owner = service.current_identity
        root = base / "library"
        old = root / owner.directory_name / "Acquisitions" / "opaque.epub"
        old.parent.mkdir(parents=True, exist_ok=True)
        body = _book(TYPED).getvalue()
        old.write_bytes(body)
        assert service.catalog_index_path(
            old, title="Roman commun", item_id="isolated-local-occurrence",
            identity_id=owner.identity_id, provider_id="local")["status"] == "indexed"
        row = core.storage.placement_for_path(old)
        entry, = core.storage.catalog_entries(placement_id=row["placement_id"])
        core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
        lock_path = acquisition_lock_file()
        with InterProcessLock(lock_path):
            pass
        if existing:
            from cifereca.core.library_organizer_disposable import _disposable_authority
            from cifereca.core.library_organizer_review import admit_organizer_review
            with InterProcessLock(lock_path, existing_nofollow=True) as lock:
                scope = admit_organizer_review(service)
                assert scope is not None
                assert execution._execution_fence_current(scope, lock) is False
                assert _disposable_authority(scope, lock) is None
        seeded.append((old, body, row))

    with disposable_organizer_runtime(_seed_existing=seed if existing else None) as (base, open_core):
        with monkeypatch.context() as environment:
            for name in ("CONFIG", "DATA", "CACHE", "STATE"):
                environment.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
            with open_core() as core:
                service = core.library
                owner = service.current_identity
                root = base / "library"
                if not existing:
                    seed(core)
                (old, body, row), = seeded
                assert old.read_bytes() == body
                assert core.storage.placement_for_path(old) == row
                lock_path = acquisition_lock_file()
                lock_bytes = lock_path.read_bytes()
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

                    # The ordinary command remains held, even in this runtime.
                    ordinary = execution.admit_native_reviewed_rename(
                        manager, resolved, page(), service=service,
                        identity_id=owner.identity_id, confirmed=True, view_current=view.is_set)
                    assert ordinary() == {"status": "blocked", "changed": 0,
                                         "reason": "production_fence_held"}
                    before = _snapshot(core, root)
                    durable = _durable_authority(core.storage)
                    session = execution._prepare_native_pilot_rename(
                        manager, resolved, page(), service=service,
                        identity_id=owner.identity_id, view_current=view.is_set)
                    assert session is not None
                    observed, = session.entries
                    new = root / owner.directory_name / observed.destination
                    assert old == root / owner.directory_name / observed.source
                    assert not new.exists()
                    assert observed.operation == ("classify" if case == "classify" else "rename")
                    if case == "revoked":
                        view.clear()
                    if case == "changed":
                        old.write_bytes(b"changed")
                    if case == "config_replaced":
                        config_path = base / "config.json"
                        replacement = base / "replacement.json"
                        replacement.write_bytes(config_path.read_bytes())
                        replacement.replace(config_path)
                    if case == "account_changed":
                        core.config.set("providers.accounts", [{"provider_id": "foreign"}])
                    before = _snapshot(core, root)
                    result = session.execute("0" * 64 if case == "wrong" else session.challenge)
                    if case in ("rename", "classify"):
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
                        from cifereca.core.library_organizer_review import admit_organizer_review
                        from cifereca.core.library_organizer_recovery_journal import inspect_disposable_recovery
                        with InterProcessLock(lock_path, existing_nofollow=True) as lease:
                            assert inspect_disposable_recovery(admit_organizer_review(service), lease) == ()
                    else:
                        expected = {"status": "blocked", "changed": 0}
                        if case in ("config_replaced", "account_changed"):
                            expected["reason"] = "production_fence_held"
                        assert result == expected
                        assert _snapshot(core, root) == before
                    view.set()
                    after = _snapshot(core, root)
                    assert session.execute(session.challenge) == {"status": "blocked", "changed": 0}
                    assert _snapshot(core, root) == after
                    assert _durable_authority(core.storage) == durable
                    assert lock_path.read_bytes() == lock_bytes
                finally:
                    manager.close()


def test_disposable_runtime_refuses_unisolated_environment_and_replay(monkeypatch, tmp_path):
    with disposable_organizer_runtime() as (base, open_core):
        for name in ("CONFIG", "DATA", "CACHE", "STATE"):
            monkeypatch.setenv("XDG_" + name + "_HOME", str(tmp_path / name.lower()))
        with pytest.raises(ValueError, match="disposable_environment_not_isolated"):
            with open_core():
                pytest.fail("unisolated runtime opened")
        assert not list(base.iterdir())
        with pytest.raises(ValueError, match="disposable_runtime_consumed"):
            with open_core():
                pytest.fail("consumed opener replayed")


def test_disposable_opener_expires_with_parent_allocation(monkeypatch):
    with disposable_organizer_runtime() as (base, open_core):
        for name in ("CONFIG", "DATA", "CACHE", "STATE"):
            monkeypatch.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
    # Even recreation of the path cannot resurrect the factory capability.
    base.mkdir()
    try:
        with pytest.raises(ValueError, match="disposable_runtime_consumed"):
            with open_core():
                pytest.fail("expired authority reopened")
        assert not list(base.iterdir())
    finally:
        base.rmdir()


def test_disposable_registration_cannot_outlive_parent(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from cifereca.core import library_organizer_disposable as authority_module

    # Keep a genuinely fresh isolated directory until Core has closed.
    # This isolates the lifetime check from incidental filesystem removal;
    # neither the authority nor the fence is replaced.
    base = tmp_path.resolve() / "allocation"
    base.mkdir(mode=0o700)

    @contextmanager
    def retained_directory():
        yield base

    monkeypatch.setattr(authority_module, "_disposable_directory", retained_directory)
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
    supervisor = disposable_organizer_runtime()
    _, open_core = supervisor.__enter__()
    original = authority_module._DisposableAuthority.__init__
    expired = []

    def expire_during_construction(self, *args):
        original(self, *args)
        supervisor.__exit__(None, None, None)
        expired.append(self)

    monkeypatch.setattr(authority_module._DisposableAuthority, "__init__",
                        expire_during_construction)
    try:
        with pytest.raises(ValueError, match="disposable_runtime_consumed"):
            with open_core():
                pytest.fail("authority registered after supervisor exit")
        assert len(expired) == 1
        with authority_module._guard:
            assert id(expired[0].core.library) not in authority_module._active
    finally:
        if not expired:
            supervisor.__exit__(None, None, None)


@pytest.mark.parametrize("coordinate", ["root", "config"])
def test_existing_synthetic_seed_cannot_replace_coordinates(monkeypatch, coordinate):
    def replace_coordinate(core):
        if coordinate == "root":
            root = base / "library"
            root.rename(base / "old-library")
            root.mkdir(mode=0o700)
        else:
            config = base / "config.json"
            replacement = base / "replacement.json"
            replacement.write_bytes(config.read_bytes())
            replacement.replace(config)

    with disposable_organizer_runtime(_seed_existing=replace_coordinate) as (base, open_core):
        for name in ("CONFIG", "DATA", "CACHE", "STATE"):
            monkeypatch.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
        with pytest.raises(ValueError, match="disposable_seed_coordinates_changed"):
            with open_core():
                pytest.fail("substituted coordinates enrolled")
        with pytest.raises(ValueError, match="disposable_runtime_consumed"):
            with open_core():
                pytest.fail("consumed seed replayed")
