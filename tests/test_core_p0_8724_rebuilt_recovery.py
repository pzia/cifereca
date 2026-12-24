"""P0 #8724: isolated launcher failure and restoration-proof regression."""
import json
import subprocess
import sys

import pytest
from cifereca import updater


@pytest.mark.parametrize("command", (*updater.PUBLIC_COMMANDS, updater.PYTHON_COMMAND))
@pytest.mark.parametrize("failure", ["missing_target", "missing_shebang"])
@pytest.mark.parametrize("root_name", ["ordinary", "install root ' $space"])
def test_broken_runtime_diagnostic(tmp_path, command, failure, root_name):
    root = tmp_path / root_name
    release = root / "releases" / "old"
    bindir = release / ".venv" / "bin"
    bindir.mkdir(parents=True)
    (root / "current").symlink_to(release, target_is_directory=True)
    historical = tmp_path / "python3.12-fixture"
    historical.symlink_to(sys.executable)
    (bindir / "python").symlink_to(historical)
    entry = bindir / command
    if command != updater.PYTHON_COMMAND:
        # Real executable, not a Cifereca CLI or real Python 3.12.
        entry.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        entry.chmod(0o755)
    # Mirror _write_launchers: managed wrappers require the reader lease file.
    updater.ensure_reader_lock(root)
    wrapper = tmp_path / "launcher"
    wrapper.write_text(updater._launcher_content(command, root))
    wrapper.chmod(0o755)
    args = ["-c", "print('ok')"] if command == updater.PYTHON_COMMAND else ["a b", "'$;"]
    success = subprocess.run([str(wrapper), *args], capture_output=True, text=True)
    assert success.returncode == 0, success.stderr
    assert success.stdout.splitlines() == (["ok"] if command == updater.PYTHON_COMMAND else args)
    historical.unlink()
    if failure == "missing_shebang":
        historical.write_text("#!/nonexistent-python-loader\n")
        historical.chmod(0o755)
    failed = subprocess.run([str(wrapper), *args], capture_output=True, text=True)
    assert failed.returncode == 127
    assert failed.stdout == ""
    assert "active interpreter unavailable" in failed.stderr
    assert (root / "current").resolve() == release


@pytest.mark.parametrize("command", updater.PUBLIC_COMMANDS)
def test_missing_entrypoint_diagnostic(tmp_path, command):
    root = tmp_path / "runtime"
    bindir = root / "current/.venv/bin"
    bindir.mkdir(parents=True)
    (bindir / "python").symlink_to(sys.executable)
    wrapper = tmp_path / "launcher"
    wrapper.write_text(updater._launcher_content(command, root))
    wrapper.chmod(0o755)
    failed = subprocess.run([str(wrapper)], capture_output=True, text=True)
    assert failed.returncode == 127
    assert failed.stdout == ""
    assert "active entry point unavailable" in failed.stderr


def test_dev_ownership_bytes_unchanged(tmp_path):
    path = tmp_path / "current/.venv/bin" / updater.DEV_COMMAND
    assert updater._launcher_content(updater.DEV_COMMAND, tmp_path) == f'#!/bin/sh\nexec "{path}" "$@"\n'


@pytest.mark.parametrize("mode", ["broken", "retry", "identity_mismatch", "plugin_failure", "first_install", "runtime_drift"])
def test_restoration_proof_separates_structure_and_runtime(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "root"
    root.mkdir()
    old = root / "releases" / "old"
    old.mkdir(parents=True)
    journal = tmp_path / "journal.json"
    transaction = {"core": {"before_current": None if mode == "first_install" else {"path": str(old)},
                            "before_previous": None}, "packages": {}}
    calls = []
    def save(path, tx, state):
        tx["state"] = state
        journal.write_text(json.dumps(tx))
    def restore_links(root, current, previous):
        if current:
            (root / "current").unlink(missing_ok=True)
            (root / "current").symlink_to(current)
    def verify(root, tx):
        calls.append("verify")
        if mode == "identity_mismatch" or (mode == "runtime_drift" and calls.count("verify") == 2):
            raise updater.UpdateError("mismatch")
        if mode != "first_install":
            assert (root / "current").resolve() == old
    runtime = tmp_path / "python"
    runtime.symlink_to(tmp_path / "missing")
    def smoke(release):
        calls.append("smoke")
        subprocess.run([str(runtime), "-I", "-S", "-c", "pass"], check=True)
        return {"desktop_ready": False}
    def plugin_smoke(release, tx):
        calls.append("plugin_smoke")
        if mode == "plugin_failure":
            raise updater.UpdateError("plugin failed")
        return {"plugin_count": 0}
    monkeypatch.setattr(updater, "_save_transaction", save)
    monkeypatch.setattr(updater, "_restore_transaction_packages", lambda *_: None)
    monkeypatch.setattr(updater, "_restore_release_links", restore_links)
    monkeypatch.setattr(updater, "_write_launchers", lambda *_: None)
    monkeypatch.setattr(updater, "_verify_restored_transaction_state", verify)
    monkeypatch.setattr(updater, "_smoke", smoke)
    monkeypatch.setattr(updater, "_smoke_restored_plugins", plugin_smoke)
    monkeypatch.setattr(updater, "bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(updater, "_retire_managed_dev_launcher", lambda *_: None)
    if mode == "plugin_failure":
        runtime.unlink()
        runtime.symlink_to(sys.executable)
    if mode == "first_install":
        updater._complete_transaction_restore(root, tmp_path, transaction, "restoring")
        assert calls == ["verify"]
        assert transaction["restoration_proof"]["core"] == "not_applicable"
        return
    with pytest.raises(updater.UpdateError):
        updater._complete_transaction_restore(root, tmp_path, transaction, "restoring")
    saved = json.loads(journal.read_text())
    assert saved["state"] == "restoration_incomplete"
    if mode == "identity_mismatch":
        assert calls == ["verify"]
        assert saved["restoration_proof"]["structure"] == "not_verified"
    elif mode == "plugin_failure":
        assert calls == ["verify", "smoke", "plugin_smoke", "verify"]
        assert saved["restoration_proof"]["plugins"] == "failed"
    elif mode == "runtime_drift":
        assert calls == ["verify", "smoke", "verify"]
        assert saved["restoration_proof"]["structure"] == "not_verified"
        assert saved["restoration_proof"]["core"] == "failed"
        assert saved["restoration_proof"]["plugins"] == "not_run"
        assert saved["restoration_errors"] == ["runtime_smoke_failed", "verification"]
    else:
        assert calls == ["verify", "smoke", "verify"]
        assert saved["restoration_proof"]["structure"] == "verified"
        assert saved["restoration_proof"]["core"] == "failed"
        assert saved["restoration_errors"] == ["runtime_smoke_failed"]
        if mode == "retry":
            runtime.unlink()
            runtime.symlink_to(sys.executable)
            updater._complete_transaction_restore(root, tmp_path, transaction, "restoring")
            assert transaction["state"] == "update_failed_restored"
            assert transaction["restoration_proof"]["core"] == "passed"
            assert transaction["restoration_proof"]["desktop"] == "not_ready"


def test_explicit_python_never_falls_back(tmp_path, monkeypatch):
    missing = str(tmp_path / "missing-python")
    calls = []
    def probe(exe):
        calls.append(exe)
        return None if exe == missing else (3, 14, 0)
    monkeypatch.setattr(updater, "_python_version", probe)
    with pytest.raises(updater.UpdateError, match="explicitement sélectionné"):
        updater.select_python(missing)
    assert calls == [missing]
