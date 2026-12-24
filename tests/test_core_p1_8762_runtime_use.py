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


def test_startup_retention_runs_once_per_interval(tmp_path, monkeypatch):
    from cifereca import updater
    root = tmp_path / "runtime"
    release = root / "releases" / "current"
    release.mkdir(parents=True)
    (root / "current").symlink_to(release)
    monkeypatch.setattr(updater, "install_root", lambda: root)
    monkeypatch.setattr(use, "_SELF_PREFIX", release / ".venv")
    monkeypatch.setattr(updater.time, "time", lambda: 2_000_000_000)
    calls = []
    def cleanup(path):
        calls.append(path)
        return {"removed": 3, "deferred": 0, "other_stores": {}}
    monkeypatch.setattr(updater, "_strict_postcommit_cleanup", cleanup)
    assert updater._startup_retention()["removed"] == 3
    assert updater._startup_retention() == {"status": "not_due"}
    assert calls == [root]


def test_first_managed_application_entry_uses_shared_lease(tmp_path, monkeypatch):
    from cifereca import updater
    root = tmp_path / "runtime"
    release = root / "releases" / "current"
    release.mkdir(parents=True)
    (root / "current").symlink_to(release)
    monkeypatch.setattr(updater, "install_root", lambda: root)
    monkeypatch.setattr(use, "_SELF_PREFIX", release / ".venv")
    monkeypatch.setattr(use, "_legacy_reader_present", lambda *a: False)
    monkeypatch.setattr(sys, "argv", ["cifereca", "--help"])
    monkeypatch.setattr(updater, "_startup_retention", lambda: pytest.fail("help is not startup"))
    with use.managed_application_lease():
        with pytest.raises(ValueError, match="runtime_reader_busy"):
            with use.collection_lease(root, tmp_path / "packages"):
                pytest.fail("collection admitted")
