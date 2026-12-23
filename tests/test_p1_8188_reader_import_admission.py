"""Broker admission on actual filesystem and SQLite adapter (not full Storage)."""
from dataclasses import replace
import json
from types import SimpleNamespace
from threading import Event

import pytest
from cifereca.core import device_usb_import_finalization as final
from cifereca.core import device_usb_import_admission as admission
from cifereca.core.device_usb_execution_broker import ReaderUsbExecutionBrokerImpl
from tests.test_p1_8188_reader_import_finalization import prepared
from tests.test_p1_8188_reader_import_staging import context


@pytest.fixture
def flow(prepared, monkeypatch):
    c, old, target, temp, _, content = prepared
    service = c.broker.service
    service.current_identity = SimpleNamespace(identity_id='A')
    service._account_context_epoch = 7
    service.config.data = {}
    service._plugin_manager = SimpleNamespace(registry_generation=1)
    service._source_context_epoch = 1
    service.projections = []
    def index(path, *, identity_id):
        service.projections.append((path, identity_id))
        from hashlib import sha256
        return {'status':'indexed', 'artifact_id':'sha256:'+sha256(path.read_bytes()).hexdigest()}
    service.catalog_index_path = index
    monkeypatch.setattr(admission, 'configured_identity_roots',
        lambda config, owner: {owner: (c.library/owner,)})
    c.binding.update(label='Reader',created_at=1,updated_at=1)
    with c.storage.db as db:
        db.execute('CREATE TABLE device_bindings(device_id TEXT PRIMARY KEY,identity_id TEXT,label TEXT,enabled INTEGER,target_directory TEXT,metadata_json TEXT,created_at INTEGER,updated_at INTEGER)')
        db.execute('INSERT INTO device_bindings VALUES(?,?,?,?,?,?,?,?)', ('reader-A','A','Reader',1,c.binding['target_directory'],json.dumps(c.binding['metadata']),1,1))
    class Broker(ReaderUsbExecutionBrokerImpl):
        def __init__(self): self.service=service
        def _scope(self, identity_id, device_id):
            x=c.broker._scope(identity_id,device_id)
            if x is None: return None
            return SimpleNamespace(**vars(x),identity=service.current_identity,
                                    fingerprint=c.binding['metadata']['usb_fingerprint'])
        def _current(self, scope):
            return self._scope(scope.identity_id,scope.device_id)==scope
        def _mount_attested(self,scope,mountpoint,*,mount_key=None):
            proof=admission.observe_linux_usb_mount(identity_id=scope.identity_id,binding=scope.binding,mountpoint=mountpoint)
            return proof is not None and self._current(scope) and (mount_key is None or proof.scope_key()[2:]==mount_key)
    broker=Broker()
    def preview():
        kw=dict(identity_id='A',device_id='reader-A',mountpoint=c.root,expected_profile_epoch=7)
        inventory=broker.inventory_existing(**kw)
        return broker.prepare_existing_import(**kw,inventory=inventory,entry=inventory.entries[0])
    return c,service,broker,preview,target,temp,content


def test_exact_admission_publishes_once(flow, caplog):
    caplog.set_level('INFO', logger='cifereca')
    caplog.clear()
    c,service,broker,preview,target,temp,content=flow
    a=preview(); assert a is not None
    assert broker.admit_existing_import(a,confirmed=True,rights_confirmed=False) is None
    work=broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)
    assert callable(work)
    assert broker.admit_existing_import(a,confirmed=True,rights_confirmed=True) is None
    assert work().status=='published'
    assert work().status=='consent_consumed'
    assert [m for m in caplog.messages if m.startswith('reader-import phase=')] == [
        'reader-import phase=projection verdict=published reason=status',
        'reader-import phase=consent verdict=consent_consumed reason=status',
    ]
    assert final.reader_import_visible(c.storage,target,a.plan.operation_id)
    assert target.read_bytes()==content==(c.root/'book.epub').read_bytes()
    assert c.storage.count('origin_links')==1 and c.storage.count('entitlements')==0
    assert service.projections==[(target,'A')]
    assert broker.admit_existing_import(preview(),confirmed=True,rights_confirmed=True) is None


@pytest.mark.parametrize('change',['epoch','source_epoch','config','registry','identity','cancelled','binding','binding_revision','duplicate'])
def test_revoke_after_consent(flow,change):
    c,service,broker,preview,target,temp,content=flow
    a=preview(); assert a is not None
    event=Event(); work=broker.admit_existing_import(a,confirmed=True,rights_confirmed=True,cancelled=event.is_set)
    assert callable(work)
    if change=='epoch': service._account_context_epoch+=1
    elif change=='source_epoch': service._source_context_epoch+=1
    elif change=='config': service.config.data={}
    elif change=='registry': service._plugin_manager.registry_generation+=1
    elif change=='identity': service.current_identity=SimpleNamespace(identity_id='A')
    elif change=='cancelled': event.set()
    elif change=='binding':
        with c.storage.db as db: db.execute('UPDATE device_bindings SET enabled=0')
    elif change=='binding_revision':
        with c.storage.db as db: db.execute('UPDATE device_bindings SET updated_at=2')
    elif change=='duplicate':
        with c.storage.db as db:
            digest=a.plan.entry.sha256
            db.execute('INSERT INTO artifacts(artifact_id,sha256,size,media_format) VALUES(?,?,?,?)',('sha256:'+digest,digest,len(content),'epub'))
            db.execute("INSERT INTO placements(placement_id,artifact_id,identity_id,state) VALUES('other',?,'A','present')",('sha256:'+digest,))
    assert work().status not in ('published','already_published')
    assert not target.exists() and c.storage.count('origin_links')==0


def test_fresh_consent_after_ready_failure(flow,monkeypatch,caplog):
    caplog.set_level('INFO', logger='cifereca')
    c,service,broker,preview,target,temp,content=flow
    a=preview(); work=broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)
    with monkeypatch.context() as m:
        def fail(*args,**kwargs): raise OSError('injected')
        m.setattr(final,'_commit_reader_manual_placement',fail)
        assert work().status=='reconciliation_required'
        assert 'reader-import phase=finalization verdict=reconciliation_required reason=os_error' in caplog.messages
    assert target.exists() and not final.reader_import_visible(c.storage,target,a.plan.operation_id)
    b=preview(); assert b is not None and b.plan.operation_id==a.plan.operation_id
    assert broker.admit_existing_import(b,confirmed=True,rights_confirmed=True)().status=='published'
    assert final.reader_import_visible(c.storage,target,a.plan.operation_id)


def test_fresh_stage_then_publish(flow):
    c,service,broker,preview,target,temp,content=flow
    a=preview()
    old=c.storage.acquisition_get(a.plan.operation_id)['metadata']['stage_directory']
    with c.storage.db as db: db.execute('DELETE FROM acquisition_ledger')
    a=preview(); assert broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)().status=='published'
    assert c.storage.acquisition_get(a.plan.operation_id)['metadata']['stage_directory']!=old
    assert target.read_bytes()==content


def test_postcommit_projection_failure_is_not_failed_import(flow, caplog):
    caplog.set_level('INFO', logger='cifereca')
    c,service,broker,preview,target,temp,content=flow
    def fail(*a,**kw): raise OSError('injected projection failure')
    service.catalog_index_path=fail
    a=preview(); assert broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)().status=='published_projection_pending'
    assert 'reader-import phase=projection verdict=published_projection_pending reason=os_error' in caplog.messages
    assert final.reader_import_visible(c.storage,target,a.plan.operation_id)
    assert c.storage.count('origin_links')==1
    assert broker.admit_existing_import(preview(),confirmed=True,rights_confirmed=True) is None


def test_source_substitution_after_candidate_write_refused(flow,monkeypatch):
    c,service,broker,preview,target,temp,content=flow
    a=preview(); original=final._write_candidate
    def replace_source(*args,**kwargs):
        pin=original(*args,**kwargs)
        source=c.root/'book.epub'; source.rename(c.root/'book.old'); source.write_bytes(content)
        return pin
    monkeypatch.setattr(final,'_write_candidate',replace_source)
    assert broker.admit_existing_import(a,confirmed=True,rights_confirmed=True)().status=='reconciliation_required'
    assert not target.exists() and c.storage.count('origin_links')==0


def test_confirmation_names_exact_bytes_profile_and_destination(flow):
    from cifereca.gui.reader_inventory_dialog import _import_summary
    c,service,broker,preview,target,temp,content=flow
    a=preview(); text=_import_summary(a)
    assert a.plan.entry.sha256 in text and str(target) in text and 'Profil : A' in text
    assert 'Source : book.epub' in text and f'{len(content)} octets' in text
    assert 'droit de copie' in text and 'Aucun fichier de la liseuse' in text


def test_nonpresent_same_sha_blocks_before_publication(flow):
    c,service,broker,preview,target,temp,content=flow
    a=preview(); digest=a.plan.entry.sha256
    with c.storage.db as db:
        db.execute('INSERT INTO artifacts(artifact_id,sha256,size,media_format) VALUES(?,?,?,?)',('sha256:'+digest,digest,len(content),'epub'))
        db.execute("INSERT INTO placements(placement_id,artifact_id,identity_id,state) VALUES('other',?,'A','missing')",('sha256:'+digest,))
    a=preview(); assert a.plan.comparison=='same_sha_conflict'
    assert broker.admit_existing_import(a,confirmed=True,rights_confirmed=True) is None
    assert not target.exists()
