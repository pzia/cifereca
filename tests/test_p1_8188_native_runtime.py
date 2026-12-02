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
from cifereca.paths import data_dir
from cifereca.catalog import LocalCatalog
from cifereca.core.device_usb_managed_scan import _file_stamp
from tests.test_p1_8188_storage_publication import _write_valid_epub


@pytest.fixture
def native_service(tmp_path, monkeypatch):
    for key in ('DATA', 'CACHE', 'CONFIG', 'STATE'):
        monkeypatch.setenv('XDG_'+key+'_HOME', str(tmp_path/key.lower()))
    data_dir().chmod(0o700)
    config = Config(tmp_path/'config.json')
    library = tmp_path/'library'
    config.set('library.directory', str(library))
    config.set('identities', [{'id':'alice','label':'Alice','directory_name':'alice'},
                              {'id':'bob','label':'Bob','directory_name':'bob'}])
    config.set('providers.accounts', [])
    storage = Storage(tmp_path/'db.sqlite3')
    service = LibraryService(config, storage, Diagnostics())
    service.select_identity('alice')
    for owner in service.identities:
        (library/owner.directory_name).mkdir(parents=True, exist_ok=True)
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
        review=next(w for w in widgets(extra) if isinstance(w,Gtk.Button) and w.get_label()=='Examiner le fichier sélectionné')
        prepare=next(w for w in widgets(extra) if isinstance(w,Gtk.Button) and w.get_label()=='Préparer l’import du fichier sélectionné')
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
