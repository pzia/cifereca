"""#8188 production service and native GTK on disposable local readers.

The window is a small test host, not MainWindow. The GUI action, Adw dialogs,
TaskRunner, plugin registry, broker, Storage, catalogue and Linux local mount
attestation are production code. No provider, physical device or right is mocked.
"""
from copy import deepcopy
import time
import os

import pytest

from cifereca.brokers import build_public_brokers
from cifereca.config import Config
from cifereca.diagnostics import Diagnostics
from cifereca.services import LibraryService
from cifereca.storage import Storage
from cifereca.plugins.manager import PluginManager
from cifereca.paths import data_dir, state_dir
from cifereca.catalog import LocalCatalog
from cifereca.core.device_usb_managed_scan import _file_stamp
from tests.test_p1_8188_storage_publication import _write_valid_epub


@pytest.fixture
def native_service(tmp_path, monkeypatch):
    # Only canonicalize the disposable test base, never a product root.
    tmp_path = tmp_path.resolve(strict=True)
    for key in ('DATA', 'CACHE', 'CONFIG', 'STATE'):
        monkeypatch.setenv('XDG_'+key+'_HOME', str(tmp_path/key.lower()))
    data_dir().chmod(0o700)
    state_dir().chmod(0o700)
    config = Config(tmp_path/'config.json')
    library = tmp_path/'library'
    config.set('library.directory', str(library))
    config.set('kobo_backup.directory', '')
    config.set('identities', [{'id':'alice','label':'Alice','directory_name':'alice'},
                              {'id':'bob','label':'Bob','directory_name':'bob'}])
    config.set('providers.accounts', [])
    storage = Storage(tmp_path/'db.sqlite3')
    service = LibraryService(config, storage, Diagnostics())
    service.select_identity('alice')
    for owner in service.identities:
        profile = library / owner.directory_name
        profile.mkdir(parents=True, exist_ok=True)
        profile.chmod(0o700)
    manager = PluginManager(brokers=build_public_brokers(service), disable_plugins=True)
    service.attach_plugin_manager(manager)
    reader = tmp_path/'reader'; reader.mkdir()
    source = reader/'book.epub'; _write_valid_epub(source)
    storage.device_local_reader_declare(identity_id='alice',device_id='reader-A',
        label='Local reader', root=reader, enabled=True)
    before = _file_stamp(source.stat())
    broker = manager.broker('reader.usb')
    try:
        yield service, manager, broker, reader, source, before
    finally:
        manager.close()
        service.close()


def _prepare(rig):
    service, manager, broker, reader, source, before = rig
    kw = dict(identity_id='alice',device_id='reader-A',mountpoint=reader,
              expected_profile_epoch=service._account_context_epoch)
    inv = broker.inventory_existing(**kw)
    assert len(inv.entries)==1
    a = broker.prepare_existing_import(**kw,inventory=inv,entry=inv.entries[0])
    assert a is not None
    return a


def _target(admission):
    return admission.plan.scope.identity_root/'manual'/('reader-import-v1-'+admission.plan.operation_id.split(':')[1]+'.epub')


def test_production_reader_migration_and_organizer(native_service):
    from cifereca.core.library_organizer_review import admit_organizer_review, run_organizer_review
    from cifereca.identities.directory_migration import DirectoryMigrationError
    from cifereca.core.canonical_dedup_exclusions import ordinary_dedup_path_excluded
    service, manager, broker, reader, source, before = native_service
    a = _prepare(native_service)
    work = broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)
    assert work().status=='published'
    target = _target(a)
    catalogue = LocalCatalog(service.storage,service.library_dir())
    assert catalogue._canonical_stage_visible(target)
    placement = service.storage.placement_for_path(target)
    assert placement['identity_id']=='alice'
    # Organizer may inspect but cannot propose retirement/rename of this
    # inode-bound journal until a typed relocation contract exists.
    scope = admit_organizer_review(service)
    assert scope is not None
    advice = run_organizer_review(service,scope)
    assert advice is not None and not advice['mutation_authorized']
    from cifereca.artifact_runtime import LibraryMaintenanceBrokerImpl
    from cifereca.plugin_api import LibraryMutationRequest, Conflict
    with pytest.raises(Conflict, match='renommage non qualifié'):
        LibraryMaintenanceBrokerImpl(service).plan(LibraryMutationRequest('normalize_filename', placement_id=placement['placement_id']))
    rows = deepcopy(service.config.identities())
    next(r for r in rows if r['id']=='alice')['directory_name']='alice-renamed'
    with pytest.raises(DirectoryMigrationError):
        service._identity_directory_engine().plan(rows)
    for group in advice['groups']:
        assert not group['relocation_proposed']
        assert all(not f['proposed_name'] for f in group['files'])
    assert target.read_bytes()==source.read_bytes() and _file_stamp(source.stat())==before
    assert catalogue._canonical_stage_visible(target)
    assert ordinary_dedup_path_excluded(target,library_root=service.library_dir(),
        identity_id='alice',owner_directory=target.parent.parent.name)


@pytest.mark.skipif(not os.environ.get('DISPLAY'), reason='native GTK/Xvfb gate required')
@pytest.mark.parametrize('decision',['cancel','import','revoked','changed'])
def test_native_gtk_inventory_confirmation(native_service,decision):
    import gi
    gi.require_version('Gtk','4.0'); gi.require_version('Adw','1')
    from gi.repository import Gtk, Adw, GLib
    from cifereca.gui.task_runner import TaskRunner
    from cifereca.gui.reader_usb_preview_actions import request_reader_usb_preview
    Gtk.init(); Adw.init()
    service, manager, broker, reader, source, before = native_service
    a = _prepare(native_service); target = _target(a)
    # Three books/documents preexist outside the managed directory. A fourth
    # candidate inside that directory is described by location, not ownership.
    other_kepub = reader / "second.kepub.epub"
    _write_valid_epub(other_kepub)
    other_pdf = reader / "third.pdf"
    other_pdf.write_bytes(b"%PDF-1.4 fixture")
    managed = reader / service.storage.device_binding_get("reader-A")["target_directory"]
    managed.mkdir(parents=True)
    managed_book = managed / "fourth.epub"
    _write_valid_epub(managed_book)
    untouched = {file: (file.read_bytes(), _file_stamp(file.stat()))
                 for file in (other_kepub, other_pdf, managed_book)}
    win = Gtk.Window(title='Synthetic reader',default_width=850,default_height=450)
    win.service=service; win.config=service.config; win.plugin_manager=manager
    win._reader_scope_identity='alice'; win._reader_selected_device_id='reader-A'
    win._reader_status_label=Gtk.Label(); win.set_child(win._reader_status_label)
    win._reader_selection_generation=1
    win._route_display_token=object()
    failures=[]; finished=[]
    win._task_started=lambda *_:False
    win._task_finished=lambda *args:finished.append(args)
    win.show_error=lambda *args,**kw:failures.append(args)
    win.show_attention=win.show_error
    win.runner=TaskRunner(win,max_workers=1)
    context=GLib.MainContext.default()
    def wait(predicate):
        limit=time.monotonic()+8
        while time.monotonic()<limit:
            while context.pending(): context.iteration(False)
            if failures: raise AssertionError(failures)
            if predicate(): return
            time.sleep(.01)
        raise AssertionError('GTK callback timeout: '+win._reader_status_label.get_label())
    def widgets(root):
        yield root
        child=root.get_first_child()
        while child is not None:
            yield from widgets(child)
            child=child.get_next_sibling()
    def question():
        return next((w for w in Gtk.Window.list_toplevels() if isinstance(w,Adw.MessageDialog)
            and w.get_visible() and w.get_heading()=='Confirmer l’import local'),None)
    try:
        win.present()
        button=Gtk.Button(label='Inventaire')
        request_reader_usb_preview(win,button,Gtk=Gtk,inventory=True)
        wait(lambda:getattr(win,'_reader_inventory_dialog',None) is not None)
        dialog=win._reader_inventory_dialog
        assert dialog.get_visible()
        extra=dialog.get_extra_child()
        selector = next(w for w in widgets(extra) if isinstance(w, Gtk.DropDown))
        model = selector.get_model()
        labels = [model.get_string(index) for index in range(model.get_n_items())]
        assert sum(label.endswith("· hors dossier géré") for label in labels) == 3
        assert sum(label.endswith("· dossier géré") for label in labels) == 1
        review=next(w for w in widgets(extra) if isinstance(w,Gtk.Button) and w.get_label()=='Examiner le fichier sélectionné')
        prepare=next(w for w in widgets(extra) if isinstance(w,Gtk.Button) and w.get_label()=='Préparer l’import du fichier sélectionné')
        selector.set_selected(next(i for i, label in enumerate(labels) if label.startswith("third.pdf")))
        prepare.emit("clicked")
        assert any(isinstance(w, Gtk.Label) and "Import indisponible pour ce format" in w.get_label()
                   for w in widgets(extra))
        assert not question()
        selector.set_selected(next(i for i, label in enumerate(labels) if label.startswith("book.epub")))
        review.emit('clicked')
        wait(lambda:any(isinstance(w,Gtk.Label) and 'Format observé' in w.get_label() for w in widgets(extra)))
        assert not service.storage.acquisitions() and not target.exists()
        prepare.emit('clicked'); wait(question)
        prompt=question(); assert prompt is not None
        assert a.plan.entry.sha256 in prompt.get_body() and str(target) in prompt.get_body()
        assert not prompt.get_response_enabled('import')
        attestation=prompt.get_extra_child(); assert isinstance(attestation,Gtk.CheckButton)
        if decision=='cancel':
            next(w for w in widgets(prompt) if isinstance(w,Gtk.Button) and w.get_label()=='Annuler').emit('clicked')
            wait(lambda:question() is None)
        else:
            attestation.set_active(True); assert prompt.get_response_enabled('import')
            if decision=='revoked': service.select_identity('bob')
            if decision=='changed':
                source.write_bytes(b'external modification')
                before = _file_stamp(source.stat())
            next(w for w in widgets(prompt) if isinstance(w,Gtk.Button) and w.get_label()=='Importer cette copie').emit('clicked')
            if decision=='import':
                wait(lambda:target.exists() and LocalCatalog(service.storage,service.library_dir())._canonical_stage_visible(target))
                wait(lambda:any(isinstance(w,Gtk.Label) and 'Import enregistré et indexé' in w.get_label() for w in widgets(extra)))
            elif decision=='changed':
                wait(lambda:any(isinstance(w,Gtk.Label) and 'Fichier modifié' in w.get_label() for w in widgets(extra)))
                receipt = [item for item in finished if item[2]=='Importer la copie sélectionnée…']
                assert len(receipt)==1 and receipt[0][3] is False
            else: wait(lambda:question() is None)
        assert _file_stamp(source.stat())==before
        assert all((file.read_bytes(), _file_stamp(file.stat())) == original
                   for file, original in untouched.items())
        if decision=='import':
            assert target.read_bytes()==source.read_bytes()
            assert len(service.storage.placements())==1
        else:
            assert not target.exists() and not service.storage.acquisitions()
    finally:
        win.runner.close()
        for item in Gtk.Window.list_toplevels():
            if isinstance(item,Adw.MessageDialog): item.destroy()
        win.destroy()
        while context.pending(): context.iteration(False)


def test_unregistered_reserved_name_refuses_inventory_without_adoption(native_service):
    service, manager, broker, reader, source, before = native_service
    a = _prepare(native_service); target = _target(a)
    target.parent.mkdir(); target.write_bytes(source.read_bytes())
    catalogue = LocalCatalog(service.storage,service.library_dir())
    assert catalogue.index_path(target,identity_id='alice')['status']=='invalid'
    with pytest.raises(OSError,match='catalog_scan_reserved_reader_import_conflict'):
        catalogue.scan()
    assert not service.storage.placements() and not service.storage.acquisitions()
    assert target.read_bytes()==source.read_bytes() and _file_stamp(source.stat())==before


@pytest.mark.parametrize('app_area',['data','state'])
def test_other_reader_root_refuses_app_writes(native_service, app_area):
    from cifereca.paths import state_dir
    service, manager, broker, reader, source, before = native_service
    other = data_dir() if app_area == 'data' else state_dir()
    service.storage.device_local_reader_declare(identity_id='bob',device_id='reader-B',
        label='Other local reader',root=other,enabled=True)
    a = _prepare(native_service)
    before_other = {p.relative_to(other): p.stat().st_mtime_ns for p in other.rglob('*')}
    work = broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)
    assert work().status == 'scope_changed'
    assert {p.relative_to(other): p.stat().st_mtime_ns for p in other.rglob('*')} == before_other
    assert not _target(a).exists() and not service.storage.acquisitions()
    assert _file_stamp(source.stat()) == before


def _pad_epub_to(path, expected_size):
    from zipfile import ZIP_STORED, ZipFile

    name = "fixture-padding.bin"
    overhead = 30 + 46 + 2 * len(name)
    remaining = expected_size - path.stat().st_size - overhead
    assert remaining > 0
    block = bytes(1024 * 1024)
    with ZipFile(path, "a", compression=ZIP_STORED) as archive, archive.open(name, "w") as padding:
        while remaining:
            piece = block[:remaining]
            padding.write(piece)
            remaining -= len(piece)
    assert path.stat().st_size == expected_size


@pytest.mark.parametrize(("mib", "suffix", "interrupt"), [
    (32, ".epub", True),
    (64, ".kepub.epub", False),
])
def test_large_reader_import_uses_one_canonical_commit(native_service, monkeypatch, mib, suffix, interrupt):
    from hashlib import file_digest
    from cifereca.core import device_usb_import_finalization as finalization
    from cifereca.core import device_usb_import_stream as stream
    from cifereca.core.library_audit_roots import configured_identity_roots
    from cifereca.locking import InterProcessLock
    from cifereca.paths import acquisition_lock_file

    service, _, broker, reader, source, _ = native_service
    large_source = reader / ("large" + suffix)
    source.rename(large_source)
    _pad_epub_to(large_source, mib * 1024 * 1024)
    stamp = _file_stamp(large_source.stat())
    binding = dict(identity_id="alice", device_id="reader-A", mountpoint=reader,
                   expected_profile_epoch=service._account_context_epoch)
    inventory = broker.inventory_existing(**binding)
    entry, = inventory.entries
    request = dict(binding, inventory=inventory, entry=entry)

    # Real SQLite, filesystem, O_TMPFILE and acquisition lease. Inject only
    # positive block lineage because CI/Cloud commonly run on overlayfs.
    def fixture_disk(fd):
        return os.fstat(fd).st_dev, stream._fd_mount_id(fd), reader

    monkeypatch.setattr(stream, "_direct_disk", fixture_disk)
    lock = acquisition_lock_file(create=False)
    assert not lock.exists()
    assert broker.prepare_existing_import(**request) is None
    assert not lock.exists()
    with InterProcessLock(acquisition_lock_file(), consumer=True):
        assert broker.prepare_existing_import(**request) is None
    # Separate the exact root guard predicates, without printing paths.
    # No scope or root authority is replaced; inspect the real broker result.
    scope = broker._scope("alice", "reader-A")
    assert scope is not None
    roots = tuple(dict.fromkeys(
        path for owner in service.config.identities()
        for path in configured_identity_roots(
            service.config, owner["id"])[owner["id"]]
    ))
    canonical = {
        "scope_in_roots": scope.identity_root in roots,
        "profile_roots": all(path.resolve() == path for path in roots),
        "data": data_dir(create=False).resolve() == data_dir(create=False),
        "state": state_dir(create=False).resolve() == state_dir(create=False),
    }
    assert all(canonical.values()), canonical

    # A symlinked state root must still fail before opening a stream.
    alias = reader.parent / "state-alias"
    alias.symlink_to(state_dir().parent, target_is_directory=True)
    with monkeypatch.context() as linked:
        linked.setenv("XDG_STATE_HOME", str(alias))
        with pytest.raises(ValueError, match="^reader_stream_roots_unverified$"):
            with stream._open_reader_stream(broker, scope, reader, inventory, entry):
                pytest.fail("symlinked state root admitted")
        assert broker.review_existing(**request).status == "stream_unavailable"
        assert broker.prepare_existing_import(**request) is None
        assert not service.storage.acquisitions()

    # These are disposable fixture roots, not product permission changes.
    # Prove the specific permission refusal, not an earlier unrelated refusal.
    for root in (scope.identity_root, state_dir()):
        root.chmod(0o775)
        try:
            with pytest.raises(ValueError, match="^reader_stage_directory_unverified$"):
                with stream._open_reader_stream(broker, scope, reader, inventory, entry):
                    pytest.fail("group-writable root admitted")
            assert broker.review_existing(**request).status == "stream_unavailable"
            assert broker.prepare_existing_import(**request) is None
            assert not service.storage.acquisitions()
        finally:
            root.chmod(0o700)

    # Preserve the broker verdict, but report a bounded reason if review fails.
    # The broker imports the function from the stream module inside its method.
    from contextlib import contextmanager
    import re
    import stat

    reasons = []
    original_open = stream._open_reader_stream

    @contextmanager
    def observed_open(*args, **kwargs):
        try:
            with original_open(*args, **kwargs) as content:
                yield content
        except (OSError, ValueError, RuntimeError) as exc:
            reason = exc.args[0] if exc.args else None
            safe_reason = (reason if isinstance(reason, str)
                           and re.fullmatch(r"reader_[a-z0-9_]{1,80}", reason)
                           else None)
            reasons.append((type(exc).__name__, getattr(exc, "errno", None), safe_reason))
            raise

    modes = {name: oct(stat.S_IMODE(path.stat().st_mode)) for name, path in (
        ("data", data_dir(create=False)), ("state", state_dir(create=False)),
        ("profile", service.library_dir() / "alice"),
    )}
    with monkeypatch.context() as observation:
        observation.setattr(stream, "_open_reader_stream", observed_open)
        result = broker.review_existing(**request)
    assert result is not None and result.status == "review", (modes, reasons, result and result.status)
    admission = broker.prepare_existing_import(**request)
    assert admission is not None
    assert not service.storage.acquisitions()
    assert not (data_dir() / "acquisition-work").exists()
    work = broker.admit_existing_import(admission, confirmed=True, rights_confirmed=True)
    with InterProcessLock(lock, existing_nofollow=True):
        assert broker.prepare_existing_import(**request) is None
    operation = admission.plan.operation_id
    target = admission.plan.scope.identity_root / "manual" / (
        "reader-import-v1-" + operation.split(":", 1)[1] + suffix
    )
    if interrupt:
        def before_commit(*_args, **_kwargs):
            raise OSError("fixture: stop before canonical commit")

        with monkeypatch.context() as pending:
            pending.setattr(finalization, "_commit_reader_manual_placement", before_commit)
            assert work().status == "reconciliation_required"
        assert work().status == "consent_consumed"
        assert not service.storage.placements()
        assert service.storage.acquisition_get(operation)["status"] == "reader_import_ready"
        assert not finalization.reader_import_visible(service.storage, target, operation)
        with InterProcessLock(lock, consumer=True) as lease:
            with pytest.raises(ValueError, match="reader_publication_source_unverified"):
                finalization._commit_reader_manual_placement(
                    service.storage, library_root=target.parents[2], path=target,
                    operation_id=operation, shared_lock=lease, context_current=lambda: True,
                    transaction_guard=lambda db: True)
        inode = target.stat().st_ino
        fresh = broker.prepare_existing_import(**request)
        work = broker.admit_existing_import(fresh, confirmed=True, rights_confirmed=True)
    result = work()
    assert result.status == "published"
    assert work().status == "consent_consumed"
    if interrupt:
        assert target.stat().st_ino == inode
    receipt = service.storage.acquisition_get(result.operation_id)["metadata"]
    from pathlib import Path
    staged = Path(receipt["stage_root"]) / receipt["stage_directory"] / receipt["stage_name"]
    assert len({file.stat().st_ino for file in (large_source, staged, target)}) == 3
    assert _file_stamp(large_source.stat()) == stamp
    assert target.stat().st_size == entry.size
    with target.open("rb") as file:
        assert file_digest(file, "sha256").hexdigest() == entry.sha256
    assert finalization.reader_import_visible(service.storage, target, result.operation_id)
    assert len(service.storage.placements()) == 1
    assert broker.admit_existing_import(admission, confirmed=True, rights_confirmed=True) is None


def test_large_reader_import_rejects_missing_disk_proof_and_over_limit(native_service, monkeypatch):
    from cifereca.core import device_usb_import_stream as stream

    service, _, broker, reader, source, _ = native_service
    _pad_epub_to(source, stream._MAX_STREAM + 1)
    binding = dict(identity_id="alice", device_id="reader-A", mountpoint=reader,
                   expected_profile_epoch=service._account_context_epoch)

    def rejected_disk(_fd):
        raise ValueError("unverified local disk")

    monkeypatch.setattr(stream, "_direct_disk", rejected_disk)
    inventory = broker.inventory_existing(**binding)
    assert broker.prepare_existing_import(**binding, inventory=inventory, entry=inventory.entries[0]) is None
    assert not service.storage.acquisitions()
    _write_valid_epub(source)
    _pad_epub_to(source, stream.MAX_SELECTED_BYTES + 1)
    inventory = broker.inventory_existing(**binding)
    request = dict(binding, inventory=inventory, entry=inventory.entries[0])
    assert broker.review_existing(**request).status == "stream_unavailable"
    assert broker.prepare_existing_import(**request) is None
    assert not (data_dir() / "acquisition-work").exists()


@pytest.mark.parametrize(("bytes_free", "inodes_free", "accepted"), [
    (224 * 1024 * 1024, 16, True),
    (224 * 1024 * 1024 - 4096, 16, False),
    (224 * 1024 * 1024, 15, False),
])
def test_stream_checks_aggregate_space_for_shared_disk(tmp_path, monkeypatch, bytes_free,
                                                       inodes_free, accepted):
    from types import SimpleNamespace
    from cifereca.core import device_usb_import_stream as stream

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(stream.os, "fstatvfs", lambda _fd: SimpleNamespace(
            f_frsize=4096, f_bavail=bytes_free // 4096, f_favail=inodes_free))
        if accepted:
            stream._check_space(fd, fd, 64 * 1024 * 1024, 2, 1)
        else:
            with pytest.raises(OSError, match="reader_stream_space_unavailable"):
                stream._check_space(fd, fd, 64 * 1024 * 1024, 2, 1)
    finally:
        os.close(fd)


@pytest.mark.parametrize("extra_byte", [0, 1])
def test_large_reader_stream_zip_inflation_boundary(tmp_path, extra_byte):
    from zipfile import ZIP_DEFLATED, ZipFile
    from cifereca.core.device_usb_inventory_review import _review_epub_stream

    source = tmp_path / "padding.epub"
    _write_valid_epub(source)
    with ZipFile(source, "a", compression=ZIP_DEFLATED) as archive:
        remaining = 128 * 1024 * 1024 + extra_byte - sum(item.file_size for item in archive.infolist())
        block = bytes(1024 * 1024)
        with archive.open("payload", "w") as member:
            while remaining:
                piece = block[:remaining]
                member.write(piece)
                remaining -= len(piece)
    with source.open("rb") as file:
        result = _review_epub_stream(file, "epub")
    assert result.status == ("archive_unverified" if extra_byte else "review")


def test_reader_stream_uses_restored_root_authority(native_service, monkeypatch):
    """An import during a fixture patch must not retain its root authority."""
    from importlib.util import module_from_spec, spec_from_file_location
    from cifereca.core import device_usb_import_stream as stream, library_audit_roots

    service, _, broker, reader, source, _ = native_service
    _pad_epub_to(source, 32 * 1024 * 1024)
    binding = dict(identity_id="alice", device_id="reader-A", mountpoint=reader,
                   expected_profile_epoch=service._account_context_epoch)
    inventory = broker.inventory_existing(**binding)
    entry, = inventory.entries
    scope = broker._scope("alice", "reader-A")
    assert scope is not None
    spec = spec_from_file_location("cifereca.core._reader_stream_import_order_test", stream.__file__)
    isolated = module_from_spec(spec)
    with monkeypatch.context() as patched:
        patched.setattr(library_audit_roots, "configured_identity_roots",
                        lambda config, owner: {owner: (reader.parent / "stale" / owner,)})
        spec.loader.exec_module(isolated)
    # The real root guard must pass; stop at the next guard without disk I/O.
    def stop_at_disk(fd):
        raise ValueError("reader_test_disk_boundary")
    monkeypatch.setattr(isolated, "_direct_disk", stop_at_disk)
    with pytest.raises(ValueError, match="^reader_test_disk_boundary$"):
        with isolated._open_reader_stream(broker, scope, reader, inventory, entry):
            pytest.fail("disk boundary bypassed")
    assert not service.storage.acquisitions()
