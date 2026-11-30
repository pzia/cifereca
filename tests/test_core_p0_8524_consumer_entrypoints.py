"""#8524: public catalogue/import and Sync cannot borrow native strict leases."""
import pytest

from cifereca.core.convergence_execution import execute_admitted_convergence
from cifereca.locking import InterProcessLock, LockBusyError
from cifereca.providers import ProviderConfigurationError
from tests.test_core_p0_8524_pilot_consumer_contention import pilot_core, _snapshot
from tests.test_core_p0_3171_convergence_execution import rig, run, fake_delivery
from tests.test_core_p0_3171_atomic_publication_v14 import rows


@pytest.mark.parametrize("consumer", ["scan", "index", "import"])
def test_same_thread_consumer_cannot_borrow_native_lease(pilot_core, consumer):
    core, root, source, pending, lock_path = pilot_core
    service = core.library
    before = _snapshot(core, root)
    lock_bytes = lock_path.read_bytes()
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        if consumer == "scan":
            with pytest.raises(LockBusyError):
                service.catalog_scan()
        elif consumer == "index":
            with pytest.raises(LockBusyError):
                service.catalog_index_path(
                    pending, title="Pending", item_id="pending",
                    identity_id="A", provider_id="local")
        else:
            with pytest.raises(ProviderConfigurationError, match="Bibliothèque occupée"):
                service.import_acsm(root / "absent.acsm", identity_id="A")
        assert strict.strict_current()
        assert _snapshot(core, root) == before
        assert lock_path.read_bytes() == lock_bytes
    # Ordinary Sync nesting remains supported, including actual indexing.
    with InterProcessLock(lock_path) as ordinary:
        assert service.catalog_index_path(
            pending, title="Pending", item_id="pending",
            identity_id="A", provider_id="local")["status"] == "indexed"
        assert ordinary.consumer_current()


@pytest.mark.parametrize("borrowed", [False, True])
def test_sync_admission_rejects_strict_lineage_before_get(rig, borrowed):
    service, account, source, snapshot, root, lock_path = rig

    def execute(lease):
        with pytest.raises(ValueError, match="convergence_core_admission_required"):
            execute_admitted_convergence(
                service, account, service._sessions[(
                    account.provider_id, account.credential_id,
                )], snapshot, admitted_epoch=service._source_context_epoch,
                shared_lock=lease, library_root=root,
                persisted_consent=frozenset({source}),
                consent_still_current=lambda key: key == source,
                deliver=lambda *_: pytest.fail("strict lease cannot authorize GET"),
            )

    with InterProcessLock(lock_path):
        pass
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        if borrowed:
            with InterProcessLock(lock_path, reentrant=True) as nested:
                execute(nested)
        else:
            execute(strict)
        assert strict.strict_current()
        assert service.calls == 0
        assert rows(service.storage) == (0, 0, 0, 0)
    result, = run(service, account, snapshot, root, lock_path, {source},
                  fake_delivery(service, root))
    assert result.status == "downloaded"
    assert service.calls == 1
