"""Physical read lifetime and contention without a warm-cache regression."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from cifereca.core.epub_cover_failure_qualification import qualify_failed_epub_cover
from cifereca.core.epub_cover_materialization import EpubCoverPhysicalCache
from cifereca.locking import InterProcessLock, LockBusyError, shared_physical_reader
from cifereca.paths import acquisition_lock_file
from tests.test_core_p1_6168_epub_cover_materialization import prepared


def test_shared_readers_coexist_and_strict_or_ordinary_writer_cannot_borrow(tmp_path):
    path = tmp_path / "acquisition.lock"
    assert not path.exists()
    ready, release = Event(), Event()

    def other():
        with shared_physical_reader(path) as current:
            assert current()
            ready.set()
            assert release.wait(5)
            assert current()

    with shared_physical_reader(path) as current:
        assert current() and path.read_bytes() == b""
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(other)
            try:
                assert ready.wait(5)
                for kwargs in ({"existing_nofollow": True},
                               {"reentrant": True, "consumer": True}):
                    with pytest.raises(LockBusyError):
                        with InterProcessLock(path, **kwargs):
                            pytest.fail("exclusive writer admitted during shared read")
                assert current()
            finally:
                release.set()
            worker.result(timeout=5)
        assert current() and path.read_bytes() == b""
    assert not current()
    with InterProcessLock(path, existing_nofollow=True) as strict:
        with pytest.raises(LockBusyError):
            with shared_physical_reader(path):
                pytest.fail("reader borrowed strict authority")
        assert strict.strict_current() and path.read_bytes() == b""
    with InterProcessLock(path) as ordinary:
        with shared_physical_reader(path) as current:
            assert current() and ordinary.consumer_current()
        assert ordinary.consumer_current()


def test_shared_reader_rechecks_named_inode(tmp_path):
    path = tmp_path / "acquisition.lock"
    with shared_physical_reader(path) as current:
        assert current()
        path.rename(path.with_suffix(".old"))
        path.write_text("replacement")
        assert not current()
    assert path.read_text() == "replacement"


@pytest.mark.parametrize("other_thread", [False, True])
def test_cold_cover_and_qualification_refuse_strict_while_warm_cache_remains_available(
        prepared, tmp_path, monkeypatch, other_thread):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    book, ref, image = prepared
    lock_path = acquisition_lock_file()
    with InterProcessLock(lock_path):
        pass
    cache = EpubCoverPhysicalCache()
    original = book.read_bytes()

    def cold():
        assert EpubCoverPhysicalCache._restore(ref, book) is None
        verdict = qualify_failed_epub_cover(ref, source_path=book)
        assert verdict.state == "retryable" and not verdict.permits_url_fallback

    try:
        with InterProcessLock(lock_path, existing_nofollow=True) as strict:
            assert cache.request(ref, source_path=book).result(timeout=5) == image.resolve().as_uri()
            assert qualify_failed_epub_cover(ref, source_path=book).state == "available"
            image.unlink()
            if other_thread:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(cold).result(timeout=5)
            else:
                cold()
            assert strict.strict_current() and not image.exists()
            assert book.read_bytes() == original
        assert EpubCoverPhysicalCache._restore(ref, book) == image.resolve().as_uri()
        assert qualify_failed_epub_cover(ref, source_path=book).state == "available"
        assert book.read_bytes() == original
    finally:
        cache.close()
