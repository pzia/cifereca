"""Final handoff fault injection on real FS and SQLite subset, not full Storage."""
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock

import pytest
from cifereca.core import device_usb_import_finalization as final
from cifereca.core import device_usb_import_staging as stage
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from tests.test_p1_8188_reader_import_staging import context, plan, consent, receipt


@pytest.fixture
def prepared(context):
    p = plan(context)
    result = consent(p)()
    assert result.status == 'staged'
    row, staged = receipt(context, result)
    storage = context.storage
    # Upgrade only the harness tables to the columns the real writer reads.
    storage.db.executescript('''
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE identities(identity_id TEXT PRIMARY KEY,directory_name TEXT);
        INSERT INTO identities VALUES('A','A'),('B','B');
        ALTER TABLE artifacts ADD COLUMN mime_type TEXT;
        ALTER TABLE artifacts ADD COLUMN metadata_json TEXT;
        ALTER TABLE artifacts ADD COLUMN created_at INTEGER;
        ALTER TABLE artifacts ADD COLUMN updated_at INTEGER;
        ALTER TABLE placements ADD COLUMN path TEXT;
        ALTER TABLE placements ADD COLUMN provider_id TEXT;
        ALTER TABLE placements ADD COLUMN source_item_id TEXT;
        ALTER TABLE placements ADD COLUMN last_seen_at INTEGER;
        ALTER TABLE placements ADD COLUMN metadata_json TEXT;
        ALTER TABLE placements ADD COLUMN created_at INTEGER;
        ALTER TABLE placements ADD COLUMN updated_at INTEGER;
        CREATE UNIQUE INDEX unique_path ON placements(path);
        ALTER TABLE acquisition_ledger ADD COLUMN updated_at INTEGER;
        CREATE TABLE origin_links(origin_link_id TEXT PRIMARY KEY,origin_kind TEXT,
            identity_id TEXT,artifact_id TEXT,source_reference_id TEXT,evidence_ref TEXT,
            metadata_json TEXT,created_at INTEGER,updated_at INTEGER);
        CREATE TABLE entitlements(id TEXT PRIMARY KEY);
        CREATE TABLE source_references(id TEXT PRIMARY KEY);
    ''')
    storage._lock = Lock()  # Production Storage is non-recursive.
    storage.identities = lambda: [dict(identity_id=a, directory_name=b) for a,b in storage.db.execute('SELECT * FROM identities')]
    storage._available_placement_id_in_db = lambda db,path,candidate: candidate
    target = context.library/'A'/'manual'/('reader-import-v1-'+p.operation_id.split(':')[1]+'.epub')
    temporary = target.parent/('.'+target.name+'.part')
    root = Path(row['metadata']['stage_root'])
    content = (context.root/'book.epub').read_bytes()
    def invoke(guard=lambda db:True,current=lambda:True):
        with InterProcessLock(acquisition_lock_file(),reentrant=True,consumer=True) as lease:
            return final.finalize_staged_reader_import(p,stage_root=root,content=content,
                shared_lock=lease,context_current=current,transaction_guard=guard)
    return context,p,target,temporary,invoke,content


def state(p):
    c,plan,*_=p
    return c.storage.acquisition_get(plan.operation_id)['status']


def visible(p):
    c,plan,target,*_=p
    return final.reader_import_visible(c.storage,target,plan.operation_id)


def test_final_commit_replay_and_visibility(prepared):
    c,p,target,temp,invoke,content=prepared
    assert not visible(prepared)
    first=invoke(); second=invoke()
    assert first.changed and not second.changed and state(prepared)=='reader_import_published'
    assert visible(prepared) and target.read_bytes()==content and not temp.exists()
    assert (c.root/'book.epub').read_bytes()==content
    assert c.storage.count('artifacts')==c.storage.count('placements')==c.storage.count('origin_links')==1
    assert c.storage.count('source_references')==c.storage.count('entitlements')==0
    assert final.reader_import_operation_for_path(target.relative_to(c.library))==p.operation_id


@pytest.mark.parametrize('boundary',['prepared_before_link','linked_before_unlink','unlinked_before_ready','ready_before_commit','commit_reply_lost'])
def test_fault_boundary_replays_exact_inode(prepared,monkeypatch,boundary):
    c,p,target,temp,invoke,content=prepared
    with monkeypatch.context() as m:
        if boundary in ('prepared_before_link','unlinked_before_ready'):
            original=final._transition
            def fail(storage,op,witness,status,data,**kw):
                if status=='reader_import_ready' and boundary=='unlinked_before_ready': raise OSError('injected')
                answer=original(storage,op,witness,status,data,**kw)
                if status=='reader_import_prepared' and boundary=='prepared_before_link': raise OSError('injected')
                return answer
            m.setattr(final,'_transition',fail)
        elif boundary=='linked_before_unlink':
            original=final.publish_artifact_file
            def fail(*a,**kw):
                original(*a,**kw); raise OSError('injected')
            m.setattr(final,'publish_artifact_file',fail)
        else:
            original=final._commit_reader_manual_placement
            def fail(*a,**kw):
                if boundary=='commit_reply_lost': original(*a,**kw)
                raise OSError('injected')
            m.setattr(final,'_commit_reader_manual_placement',fail)
        with pytest.raises(OSError): invoke()
    assert visible(prepared)==(boundary=='commit_reply_lost')
    result=invoke()
    assert result.changed==(boundary!='commit_reply_lost')
    assert visible(prepared) and target.read_bytes()==content and not temp.exists()
    assert c.storage.count('origin_links')==1


def test_unjournaled_identical_file_refused(prepared):
    c,p,target,temp,invoke,content=prepared
    target.parent.mkdir(); target.write_bytes(content)
    with pytest.raises(ValueError): invoke()
    assert not visible(prepared) and target.read_bytes()==content
    assert state(prepared)=='reader_import_staged'


def test_unjournaled_temp_refused(prepared,monkeypatch):
    c,p,target,temp,invoke,content=prepared
    with monkeypatch.context() as m:
        def fail(*a,**kw): raise OSError('before journal')
        m.setattr(final,'_transition',fail)
        with pytest.raises(OSError): invoke()
    assert temp.read_bytes()==content and not target.exists()
    with pytest.raises(ValueError): invoke()
    assert not visible(prepared)


def test_same_bytes_replacement_after_prepare_refused(prepared,monkeypatch):
    c,p,target,temp,invoke,content=prepared
    with monkeypatch.context() as m:
        original=final._transition
        def fail(*a,**kw):
            answer=original(*a,**kw); raise OSError('after journal')
        m.setattr(final,'_transition',fail)
        with pytest.raises(OSError): invoke()
    temp.rename(temp.with_suffix('.old')); temp.write_bytes(content); temp.chmod(0o600)
    with pytest.raises(ValueError): invoke()
    assert not target.exists() and not visible(prepared)


def test_unknown_hardlink_refused(prepared,monkeypatch):
    c,p,target,temp,invoke,content=prepared
    with monkeypatch.context() as m:
        original=final._transition
        def fail(*a,**kw): original(*a,**kw); raise OSError('after journal')
        m.setattr(final,'_transition',fail)
        with pytest.raises(OSError): invoke()
    temp.with_suffix('.alias').hardlink_to(temp)
    with pytest.raises(ValueError): invoke()
    assert not target.exists()


def test_sql_guard_rollback_and_hidden_final(prepared):
    c,p,target,temp,invoke,content=prepared
    def guard(db):
        # Revocation only at B commit, after staging and final publication.
        return db.execute('SELECT status FROM acquisition_ledger').fetchone()[0]!='reader_import_ready'
    with pytest.raises(ValueError): invoke(guard=guard)
    assert target.exists() and state(prepared)=='reader_import_prepared' and not visible(prepared)
    assert c.storage.count('origin_links')==0
    assert invoke().changed and visible(prepared)


@pytest.mark.parametrize('change',['origin','placement','bytes','journal'])
def test_catalog_fence_revokes_after_changed_receipt(prepared,change):
    c,p,target,temp,invoke,content=prepared
    invoke(); assert visible(prepared)
    with c.storage.db as db:
        if change=='origin': db.execute('DELETE FROM origin_links')
        elif change=='placement': db.execute("UPDATE placements SET state='missing'")
        elif change=='journal': db.execute("UPDATE acquisition_ledger SET status='reader_import_ready'")
        else: target.write_bytes(b'changed')
    assert not visible(prepared)


def test_reserved_name_narrow_grammar():
    good='reader-import-v1-'+'a'*64+'.epub'
    assert final.reader_import_operation_for_path(Path('A/manual')/good)=='manual-reader:'+'a'*64
    for path in (Path('A/Acquisitions')/good,Path('A/manual/book.epub'),Path('A/manual')/(good+'.part'),Path('A/manual/sub')/good):
        assert final.reader_import_operation_for_path(path) is None


def test_pending_directory_migration_refuses_before_final_bytes(prepared):
    c,p,target,temp,invoke,content=prepared
    with c.storage.db as db:
        db.execute("INSERT INTO metadata VALUES('identity-directory-migration-v1','pending')")
    with pytest.raises(ValueError): invoke()
    assert state(prepared)=='reader_import_staged' and not target.exists() and not temp.exists()


def test_catalog_existing_visibility_boundary(prepared,monkeypatch):
    from cifereca.catalog import LocalCatalog
    c,p,target,temp,invoke,content=prepared
    catalog=LocalCatalog(c.storage,c.library)
    ordinary=c.library/'A'/'manual'/'ordinary.epub'
    assert catalog._canonical_stage_visible(ordinary)
    original=final._commit_reader_manual_placement
    with monkeypatch.context() as m:
        def stop(*a,**kw): raise OSError('before commit')
        m.setattr(final,'_commit_reader_manual_placement',stop)
        with pytest.raises(OSError): invoke()
    assert target.exists() and not catalog._canonical_stage_visible(target)
    assert invoke().changed and catalog._canonical_stage_visible(target)
    target.write_bytes(b'changed')
    assert not catalog._canonical_stage_visible(target)
