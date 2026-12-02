from __future__ import annotations

from pathlib import Path
import json
import os
import shlex
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "scripts" / "ci-install-gtk-e2e-runtime.sh"


def test_gtk_e2e_bootstrap_reuses_preinstalled_runtime_before_apt_refresh():
    source = BOOTSTRAP.read_text(encoding="utf-8")
    assert "dpkg-query" in source
    assert "command -v xvfb-run" in source
    assert "command -v dbus-run-session" in source
    assert source.index('apt-get "${apt_options[@]}" install --download-only') < source.index('apt-get "${alternate_options[@]}" update')
    assert source.count("install --download-only") == 2
    assert source.count("install --no-download") == 1
    assert 'apt-get "${selected_options[@]}" install --no-download' in source
    assert "sudo timeout --signal=TERM --kill-after=10s 75s" in source
    assert "sudo timeout --signal=TERM --kill-after=10s 90s" in source
    assert "sudo timeout --signal=TERM --kill-after=10s 150s" in source
    assert "signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg" in source
    assert "https://archive.ubuntu.com/ubuntu" in source
    assert "http://archive.ubuntu.com/ubuntu" not in source
    assert "https://security.ubuntu.com/ubuntu" in source
    assert "http://security.ubuntu.com/ubuntu" not in source
    assert "VERSION_CODENAME:-" in source


def test_pr_ci_does_not_bootstrap_or_run_gtk_e2e():
    pr_ci = (ROOT / ".github" / "workflows" / "pr-ci.yml").read_text(encoding="utf-8")
    assert "bash scripts/ci-install-gtk-e2e-runtime.sh" not in pr_ci
    assert "e2e/run.py" not in pr_ci
    assert "steps.scope.outputs.gui" not in pr_ci


def test_manual_e2e_workflow_keeps_shared_runtime_bootstrap():
    e2e_smoke = (ROOT / ".github" / "workflows" / "e2e-smoke.yml").read_text(encoding="utf-8")
    assert "bash scripts/ci-install-gtk-e2e-runtime.sh" in e2e_smoke



@pytest.mark.parametrize("mode,distro,expected", [
    ("preinstalled", "ubuntu", 0),
    ("primary", "ubuntu", 0),
    ("fallback", "ubuntu", 0),
    ("update_failure", "ubuntu", 100),
    ("download_failure", "ubuntu", 124),
    ("fallback", "debian", 1),
    ("local_failure", "ubuntu", 100),
    ("local_timeout", "ubuntu", 124),
    ("fallback_local_failure", "ubuntu", 100),
    ("recovery_failure", "ubuntu", 124),
    ("audit_failure", "ubuntu", 124),
    ("audit_dirty", "ubuntu", 124),
])
def test_signed_fallback_executes_bounded_commands_and_propagates_failure(tmp_path, mode, distro, expected):
    """Execute real shell control flow with fake OS/APT/runtime boundaries."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.jsonl"

    def executable(name, body):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)
        return path

    executable("dpkg-query", "#!/bin/sh\n"
               "if [ \"$APT_FAKE_MODE\" = preinstalled ]; then "
               "printf 'install ok installed'; else exit 1; fi\n")
    for name in ("xvfb-run", "dbus-run-session"):
        executable(name, "#!/bin/sh\nexit 0\n")
    executable("sudo", f"#!{sys.executable}\n" + """
import json,os,sys
args=sys.argv[1:]
with open(os.environ['APT_CALL_LOG'],'a') as stream: stream.write(json.dumps(args)+'\\n')
mode=os.environ['APT_FAKE_MODE']
alternate=any(arg.startswith('Dir::Etc::sourcelist=') for arg in args)
if '--download-only' in args:
    if not alternate and mode in ('fallback','update_failure','download_failure','fallback_local_failure'):
        sys.exit(124)
    if alternate and mode=='download_failure': sys.exit(124)
elif 'update' in args:
    if mode=='update_failure': sys.exit(100)
elif '--no-download' in args:
    if mode in ('local_failure','fallback_local_failure'): sys.exit(100)
    if mode in ('local_timeout','recovery_failure','audit_failure','audit_dirty'): sys.exit(124)
elif '--configure' in args:
    if mode=='recovery_failure': sys.exit(124)
elif '--audit' in args:
    if mode=='audit_failure': sys.exit(100)
    if mode=='audit_dirty': print('incomplete package')
else:
    sys.exit(99)
""")
    runtime = executable("runtime-validation", f"#!{sys.executable}\n" + """
import json,os
with open(os.environ['APT_CALL_LOG'],'a') as stream: stream.write(json.dumps(['runtime-validation'])+'\\n')
""")
    os_release = tmp_path / "os-release"
    os_release.write_text(f"ID={distro}\nVERSION_CODENAME=noble\n")
    source = BOOTSTRAP.read_text()
    assert source.count(". /etc/os-release") == 1
    assert source.count("/usr/bin/python3 - <<'PY'") == 1
    source = source.replace(". /etc/os-release", ". " + shlex.quote(str(os_release)))
    source = source.replace("/usr/bin/python3 - <<'PY'", shlex.quote(str(runtime)) + " - <<'PY'")
    target = tmp_path / "bootstrap.sh"
    target.write_text(source)
    result = subprocess.run(
        ["bash", str(target)], capture_output=True, text=True, timeout=5,
        env={**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
             "RUNNER_TEMP": str(tmp_path), "APT_CALL_LOG": str(log), "APT_FAKE_MODE": mode},
    )
    assert result.returncode == expected, result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    if mode == "preinstalled":
        assert calls == [["runtime-validation"]]
        return
    assert "75s" in calls[0] and "Acquire::Retries=0" in calls[0]
    assert "--download-only" in calls[0]
    if distro != "ubuntu":
        assert len(calls) == 1 and "unrecognized distro" in result.stderr
        return

    fallback = mode in ("fallback", "update_failure", "download_failure",
                        "fallback_local_failure")
    if fallback:
        fallback_update = calls[1]
        assert "90s" in fallback_update and "update" in fallback_update
        for option in ("Acquire::Retries=1", "Acquire::Languages=none",
                       "Acquire::IndexTargets::deb::CNF::DefaultEnabled=false"):
            assert option in fallback_update
        sources = (tmp_path / "cifereca-gtk-ubuntu.sources.list").read_text()
        assert sources.count("signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg") == 3
        assert sources.count("https://") == 3 and "trusted=yes" not in sources
        if mode == "update_failure":
            assert len(calls) == 2
            return
        assert "150s" in calls[2] and "--download-only" in calls[2]
        if mode == "download_failure":
            assert len(calls) == 3
            return
        local_index = 3
    else:
        local_index = 1

    local = calls[local_index]
    assert "150s" in local and "--no-download" in local
    assert "--download-only" not in local
    assert any(arg.startswith("Dir::Etc::sourcelist=") for arg in local) == fallback
    if fallback:
        assert [x for x in calls[2] if x.startswith("Dir::")] == [
            x for x in local if x.startswith("Dir::")]
    if expected == 0:
        assert calls[local_index + 1:] == [["runtime-validation"]]
    else:
        recovery = calls[local_index + 1]
        assert "60s" in recovery and recovery[-3:] == ["dpkg", "--configure", "-a"]
        if mode == "recovery_failure":
            assert len(calls) == local_index + 2
            assert "recovery failed" in result.stderr
        else:
            audit = calls[local_index + 2]
            assert "15s" in audit and audit[-2:] == ["dpkg", "--audit"]
            assert len(calls) == local_index + 3
            if mode in ("audit_failure", "audit_dirty"):
                assert "recovery audit failed" in result.stderr
            else:
                assert "original installation failure preserved" in result.stderr
        assert "transaction failed" in result.stderr
        assert ["runtime-validation"] not in calls
