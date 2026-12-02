"""Isolated canonical B-commit tests on SQLite; not a full Storage migration."""
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import RLock

import pytest
from cifereca.core.canonical_publication import _commit_reader_manual_placement
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file


class Store:
    def __init__(self, path):
        self._lock = RLock()
        self.db = sqlite3.connect(path)
        self.db.executescript('''
          PRAGMA foreign_keys=ON;
          CREATE TABLE identities(identity_id TEXT PRIMARY KEY, directory_name TEXT);
          INSERT INTO identities VALUES('A','A'),('B','B');
          CREATE TABLE artifacts(artifact_id TEXT PRIMARY KEY,sha256 TEXT UNIQUE NOT NULL,
            size INTEGER NOT NULL,media_format TEXT NOT NULL,mime_type TEXT,metadata_json TEXT,
            created_at INTEGER,updated_at INTEGER);
          CREATE TABLE placements(placement_id TEXT PRIMARY KEY,artifact_id TEXT,path TEXT UNIQUE,
            identity_id TEXT,provider_id TEXT,source_item_id TEXT,state TEXT,last_seen_at INTEGER,
            metadata_json TEXT,created_at INTEGER,updated_at INTEGER);
          CREATE TABLE origin_links(origin_link_id TEXT PRIMARY KEY,origin_kind TEXT,
            identity_id TEXT,artifact_id TEXT REFERENCES artifacts(artifact_id),source_reference_id TEXT,
            evidence_ref TEXT,metadata_json TEXT,created_at INTEGER,updated_at INTEGER);
          CREATE TABLE acquisition_ledger(acquisition_id TEXT PRIMARY KEY,provider_id TEXT,
            credential_id TEXT,account_id TEXT,entitlement_id TEXT,identity_id TEXT,item_id TEXT,
            status TEXT,strategy TEXT,executor TEXT,artifact_id TEXT,metadata_json TEXT,updated_at INTEGER);
          CREATE TABLE source_references(id TEXT PRIMARY KEY);
          CREATE TABLE entitlements(id TEXT PRIMARY KEY);
        ''')
    def _connect(self): return self.db
    def identities(self):
        return [dict(identity_id=a,directory_name=b) for a,b in self.db.execute('SELECT * FROM identities')]
    def _available_placement_id_in_db(self, db, path, candidate):
        assert db.execute('SELECT 1 FROM placements WHERE placement_id=?',(candidate,)).fetchone() is None
        return candidate


@pytest.fixture
def ready(tmp_path, monkeypatch):
    from zipfile import ZipFile
    monkeypatch.setenv('XDG_STATE_HOME',str(tmp_path/'state'))
    root = tmp_path/'library'; path=root/'A'/'manual'/'book.epub'
    path.parent.mkdir(parents=True)
    with ZipFile(path,'w') as archive:
        archive.writestr('mimetype','application/epub+zip')
        archive.writestr('META-INF/container.xml','<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        archive.writestr('book.opf','<package><metadata><title>Test</title></metadata></package>')
    b=path.read_bytes(); digest=sha256(b).hexdigest(); st=path.stat()
    source=dict(identity_id='A',device_id='device',fingerprint='local-example',relative_path='book.epub',
                sha256=digest,size=len(b),format_hint='epub',observed_format='epub',protection='not_detected')
    coords=('A','device','local-example','book.epub',digest,len(b),'epub')
    op='manual-reader:'+sha256(json.dumps(coords,ensure_ascii=True,separators=(',',':')).encode()).hexdigest()
    pin=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]
    metadata=dict(schema='reader-import-ready.v1',source=source,pin=[pin[0],pin[1]+1,*pin[2:]],
                  final=dict(path=str(path),pin=pin))
    store=Store(tmp_path/'store.sqlite3')
    with store.db as db:
        db.execute('INSERT INTO acquisition_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (op,'manual','manual',None,None,'A',digest,'reader_import_ready','manual_reader_stage','core',None,json.dumps(metadata),1))
    def invoke(guard=lambda db:True, current=lambda:True):
        with InterProcessLock(acquisition_lock_file(),reentrant=True,consumer=True) as lease:
            return _commit_reader_manual_placement(store,library_root=root,path=path,operation_id=op,
                    shared_lock=lease,context_current=current,transaction_guard=guard)
    yield store,path,op,invoke
    store.db.close()


def count(store,table): return store.db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]


def test_manual_commit_and_read_only_replay(ready):
    store,path,op,invoke=ready
    original=path.read_bytes(); first=invoke(); second=invoke()
    assert first.changed is True and second.changed is False
    assert first.placement_id==second.placement_id and first.origin_link_id==second.origin_link_id
    assert store.db.execute('SELECT origin_kind,source_reference_id,evidence_ref FROM origin_links').fetchone()==('manual',None,op)
    assert store.db.execute('SELECT status,entitlement_id,artifact_id FROM acquisition_ledger').fetchone()==('reader_import_published',None,first.artifact_id)
    assert count(store,'artifacts')==count(store,'placements')==count(store,'origin_links')==1
    assert count(store,'source_references')==count(store,'entitlements')==0
    assert path.read_bytes()==original


def test_guard_revoked_rolls_back_every_row(ready):
    store,path,op,invoke=ready
    calls=[]
    def guard(db):
        calls.append(1)
        return len(calls)==1
    with pytest.raises(ValueError): invoke(guard)
    assert count(store,'artifacts')==count(store,'placements')==count(store,'origin_links')==0
    assert store.db.execute('SELECT status FROM acquisition_ledger').fetchone()==('reader_import_ready',)
    assert invoke().changed


@pytest.mark.parametrize('change',['changed_bytes','same_bytes_replaced','foreign_profile','foreign_placement','ready_status','shared_inode','journal_changed'])
def test_refuse_conflict(ready,change):
    store,path,op,invoke=ready
    with store.db as db:
        if change=='changed_bytes': path.write_bytes(b'changed')
        elif change=='same_bytes_replaced':
            b=path.read_bytes();path.rename(path.with_suffix('.old'));path.write_bytes(b)
        elif change=='foreign_profile': db.execute("UPDATE identities SET directory_name='A' WHERE identity_id='B'")
        elif change=='foreign_placement':
            db.execute('INSERT INTO placements(placement_id,path,identity_id,state) VALUES(?,?,?,?)',('foreign',str(path),'B','present'))
        elif change=='ready_status': db.execute("UPDATE acquisition_ledger SET status='reader_import_staged'")
        elif change=='shared_inode': path.with_suffix('.alias').hardlink_to(path)
        else:
            raw=db.execute('SELECT metadata_json FROM acquisition_ledger').fetchone()[0];data=json.loads(raw);data['source']['device_id']='different'
            db.execute('UPDATE acquisition_ledger SET metadata_json=?',(json.dumps(data),))
    with pytest.raises(ValueError): invoke()
    assert count(store,'origin_links')==count(store,'artifacts')==0
    assert count(store,'entitlements')==count(store,'source_references')==0


def test_replay_does_not_restore_missing_origin(ready):
    store,path,op,invoke=ready; invoke()
    with store.db as db: db.execute('DELETE FROM origin_links')
    with pytest.raises(ValueError): invoke()
    assert count(store,'origin_links')==0
