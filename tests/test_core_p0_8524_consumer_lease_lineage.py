"""#8524: native strict lease is not ordinary consumer authority."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.core import canonical_recovery as recovery
from cifereca.locking import InterProcessLock, LockBusyError
from cifereca.paths import acquisition_lock_file
from cifereca.plugin_api import Conflict, TransformRequest
from tests.test_core041_artifact_authority import Control
from tests.test_core_p0_4519_variant_no_clobber_scope import _broker, _assert_no_variant, SHA
from tests.test_core_p0_3171_convergence_execution import rig
from tests.test_core_p0_5225_canonical_recovery_snapshot import _staged, journal


def test_consumer_lineage_not_borrowable(tmp_path):
    path = tmp_path / "lock"
    with InterProcessLock(path) as ordinary:
        assert ordinary.consumer_current()
        with InterProcessLock(path, reentrant=True, consumer=True) as nested:
            assert nested.consumer_current()
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert not pool.submit(ordinary.consumer_current).result(timeout=10)
    assert not ordinary.consumer_current()
    before = path.read_bytes()
    with InterProcessLock(path, existing_nofollow=True) as strict:
        assert strict.strict_current() and not strict.consumer_current()
        with pytest.raises(LockBusyError):
            with InterProcessLock(path, reentrant=True, consumer=True):
                pytest.fail("strict lineage must not grant consumer admission")
        # Existing reviewed writer may still borrow the OS lease, but
        # that handle cannot authorize a different consumer.
        with InterProcessLock(path, reentrant=True) as borrowed:
            assert not borrowed.consumer_current()
        assert strict.strict_current()
        assert path.read_bytes() == before


@pytest.mark.parametrize("other_thread", [False, True])
def test_variant_publication_refuses_strict_lease(tmp_path, monkeypatch, other_thread):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    service, source, original_id, broker = _broker(tmp_path)
    path = acquisition_lock_file()
    with InterProcessLock(path):
        pass
    before = path.read_bytes()

    def attempt():
        with pytest.raises(Conflict) as caught:
            broker.execute_transform(TransformRequest(source, "optimize"), control=Control())
        assert caught.value.code == "artifact_variant_publication_busy"

    with InterProcessLock(path, existing_nofollow=True) as strict:
        if other_thread:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(attempt).result(timeout=10)
        else:
            attempt()
        assert strict.strict_current()
        assert path.read_bytes() == before
        _assert_no_variant(service, source, original_id, tmp_path / "library" / "Book.epub")
        assert not (tmp_path / "library" / "Optimized.epub").exists()
    converted = broker.execute_transform(TransformRequest(source, "optimize"), control=Control())
    assert converted.sha256 == SHA


def test_recovery_requires_ordinary_owning_lease(rig, monkeypatch):
    service, _, source, _, root, lock_path = rig
    offer = _staged(rig, monkeypatch)
    before = journal(service.storage)

    def recover(lock):
        return recovery.recover_completed_delivery(
            service.storage, source=source, offer_id=offer,
            library_root=root, shared_lock=lock)

    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        assert recover(strict) is None
        with InterProcessLock(lock_path, reentrant=True) as borrowed:
            assert recover(borrowed) is None
        assert strict.strict_current()
    with InterProcessLock(lock_path) as ordinary:
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(recover, ordinary).result(timeout=10) is None
        assert recover(ordinary) is not None
    assert recover(ordinary) is None
    assert journal(service.storage) == before
