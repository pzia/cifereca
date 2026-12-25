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


@pytest.mark.parametrize("reader", ["argv", "cwd", None])
def test_legacy_reader_observation_keeps_positive_evidence(tmp_path, monkeypatch, reader):
    root, packages, proc = (tmp_path / name for name in ("runtime", "packages", "proc"))
    proc.mkdir()
    denied = proc / str(os.getpid() + 100000)
    visible = proc / str(os.getpid() + 100001)
    for process in (denied, visible):
        process.mkdir()
        (process / "cmdline").write_bytes(b"unrelated\0")
        (process / "cwd").symlink_to(tmp_path)
    if reader == "argv":
        (visible / "cmdline").write_bytes(os.fsencode(root / "releases/old/bin/cifereca") + b"\0")
    elif reader == "cwd":
        (visible / "cwd").unlink()
        (visible / "cwd").symlink_to(root / "releases/old")
    original_iterdir, original_readlink = Path.iterdir, os.readlink

    def iterdir(path):
        return iter((denied, visible)) if path == proc else original_iterdir(path)

    def readlink(path, *args, **kwargs):
        if path == denied / "cwd":
            raise PermissionError("inaccessible process")
        return original_readlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(os, "readlink", readlink)
    assert use._legacy_reader_present(root, packages, proc=proc) is (reader is not None)


def test_missing_reader_lock_refuses_managed_launcher(tmp_path):
    from cifereca import updater
    root = tmp_path / "runtime"
    bindir = root / "current/.venv/bin"
    bindir.mkdir(parents=True)
    (bindir / "python").symlink_to(sys.executable)
    wrapper = tmp_path / "launcher"
    wrapper.write_text(updater._launcher_content(updater.PYTHON_COMMAND, root))
    wrapper.chmod(0o755)
    result = subprocess.run([str(wrapper), "-c", "print('must not run')"], capture_output=True, text=True)
    assert result.returncode == 75
    assert result.stdout == ""
    assert not (root / use.LOCK_NAME).exists()


def test_unreadable_legacy_argv_still_defers(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    process = proc / str(os.getpid() + 100000)
    process.mkdir(parents=True)
    (process / "cmdline").write_bytes(b"unrelated\0")
    original = Path.open

    def open_path(path, *args, **kwargs):
        if path == process / "cmdline":
            raise PermissionError("inaccessible argv")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    with pytest.raises(ValueError, match="runtime_reader_observation_unqualified"):
        use._legacy_reader_present(tmp_path / "runtime", tmp_path / "packages", proc=proc)


@pytest.mark.parametrize("bad_receipt", ["none", "invalid", "symlink"])
def test_failed_startup_records_result_and_receipt_never_grants_deletion(
    tmp_path, monkeypatch, bad_receipt,
):
    from cifereca import updater
    root = tmp_path / "runtime"
    release = root / "releases" / "current"
    release.mkdir(parents=True)
    (root / "current").symlink_to(release)
    monkeypatch.setattr(updater, "install_root", lambda: root)
    monkeypatch.setattr(use, "_SELF_PREFIX", release / ".venv")
    monkeypatch.setattr(updater.time, "time", lambda: 2_000_000_000)
    receipt = root / updater._STARTUP_RETENTION_FILE
    outside = tmp_path / "user-file"
    outside.write_bytes(b"unchanged")
    if bad_receipt == "invalid":
        receipt.write_bytes(b"not-json")
    elif bad_receipt == "symlink":
        receipt.symlink_to(outside)

    def fail(_):
        raise OSError("private arbitrary exception text")

    monkeypatch.setattr(updater, "_strict_postcommit_cleanup", fail)
    result = updater._startup_retention()
    assert result["deferred"] == 1 and result["reason"] == "cleanup_failed"
    assert outside.read_bytes() == b"unchanged"
    if bad_receipt == "symlink":
        assert receipt.is_symlink() and result["receipt_status"] == "unavailable"
        assert updater._read_retention_attempt(root) == {"receipt_status": "invalid"}
    else:
        attempt = updater._read_retention_attempt(root)
        assert attempt["receipt_status"] == "recorded"
        assert attempt["result"] == {"removed": None, "deferred": 1, "reason": "cleanup_failed"}
        assert updater._startup_retention() == {"status": "not_due"}


def test_deferred_postcommit_does_not_throttle_first_launch(tmp_path, monkeypatch):
    from cifereca import updater
    root = tmp_path / "runtime"
    release = root / "releases" / "current"
    release.mkdir(parents=True)
    (root / "current").symlink_to(release)
    monkeypatch.setattr(updater, "install_root", lambda: root)
    monkeypatch.setattr(use, "_SELF_PREFIX", release / ".venv")
    monkeypatch.setattr(updater.time, "time", lambda: 2_000_000_000)
    calls = []

    def sweep(_):
        calls.append(True)
        return {"removed": None, "deferred": 1, "other_stores": {
            "releases": {"status": "deferred", "removed": None, "candidates": 11,
                         "reason": "runtime_reader_old_updater", "failure_phase": "apply"},
        }}

    monkeypatch.setattr(updater, "_strict_postcommit_cleanup", sweep)
    updater._run_retention_attempt(root, trigger="postcommit")
    first = updater._read_retention_attempt(root)
    assert first["trigger"] == "postcommit"
    assert first["result"]["other_stores"]["releases"]["candidates"] == 11
    updater._startup_retention()
    assert updater._read_retention_attempt(root)["trigger"] == "startup"
    assert updater._startup_retention() == {"status": "not_due"}
    assert calls == [True, True]


@pytest.mark.parametrize("record", [
    {"schema": 1, "attempted_at": 2_000_000_000, "result": {"deferred": -1}},
    {"schema": 1, "attempted_at": float("inf"), "result": {"deferred": 0}},
])
def test_bad_attempt_values_report_invalid_without_mutation(tmp_path, record):
    import json
    from cifereca import updater
    receipt = tmp_path / updater._STARTUP_RETENTION_FILE
    receipt.write_text(json.dumps(record))
    original = receipt.read_bytes()
    assert updater._read_retention_attempt(tmp_path) == {"receipt_status": "invalid"}
    assert receipt.read_bytes() == original
