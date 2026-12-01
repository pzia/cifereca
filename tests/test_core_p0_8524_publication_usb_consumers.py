"""#8524: direct canonical B and USB source copy share the consumer lease."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from tests.test_core_p0_3171_atomic_publication_v14 import (
    store, new_source, register, target, publish, rows, BYTES,
)
from tests.test_p1_4985_usb_copy_observe_remove_real_fs import cycle
from tests.test_p1_2854_usb_live_source import live_args
from tests.test_p1_2854_usb_copy_preparation import copy_review


@pytest.mark.parametrize("other_thread", [False, True])
def test_direct_publication_cannot_borrow_native_lease(store, tmp_path, monkeypatch, other_thread):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    key, snapshot = new_source()
    register(store, "A", "seller", "card-A")
    path = target(tmp_path, "A")
    root = tmp_path / "EBooks"
    lock_path = acquisition_lock_file()
    with InterProcessLock(lock_path):
        pass
    lock_bytes = lock_path.read_bytes()

    def attempt():
        with pytest.raises(ValueError, match="canonical_publication_busy"):
            publish(store, root, path, key, snapshot)

    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        if other_thread:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(attempt).result(timeout=10)
        else:
            attempt()
        assert strict.strict_current()
        assert rows(store) == (0, 0, 0, 0)
        assert path.read_bytes() == BYTES
        assert lock_path.read_bytes() == lock_bytes
    assert publish(store, root, path, key, snapshot).changed
    assert rows(store) == (1, 1, 1, 1)


@pytest.mark.parametrize("other_thread", [False, True])
def test_usb_copy_cannot_read_under_native_lease(cycle, tmp_path, monkeypatch, other_thread):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    lock_path = acquisition_lock_file()
    with InterProcessLock(lock_path):
        pass
    lock_bytes = lock_path.read_bytes()
    payload = cycle.source.read_bytes()
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        if other_thread:
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(cycle.copy, cycle.consent).result(timeout=10)
        else:
            result = cycle.copy(cycle.consent)
        assert (result.status, result.reason) == ("blocked", "usb_copy_library_busy")
        assert strict.strict_current()
        assert not cycle.checked
        assert not cycle.final.exists()
        assert cycle.journal.get(cycle.consent.operation_id) is None
        assert cycle.source.read_bytes() == payload
        assert lock_path.read_bytes() == lock_bytes
    result = cycle.copy(cycle.consent)
    assert result.status == "completed", (result.status, result.reason)
    assert cycle.final.read_bytes() == payload
    assert cycle.source.read_bytes() == payload
