"""#8507: bounded positive qualification, no product activation switch.

The real installed Organizer hands off one confirmed plan to the strict
native technical witness. A test-local authority permits the existing
writer ONLY in this disposable Core runtime; the normal native command
still reaches the actual production hold. This is component composition
evidence, not a proof of a positive production command or all consumers.
"""
from dataclasses import replace
from pathlib import Path
from threading import Event
import os

import pytest

from cifereca.artifact_runtime import LibraryMaintenanceBrokerImpl
from cifereca.config import Config
from cifereca.core import library_organizer_execution as execution
from cifereca.core.library_organizer_broker import take_native_organizer_rename
from cifereca.core.local_origin_epub_evidence import read_epub_description
from cifereca.core.library_organizer_plan import confirm_organizer_dry_run
from cifereca.core.library_sqlite_freshness import sqlite_source_stamp
from cifereca.core.runtime import CiferecaCore
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from cifereca.plugin_api import LibraryMutationRequest
from cifereca.plugins import PackageStore, PluginManager, PluginStateStore
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_7100_installed_maintenance_packages import archive, TOOLS


def _durable_authority(storage):
    with storage._lock, storage._connect() as db:
        return {name: tuple(db.execute("SELECT * FROM " + name + " ORDER BY 1"))
                for name in ("source_references", "origin_links", "entitlements",
                             "acquisition_ledger", "backup_items")}


class _DisposableWriterAuthority:
    """Test-only control: no policy override, no runtime grant or public API."""

    def __init__(self, core, sandbox, scope, plan, lease, handoff, view):
        assert scope.service is core.library and scope.storage is core.storage
        assert scope.root == sandbox / "library"
        assert scope.database == sandbox / "state.sqlite"
        assert Path(core.config.path) == sandbox / "config.json"
        assert scope.root.resolve() == scope.root
        assert scope.database.resolve() == scope.database
        assert lease.path.is_relative_to(sandbox / "state")
        assert lease.path.resolve() == lease.path
        # Core always exposes its own local account, even with no provider
        # plugins or configured credentials. Admit exactly that account,
        # not a supplier account, to this disposable runtime.
        account, = core.library.accounts
        assert (account.provider_id, account.credential_id, account.unique_id,
                account.identity_id, account.barcode) == (
                    "local", "local", "local", scope.identity, "")
        self._native = execution._NativeRelocationAdmission(
            scope, plan, lease, view_current=view, handoff_current=handoff)
        self._used = False
        self._scope, self._plan = scope, plan

    def begin(self, report):
        if self._used or not self._native.current():
            return False
        self._used = True
        return (confirm_organizer_dry_run(
            self._scope, report, replace(self._plan, confirmed=False),
            confirmed=True) == self._plan)

    def check_cancelled(self):
        if not self._used or not self._native.current():
            raise RuntimeError("isolated_admission_revoked")

    def accept_receipt(self, stamp):
        return self._used and self._native.accept_receipt(stamp)


@pytest.mark.parametrize("case", ["rename", "classify", "before_revoke", "after_revoke",
                                  "sql_revoke", "sql_reader_busy", "sql_wrong_target",
                                  "sql_success"])
def test_real_installed_handoff_and_disposable_writer_authority(tmp_path, monkeypatch, case):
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
        service = core.library
        owner = service.current_identity
        old = root / owner.directory_name / "Acquisitions" / "opaque.epub"
        old.parent.mkdir(parents=True, exist_ok=True)
        stream = _book(TYPED)
        assert read_epub_description(stream) == ("Roman commun", ("Autrice",))
        data = stream.getvalue()
        old.write_bytes(data)
        # A local occurrence needs an exact source-item binding. An indexed
        # path alone is intentionally insufficient for native admission.
        assert service.catalog_index_path(
            old, title="Roman commun", item_id="isolated-local-occurrence",
            identity_id=owner.identity_id, provider_id="local")["status"] == "indexed"
        baseline = core.storage.placement_for_path(old)
        pid = baseline["placement_id"]
        assert baseline["source_item_id"] == "isolated-local-occurrence"
        entry, = core.storage.catalog_entries(placement_id=pid)
        assert entry["item_id"] == baseline["source_item_id"]
        # Explicit fixture description, independently attested by its OPF.
        # This qualification is not a test of enrichment heuristics.
        core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
        before = _durable_authority(core.storage)
        lock_path = acquisition_lock_file()
        with InterProcessLock(lock_path):
            pass
        lock_bytes = lock_path.read_bytes()
        manager = PluginManager(
            package_store=PackageStore(tmp_path / "organizer-packages"),
            state_store=PluginStateStore(tmp_path / "organizer-state.json"),
            brokers={"library.organizer.read": core.brokers["library.organizer.read"]},
        )
        try:
            manager.install(archive(tmp_path, TOOLS[0]))
            resolved, = manager.services("maintenance.tool")
            assert resolved.plugin_id == "maintenance.library.organizer"
            broker = resolved.service.broker
            view = Event()
            view.set()

            def confirmed_page():
                page = broker.preview(identity_id=owner.identity_id, confirmed=True)
                assert page is not None
                page = broker.prepare_dry_run(
                    token=page.token, confirmed=True, rename_only=case == "rename")
                assert page is not None and page.dry_run_state == "prepared", (
                    None if page is None else (page.dry_run_state, page.dry_run_entries))
                page = broker.confirm_dry_run(token=page.token, confirmed=True)
                assert page is not None and not page.mutation_authorized
                entry, = page.dry_run_entries
                assert entry.operation == ("rename" if case == "rename" else "classify")
                return page

            # First traverse the ordinary actual installed native command.
            # No monkeypatch of the fence, writer, or broker.
            page = confirmed_page()
            command = execution.admit_native_reviewed_rename(
                manager, resolved, page, service=service, identity_id=owner.identity_id,
                confirmed=True, view_current=view.is_set)
            assert callable(command)
            assert command() == {"status": "blocked", "changed": 0,
                                 "reason": "production_fence_held"}
            assert command() == {"status": "blocked", "changed": 0}
            assert core.storage.placement_get(pid) == baseline and old.read_bytes() == data

            # A separate, fresh review is consumed exactly once. Only this
            # test-local, disposable authority exercises the common writer.
            page = confirmed_page()
            with InterProcessLock(lock_path, existing_nofollow=True) as lease:
                pending = take_native_organizer_rename(
                    manager, resolved, page, service=service, identity_id=owner.identity_id)
                assert pending is not None
                scope, report, plan, handoff = pending
                assert take_native_organizer_rename(
                    manager, resolved, page, service=service,
                    identity_id=owner.identity_id) is None
                assert execution._execution_fence_current(scope, lease) is False
                authority = _DisposableWriterAuthority(
                    core, tmp_path, scope, plan, lease, handoff, view.is_set)
                assert authority.begin(report) and not authority.begin(report)
                entry, = plan.entries
                new = root / owner.directory_name / entry.proposed
                assert entry.placement_id == pid and old == root / owner.directory_name / entry.current
                assert new.is_relative_to(root / owner.directory_name)
                if entry.operation == "classify":
                    assert new.relative_to(root / owner.directory_name).parts[0] == "Livres"
                else:
                    assert new.parent == old.parent
                assert not new.exists()
                writer = LibraryMaintenanceBrokerImpl(service)
                writer_plan = writer.plan(LibraryMutationRequest(
                    "normalize_filename", placement_id=pid))
                assert writer_plan.destructive is False
                assert new.name == writer_plan.facts["new_filename"]

                def run_writer():
                    if entry.operation == "classify":
                        return writer._run_filename_relocation(
                            writer_plan, authority, classified_target=new)
                    # This historical test-only authority exercises the common
                    # writer directly; it is not the native public admission.
                    return writer._run_filename_relocation(writer_plan, authority)

                if case in ("sql_revoke", "sql_reader_busy", "sql_wrong_target", "sql_success"):
                    # Separately qualify the actual transaction boundary.
                    # Both names are fixture-staged; never use the production
                    # command to authorize a relocation.
                    staged = (new.with_name("unreviewed.epub")
                              if case == "sql_wrong_target" else new)
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    os.link(old, staged)
                    sql = core.storage._connect()
                    seen = []
                    reader_lock = manager._records[resolved.plugin_id].activation_brokers._scoped[
                        "library.organizer.read"]._reader._lock
                    if case == "sql_reader_busy":
                        assert reader_lock.acquire(blocking=False)
                    elif case == "sql_revoke":
                        def revoke(statement):
                            if statement.lstrip().upper().startswith("UPDATE PLACEMENTS SET PATH="):
                                seen.append(True)
                                view.clear()
                        sql.set_trace_callback(revoke)
                    def transact():
                        core.storage.relocate_local_path(
                            old, staged, identity_id=owner.identity_id, provider_id="local",
                            classification_root=root, classification_filename=staged.name,
                            _reviewed_source_stamp=plan.anchor.stamp,
                            _reviewed_admission=authority._native)

                    try:
                        if case == "sql_success":
                            transact()
                        else:
                            with pytest.raises(ValueError, match="relocate_review_authority_revoked"):
                                transact()
                    finally:
                        sql.set_trace_callback(None)
                        if case == "sql_reader_busy":
                            reader_lock.release()
                    assert bool(seen) is (case == "sql_revoke")
                    assert old.samefile(staged) and old.read_bytes() == staged.read_bytes() == data
                    if case == "sql_success":
                        # Only the SQL boundary is being exercised here.
                        # Keep the fixture's old hardlink; the writer's
                        # normal cleanup has its separate positive recipe.
                        current = core.storage.placement_get(pid)
                        assert current["path"] == str(new)
                        for key in ("identity_id", "artifact_id", "provider_id",
                                    "source_item_id", "state"):
                            assert current[key] == baseline[key]
                        assert core.storage.placement_for_path(old) is None
                        entry, = core.storage.catalog_entries(placement_id=pid)
                        assert entry["metadata"]["path"] == str(new)
                        assert current["metadata"]["relative_path"] == str(new.relative_to(root))
                        stamp = sqlite_source_stamp(scope.database)
                        assert stamp is not None and authority.accept_receipt(stamp)
                    else:
                        assert core.storage.placement_get(pid) == baseline
                        assert core.storage.placement_for_path(new) is None
                        assert core.storage.placement_for_path(staged) is None
                        view.set()
                        assert not authority._native.current()
                elif case == "before_revoke":
                    manager.set_enabled(resolved.plugin_id, False)
                    with pytest.raises(RuntimeError, match="isolated_admission_revoked"):
                        run_writer()
                    assert not new.exists() and old.read_bytes() == data
                    assert core.storage.placement_get(pid) == baseline
                else:
                    result = run_writer()
                    assert result.ok is True and result.changed == 1 and not result.warnings
                    stamp = sqlite_source_stamp(scope.database)
                    assert stamp is not None
                    current = core.storage.placement_get(pid)
                    assert current["path"] == str(new)
                    for key in ("identity_id", "artifact_id", "provider_id", "source_item_id", "state"):
                        assert current[key] == baseline[key]
                    assert new.read_bytes() == data and not old.exists()
                    assert core.storage.placement_for_path(old) is None
                    if case == "after_revoke":
                        manager.set_enabled(resolved.plugin_id, False)
                    assert authority.accept_receipt(stamp) is (case != "after_revoke")
                    if case == "after_revoke":
                        assert not authority.accept_receipt(stamp)
                assert lease.strict_current()
                assert execution._execution_fence_current(scope, lease) is False
                assert _durable_authority(core.storage) == before
            assert lock_path.read_bytes() == lock_bytes
        finally:
            manager.close()
