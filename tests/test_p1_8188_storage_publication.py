"""Production Storage/LocalCatalog integration gate (no adapter for SQLite).

The reader/profile scope is still a fixture; actual broker/GTK admission is a
separate mandatory integration gate. No skip or fallback storage implementation.
"""
from dataclasses import replace
from pathlib import Path

from cifereca.catalog import LocalCatalog
from cifereca.core import device_usb_import_finalization as final
from cifereca.core import library_audit_roots
from cifereca.identities import Identity
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from cifereca.storage import Storage
from tests.test_p1_8188_reader_import_staging import context, plan, consent, receipt


def _write_valid_epub(source):
    from zipfile import ZipFile, ZIP_STORED
    with ZipFile(source, 'w') as archive:
        archive.writestr('mimetype', 'application/epub+zip', compress_type=ZIP_STORED)
        archive.writestr('META-INF/container.xml', '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        archive.writestr('book.opf', '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Test</dc:title><dc:identifier id="id">urn:test:8188</dc:identifier><dc:language>fr</dc:language><meta property="dcterms:modified">2026-01-01T00:00:00Z</meta></metadata><manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="text" href="text.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="text"/></spine></package>')
        archive.writestr('nav.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Test</title></head><body><nav epub:type="toc"><ol><li><a href="text.xhtml">Test</a></li></ol></nav></body></html>')
        archive.writestr('text.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Test</title></head><body><p>Test.</p></body></html>')

def test_real_storage_manual_commit_catalog_projection(context, tmp_path, monkeypatch):
    storage = Storage(tmp_path/'production.sqlite3')
    try:
        storage.identity_put(Identity('A', 'A'))
        storage.identity_put(Identity('B', 'B'))
        directories = {row['identity_id']: context.library/row['directory_name']
                       for row in storage.identities()}
        for directory in directories.values():
            directory.mkdir(exist_ok=True)
        context.storage = storage
        context.broker.service.storage = storage
        original_scope = context.broker._scope
        def scoped(identity_id, device_id):
            scope = original_scope(identity_id, device_id)
            return replace(scope, identity_root=directories[identity_id]) if scope is not None else None
        monkeypatch.setattr(context.broker, '_scope', scoped)
        monkeypatch.setattr(library_audit_roots, 'configured_identity_roots',
                            lambda config, owner: {owner: (directories[owner],)})
        source = context.root/'book.epub'
        _write_valid_epub(source)
        p = plan(context)
        result = consent(p)()
        assert result.status == 'staged'
        row, staged = receipt(context, result)
        root = Path(row['metadata']['stage_root'])
        content = source.read_bytes()
        target = directories['A']/'manual'/('reader-import-v1-'+p.operation_id.split(':')[1]+'.epub')
        with InterProcessLock(acquisition_lock_file(), reentrant=True, consumer=True) as lease:
            def invoke():
                return final.finalize_staged_reader_import(p, stage_root=root, content=content,
                    shared_lock=lease, context_current=lambda: True, transaction_guard=lambda db: True)
            first = invoke()
            assert first.changed and not invoke().changed
            catalog = LocalCatalog(storage, context.library)
            assert catalog._canonical_stage_visible(target)
            indexed = catalog.index_path(target, identity_id='A')
            assert indexed['status'] == 'indexed'
            with storage._lock, storage._connect() as db:
                assert db.execute('SELECT origin_kind,source_reference_id,evidence_ref FROM origin_links').fetchone() == ('manual', None, p.operation_id)
                assert db.execute('SELECT count(*) FROM source_references').fetchone()[0] == 0
                assert db.execute('SELECT count(*) FROM entitlements').fetchone()[0] == 0
                assert db.execute('SELECT status,entitlement_id FROM acquisition_ledger WHERE acquisition_id=?', (p.operation_id,)).fetchone() == ('reader_import_published', None)
            assert source.read_bytes() == target.read_bytes() == content
    finally:
        storage.close()


import pytest


@pytest.mark.parametrize('interrupted', [False, True])
def test_production_broker_storage_catalogue_admission(tmp_path, monkeypatch, interrupted):
    """Mandatory checkout gate: real broker, Storage, catalogue, kernel local binding.

    The service fixture carries only configuration/identity/registry state. The
    production LibraryService indexing facade, not an adapter, handles B projection.
    No GTK display or provider access is claimed by this test.
    """
    from types import SimpleNamespace
    from cifereca.core.device_usb_execution_broker import ReaderUsbExecutionBrokerImpl
    from cifereca.core.device_usb_managed_scan import _file_stamp
    from cifereca.services import LibraryService
    from cifereca.paths import data_dir
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path/'data'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path/'cache'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path/'state'))
    data_dir().chmod(0o700)
    storage = Storage(tmp_path/'production.sqlite3')
    try:
        owner = Identity('A', 'A')
        storage.identity_put(owner)
        storage.identity_put(Identity('B', 'B'))
        library = tmp_path/'library'
        profiles = [{'id': row['identity_id'], 'directory_name': row['directory_name']}
                    for row in storage.identities()]
        for row in profiles:
            (library/row['directory_name']).mkdir(parents=True)
        reader = tmp_path/'reader'; reader.mkdir()
        source = reader/'book.epub'; _write_valid_epub(source)
        before = _file_stamp(source.stat()); content = source.read_bytes()
        storage.device_local_reader_declare(identity_id='A', device_id='reader-A',
            label='Reader', root=reader, enabled=True)
        config = SimpleNamespace(data={}, identities=lambda: profiles,
            get=lambda key, default=None: str(library) if key=='library.directory' else default)
        service = SimpleNamespace(storage=storage, config=config, current_identity=owner,
            _account_context_epoch=7, _source_context_epoch=1,
            _plugin_manager=SimpleNamespace(registry_generation=1), library_dir=lambda: library)
        service.catalog_index_path=lambda path, **kw: LibraryService.catalog_index_path(service,path,**kw)
        broker = ReaderUsbExecutionBrokerImpl(service)
        kw = dict(identity_id='A', device_id='reader-A', mountpoint=reader, expected_profile_epoch=7)
        def preview():
            inventory = broker.inventory_existing(**kw)
            assert inventory is not None and len(inventory.entries)==1
            result = broker.prepare_existing_import(**kw, inventory=inventory, entry=inventory.entries[0])
            assert result is not None
            return result
        a = preview(); p = a.plan
        assert broker.admit_existing_import(a, confirmed=True, rights_confirmed=False) is None
        work = broker.admit_existing_import(a, confirmed=True, rights_confirmed=True)
        assert callable(work)
        target = p.scope.identity_root/'manual'/('reader-import-v1-'+p.operation_id.split(':')[1]+'.epub')
        if interrupted:
            with monkeypatch.context() as m:
                def fail(*args, **kwargs): raise OSError('injected before B commit')
                m.setattr(final, '_commit_reader_manual_placement', fail)
                assert work().status=='reconciliation_required'
            assert target.exists() and not LocalCatalog(storage,library)._canonical_stage_visible(target)
            assert LocalCatalog(storage,library).scan().cataloged == 0
            a = preview()
            work = broker.admit_existing_import(a, confirmed=True, rights_confirmed=True)
        assert work().status=='published'
        assert work().status=='consent_consumed'
        assert LocalCatalog(storage,library)._canonical_stage_visible(target)
        assert broker.admit_existing_import(preview(),confirmed=True,rights_confirmed=True) is None
        assert target.read_bytes()==source.read_bytes()==content and _file_stamp(source.stat())==before
        with storage._lock, storage._connect() as db:
            assert db.execute('SELECT origin_kind,source_reference_id,evidence_ref FROM origin_links').fetchone()==('manual',None,p.operation_id)
            for table in ('entitlements','source_references','device_placements'):
                assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM catalog_entries WHERE identity_id=? AND artifact_id=?',('A','sha256:'+p.entry.sha256)).fetchone()[0]==1
            assert db.execute('SELECT status,entitlement_id FROM acquisition_ledger WHERE acquisition_id=?',(p.operation_id,)).fetchone()==('reader_import_published',None)
    finally:
        storage.close()
