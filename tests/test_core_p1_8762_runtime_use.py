"""Real kernel lease and legacy process observation on disposable paths."""
import fcntl
import os
from pathlib import Path
import subprocess
import sys

import pytest

from cifereca import updater_runtime_use as use


def test_reader_blocks_collector_and_releases_on_exit(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    packages = tmp_path / "packages"
    use.ensure_reader_lock(root)
    monkeypatch.setattr(use, "_legacy_reader_present", lambda *a: False)
    fd = os.open(root / use.LOCK_NAME, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        with pytest.raises(ValueError, match="runtime_reader_busy"):
            with use.collection_lease(root, packages):
                pytest.fail("reader admitted")
    finally:
        os.close(fd)
    with use.collection_lease(root, packages):
        pass


def test_old_running_updater_defers_physical_collection(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    old = root / "releases" / "old"
    current = root / "releases" / "current"
    old.mkdir(parents=True)
    current.mkdir()
    (root / "current").symlink_to(current)
    monkeypatch.setattr(use, "_SELF_PREFIX", old / ".venv")
    monkeypatch.setattr(use, "_legacy_reader_present", lambda *a: False)
    with pytest.raises(ValueError, match="runtime_reader_old_updater"):
        with use.collection_lease(root, tmp_path / "packages"):
            pytest.fail("old interpreter admitted")


def test_legacy_managed_argv_is_detected(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)",
                              str(root / "releases" / "old" / ".venv" / "bin" / "cifereca")])
    try:
        assert use._legacy_reader_present(root, tmp_path / "packages")
    finally:
        child.terminate()
        child.wait(timeout=5)


def test_lock_symlink_is_never_followed(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"untouched")
    (root / use.LOCK_NAME).symlink_to(outside)
    with pytest.raises((ValueError, OSError)):
        use.ensure_reader_lock(root)
    assert outside.read_bytes() == b"untouched"
