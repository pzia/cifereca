"""Exercise the new broker methods with real reader FS and a scoped adapter."""
from types import SimpleNamespace
import pytest
from cifereca.core.device_usb_execution_broker import ReaderUsbExecutionBrokerImpl
from cifereca.core.device_usb_mount import observe_linux_usb_mount
from cifereca.core.device_usb_inventory_review import ReaderDocumentReview
from tests.test_p1_8188_reader_import_staging import context

class ScopedBroker(ReaderUsbExecutionBrokerImpl):
    def __init__(self, base):
        self.base = base
        self.service = base.service
    def _scope(self, identity_id, device_id):
        scope = self.base._scope(identity_id,device_id)
        if scope is None: return None
        return SimpleNamespace(epoch=scope.epoch,binding=scope.binding,
                               fingerprint=scope.binding['metadata']['usb_fingerprint'],base=scope)
    def _mount_attested(self,scope,mountpoint,*,mount_key=None):
        proof=observe_linux_usb_mount(identity_id=scope.base.identity_id,binding=scope.binding,mountpoint=mountpoint)
        return bool(proof is not None and self.base._current(scope.base)
                    and (mount_key is None or proof.scope_key()[2:]==mount_key))

def options(context):
    return dict(identity_id='A',device_id='reader-A',mountpoint=context.root,
                expected_profile_epoch=context.broker.epoch)

def test_read_only_inventory_and_review(context):
    broker=ScopedBroker(context.broker); kw=options(context)
    result=broker.inventory_existing(**kw)
    assert result is not None and len(result.entries)==1
    review=broker.review_existing(**kw,inventory=result,entry=result.entries[0])
    assert type(review) is ReaderDocumentReview and review.title=='Titre témoin'
    assert context.storage.count('acquisition_ledger')==context.storage.count('placements')==0

@pytest.mark.parametrize('change',['epoch','owner','mount','binding'])
def test_stale_review_refused(context,change):
    broker=ScopedBroker(context.broker); kw=options(context); result=broker.inventory_existing(**kw)
    if change=='epoch': context.broker.epoch+=1
    elif change=='owner': context.broker.owner='B'
    elif change=='mount': kw['mountpoint']=context.library/'A'
    else: context.binding['enabled']=False
    assert broker.review_existing(**kw,inventory=result,entry=result.entries[0]) is None
    assert broker.inventory_existing(**kw) is None
