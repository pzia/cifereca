"""Real kernel lease tests; no replacement fence, no production activation."""
import errno
import os
import sys

import pytest

from cifereca.core.library_organizer_file_lease import _RelocationFileLease

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux kernel lease")


def test_lease_descriptor_handoff_and_revocation(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    old, new = root / "old.epub", root / "new.epub"
    old.write_bytes(b"synthetic")
    lease = _RelocationFileLease(root, old, new)
    try:
        fd = lease.duplicate(old)
        try:
            assert os.pread(fd, 9, 0) == b"synthetic"
        finally:
            os.close(fd)
        os.link(old, new)
        lease.require_named(old)
        fd = lease.duplicate(new)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        old.unlink()
        assert lease.current()
        with pytest.raises(OSError) as exc:
            os.open(new, os.O_RDONLY | os.O_NONBLOCK)
        assert exc.value.errno == errno.EAGAIN
        assert not lease.current()
        with pytest.raises(ValueError):
            lease.duplicate(new)
        assert not lease.current()
    finally:
        lease.close()
    assert new.read_bytes() == b"synthetic"
    assert not lease.current()


def test_preexisting_reader_and_namespace_drift(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    old, new = root / "old.epub", root / "new.epub"
    old.write_bytes(b"synthetic")
    with old.open("rb"):
        with pytest.raises(OSError) as exc:
            _RelocationFileLease(root, old, new)
        assert exc.value.errno == errno.EAGAIN
    lease = _RelocationFileLease(root, old, new)
    try:
        root.chmod(0o755)
        assert not lease.current()
        root.chmod(0o700)
        assert not lease.current()
    finally:
        lease.close()
    assert old.read_bytes() == b"synthetic"
    assert not new.exists()


def test_native_manifest_refuses_preopened_file(monkeypatch):
    from cifereca.core import library_organizer_execution as execution
    from tests.test_core_p0_8524_disposable_native_writer import (
        test_real_manifest_worker_on_disposable_core as exercise,
    )

    original = execution._NativePilotConsent.execute

    observed = []

    def with_reader(self, challenge):
        if self._used:
            return original(self, challenge)
        scope = self._pending[0]
        entry, = self.entries
        with (scope.root / scope.directory / entry.source).open("rb"):
            result = original(self, challenge)
            observed.append(result)
            return result

    # Instrument the actual native consent boundary, not the fence or writer.
    monkeypatch.setattr(execution._NativePilotConsent, "execute", with_reader)
    exercise(monkeypatch, "reader")
    assert observed == [{"status": "blocked", "changed": 0}]


def test_independent_supervisor_death_revokes_writer(tmp_path):
    import fcntl

    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    old, new = root / "old.epub", root / "new.epub"
    old.write_bytes(b"synthetic")
    lease = _RelocationFileLease(root, old, new)
    try:
        assert lease._supervisor.pid != os.getpid()
        assert lease.current()
        fd = lease.duplicate(old)
        try:
            assert fcntl.fcntl(fd, fcntl.F_GETOWN) == lease._supervisor.pid
            assert os.pread(fd, 9, 0) == b"synthetic"
        finally:
            os.close(fd)
        lease._supervisor.kill()
        lease._supervisor.wait(timeout=5)
        assert not lease.current()
        with pytest.raises(ValueError):
            lease.duplicate(old)
        assert not lease.current()
        assert not new.exists()
    finally:
        lease.close()
    assert old.read_bytes() == b"synthetic"
