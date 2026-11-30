"""#2770: test the standard pip dry-run admission, offline and without pip IO."""
from __future__ import annotations

import json
import hashlib
import os
import sys
import zipfile
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from cifereca.plugins.python_quarantine import QuarantineRejected, check_pip_report
from cifereca.plugins.python_dependencies import PythonDependencyError, PythonDependencyManager
from cifereca.plugins import python_dependencies as manager_module
from cifereca.update_progress import update_operation


NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
SHA = "a" * 64


def _item(name="sample-pkg", version="1.2.3", sha=SHA, host="files.pythonhosted.org"):
    wheel = name.replace("-", "_") + "-" + version + "-py3-none-any.whl"
    url = f"https://{host}/packages/a/b/{wheel}"
    item = {
        "metadata": {"name": name, "version": version},
        "download_info": {"url": url, "archive_info": {"hashes": {"sha256": sha}}},
    }
    return item, {
        "info": {"name": name, "version": version},
        "urls": [{
            "filename": wheel, "url": url, "packagetype": "bdist_wheel",
            "digests": {"sha256": sha}, "yanked": False,
            "upload_time_iso_8601": (NOW - timedelta(days=7)).isoformat().replace("+00:00", "Z"),
        }],
    }


def _check(item, registry, now=NOW):
    return check_pip_report(
        {"install": [item]}, now=now,
        read_release=lambda name, version: registry,
    )


def test_71h_59min_fails_and_exactly_72h_passes():
    item, release = _item()
    release["urls"][0]["upload_time_iso_8601"] = (
        NOW - timedelta(hours=71, minutes=59, seconds=59)
    ).isoformat().replace("+00:00", "Z")
    with pytest.raises(QuarantineRejected, match="^dependency_too_recent$"):
        _check(item, release)
    release["urls"][0]["upload_time_iso_8601"] = (
        NOW - timedelta(hours=72)
    ).isoformat().replace("+00:00", "Z")
    assert _check(item, release) == (
        item["download_info"]["url"] + "#sha256=" + SHA,
    )


def test_old_version_new_wheel_is_not_eligible():
    item, release = _item(version="0.0.1")
    release["urls"][0]["upload_time_iso_8601"] = (
        NOW - timedelta(minutes=1)
    ).isoformat().replace("+00:00", "Z")
    with pytest.raises(QuarantineRejected, match="dependency_too_recent"):
        _check(item, release)


@pytest.mark.parametrize("mutation,reason", [
    ("hash", "dependency_provenance_unavailable"),
    ("date", "dependency_provenance_unavailable"),
    ("naive", "dependency_provenance_unavailable"),
    ("wrong_url", "dependency_provenance_unavailable"),
    ("yanked", "dependency_not_eligible"),
    ("other_host", "dependency_provenance_unavailable"),
    ("no_hash", "dependency_provenance_unavailable"),
    ("source_archive", "dependency_provenance_unavailable"),
    ("missing_file", "dependency_provenance_unavailable"),
])
def test_missing_or_inconsistent_provenance_fails_closed(mutation, reason):
    item, release = _item()
    row = release["urls"][0]
    if mutation == "hash":
        row["digests"]["sha256"] = "b" * 64
    elif mutation == "date":
        row.pop("upload_time_iso_8601")
    elif mutation == "naive":
        row["upload_time_iso_8601"] = "2026-10-15T12:00:00"
    elif mutation == "wrong_url":
        row["url"] = "https://files.pythonhosted.org/packages/OTHER.whl"
    elif mutation == "yanked":
        row["yanked"] = True
    elif mutation == "other_host":
        item["download_info"]["url"] = "https://untrusted.example.org/file.whl"
    elif mutation == "no_hash":
        item["download_info"]["archive_info"]["hashes"] = {}
    elif mutation == "source_archive":
        row["packagetype"] = "sdist"
    elif mutation == "missing_file":
        release["urls"] = []
    with pytest.raises(QuarantineRejected, match="^" + reason + "$"):
        _check(item, release)


def test_expired_or_broken_clock_does_not_admit():
    item, release = _item()
    with pytest.raises(QuarantineRejected, match="dependency_provenance_unavailable"):
        _check(item, release, datetime(2026, 10, 22, 12, 0))
    with pytest.raises(QuarantineRejected, match="dependency_provenance_unavailable"):
        _check(item, release, NOW - timedelta(days=100))


def test_transitive_dependency_must_also_be_aged():
    direct, old = _item()
    transitive, fresh = _item("required-subpackage", version="2.3")
    fresh["urls"][0]["upload_time_iso_8601"] = (NOW - timedelta(hours=12)).isoformat()
    by_name = {"sample-pkg": old, "required-subpackage": fresh}
    with pytest.raises(QuarantineRejected, match="dependency_too_recent"):
        check_pip_report(
            {"install": [direct, transitive]}, now=NOW,
            read_release=lambda name, version: by_name[name],
        )
    fresh["urls"][0]["upload_time_iso_8601"] = (NOW - timedelta(hours=169)).isoformat()
    result = check_pip_report(
        {"install": [direct, transitive]}, now=NOW,
        read_release=lambda name, version: by_name[name],
    )
    assert len(result) == 2 and all("#sha256=" + SHA in link for link in result)


def test_pip_dry_run_checks_every_wheel_before_any_mutating_install(monkeypatch):
    item, registry = _item()
    called = []
    def fake_pip(command, **kwargs):
        called.append(command)
        if "--dry-run" in command:
            Path(command[command.index("--report") + 1]).write_text(
                json.dumps({"install": [item]}), encoding="utf-8",
            )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    monkeypatch.setattr(manager_module, "check_pip_report", lambda report, now: (
        item["download_info"]["url"] + "#sha256=" + SHA,
    ))
    events = []
    with update_operation("dev_snapshot", callback=events.append):
        PythonDependencyManager(allow_index=True)._pip_install(("sample-pkg>=1",), ())
    assert [(e["stage"], e["status"]) for e in events if e["stage"].startswith("pip_")] == [
        ("pip_resolve", "RUNNING"), ("pip_resolve", "OK"),
        ("pip_admit", "RUNNING"), ("pip_admit", "OK"),
        ("pip_install", "RUNNING"), ("pip_install", "OK"),
    ]
    assert all(e["duration_ms"] >= 0 for e in events if e["stage"].startswith("pip_") and e["status"] == "OK")
    assert item["download_info"]["url"] not in repr(events)
    assert len(called) == 2
    assert "--dry-run" in called[0] and "--report" in called[0]
    assert "--only-binary=:all:" in called[0]
    assert "--no-cache-dir" in called[0]
    assert "--no-index" in called[1] and "--no-deps" in called[1]
    assert "#sha256=" + SHA in called[1][-1]
    assert "sample-pkg>=1" not in called[1]


def test_ineligible_or_missing_pypi_proof_never_mutates_venv(monkeypatch):
    item, registry = _item()
    commands = []
    def fake_pip(command, **kwargs):
        commands.append(command)
        if "--dry-run" in command:
            Path(command[command.index("--report") + 1]).write_text(
                json.dumps({"install": [item]}), encoding="utf-8",
            )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    for code in ("dependency_too_recent", "dependency_provenance_unavailable"):
        commands.clear()
        def reject(plan, now):
            raise QuarantineRejected(code)
        monkeypatch.setattr(manager_module, "check_pip_report", reject)
        events = []
        with pytest.raises(PythonDependencyError, match="^" + code + "$"):
            with update_operation("dev_snapshot", callback=events.append):
                PythonDependencyManager(allow_index=True)._pip_install(("sample-pkg",), ())
        assert any(e["stage"] == "pip_admit" and e["status"] == "ERROR" for e in events)
        assert not any(e["stage"] == "pip_install" for e in events)
        assert events[-1]["outcome"] == "failed"
        assert len(commands) == 1 and "--dry-run" in commands[0]
    commands.clear()
    with pytest.raises(PythonDependencyError, match="dependency_provenance_unavailable"):
        PythonDependencyManager(allow_index=False)._pip_install(("sample-pkg",), ())
    assert commands == []


def test_pip_standard_constraints_choose_an_older_eligible_release(monkeypatch):
    fresh_item, _fresh = _item(version="2.0")
    old_item, _old = _item(version="1.0")
    calls = []
    def fake_pip(command, **kwargs):
        calls.append(command)
        if "--dry-run" in command:
            payload = old_item if "--constraint" in command else fresh_item
            if "--constraint" in command:
                constraints = Path(command[command.index("--constraint") + 1]).read_text()
                assert constraints == "sample-pkg<2.0\n"
            Path(command[command.index("--report") + 1]).write_text(
                json.dumps({"install": [payload]}), encoding="utf-8",
            )
        return SimpleNamespace(returncode=0)
    def checked(plan, now):
        version = plan["install"][0]["metadata"]["version"]
        if version == "2.0":
            raise QuarantineRejected(
                "dependency_too_recent", name="sample-pkg", version="2.0",
            )
        return (old_item["download_info"]["url"] + "#sha256=" + SHA,)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    monkeypatch.setattr(manager_module, "check_pip_report", checked)
    PythonDependencyManager(allow_index=True)._pip_install(("sample-pkg>=1",), ())
    assert len(calls) == 3
    assert "--constraint" not in calls[0]
    assert "--constraint" in calls[1]
    assert "--no-deps" in calls[2]
    assert old_item["download_info"]["url"] in calls[2][-1]


def test_pip_solver_conflict_after_constrained_retry_never_installs(monkeypatch):
    item, _registry = _item(version="2.0")
    calls = []
    def fake_pip(command, **kwargs):
        calls.append(command)
        if "--constraint" in command:
            return SimpleNamespace(returncode=1, stderr="SECRET PRIVATE INDEX URL")
        Path(command[command.index("--report") + 1]).write_text(
            json.dumps({"install": [item]}), encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    def too_recent(plan, now):
        raise QuarantineRejected(
            "dependency_too_recent", name="sample-pkg", version="2.0",
        )
    monkeypatch.setattr(manager_module, "check_pip_report", too_recent)
    with pytest.raises(PythonDependencyError, match="^dependency_not_eligible$"):
        PythonDependencyManager(allow_index=True)._pip_install(("sample-pkg==2.0",), ())
    assert len(calls) == 2 and all("--dry-run" in command for command in calls)


def test_no_candidate_to_change_skips_mutating_pip(monkeypatch):
    calls = []
    def fake_pip(command, **kwargs):
        calls.append(command)
        Path(command[command.index("--report") + 1]).write_text(
            json.dumps({"install": []}), encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    events = []
    with update_operation("dev_snapshot", callback=events.append):
        PythonDependencyManager(allow_index=True)._pip_install(("already-installed",), ())
    assert len(calls) == 1 and "--dry-run" in calls[0]
    assert not any(e["stage"] == "pip_install" for e in events)


def test_resolver_timeout_progress_is_closed_and_does_not_install(monkeypatch):
    calls = []
    secret = "https://private.invalid/?token=TIMEOUT"
    def blocked(command, **kwargs):
        calls.append(command)
        raise subprocess.TimeoutExpired([secret], kwargs["timeout"], output=secret, stderr=secret)
    monkeypatch.setattr(subprocess, "run", blocked)
    events = []
    with pytest.raises(subprocess.TimeoutExpired):
        with update_operation("dev_snapshot", callback=events.append):
            PythonDependencyManager(allow_index=True)._pip_install(("sample-pkg",), ())
    assert len(calls) == 1 and "--dry-run" in calls[0]
    assert [(e["stage"], e["status"], e.get("reason_code")) for e in events if e["stage"].startswith("pip_")] == [
        ("pip_resolve", "RUNNING", None), ("pip_resolve", "ERROR", "timeout"),
    ]
    assert events[-1]["outcome"] == "failed"
    assert secret not in repr(events)


@pytest.mark.parametrize("outcome", ["already_satisfied", "verified", "verification_failed"])
def test_postinstall_verification_reports_only_executed_work(monkeypatch, outcome):
    manager = PythonDependencyManager(allow_index=False)
    requirement = SimpleNamespace(name="sample-pkg", version=">=1")
    monkeypatch.setattr(manager, "requirements", lambda _manifests: (requirement,))
    monkeypatch.setattr(manager, "wheel_dirs", lambda _roots: ())
    monkeypatch.setattr(manager_module, "_running_in_venv", lambda: True)
    versions = {}
    monkeypatch.setattr(manager_module, "_installed_versions", lambda: dict(versions))
    secret = "https://private.invalid/?token=VERIFY"
    def check(_requirement):
        return SimpleNamespace(ok=outcome == "already_satisfied" or (bool(versions) and outcome == "verified"), message=secret)
    monkeypatch.setattr(manager_module, "check_system_requirement", check)
    calls = []
    def install(requested, wheels):
        calls.append("install")
        versions["sample-pkg"] = ("sample-pkg", "1.2.3")
    def restore(before, wheels):
        calls.append("restore")
        versions.clear()
        versions.update(before)
    monkeypatch.setattr(manager, "_pip_install", install)
    monkeypatch.setattr(manager, "_restore", restore)
    events = []
    if outcome == "verification_failed":
        with pytest.raises(PythonDependencyError):
            with update_operation("dev_snapshot", callback=events.append):
                manager.ensure(())
        assert calls == ["install", "restore"] and not versions
    else:
        with update_operation("dev_snapshot", callback=events.append):
            transaction = manager.ensure(())
        assert transaction.changed is (outcome == "verified")
        assert calls == (["install"] if outcome == "verified" else [])
    phases = [e["status"] for e in events if e["stage"] == "pip_verify"]
    assert phases == {"already_satisfied": [], "verified": ["RUNNING", "OK"],
                      "verification_failed": ["RUNNING", "ERROR"]}[outcome]
    assert secret not in repr(events)


def test_rollback_reinstalls_only_through_quarantine_gate(monkeypatch):
    """Even restoring a previously installed version is a new acquisition."""
    manager = PythonDependencyManager(allow_index=True)
    monkeypatch.setattr(manager_module, "_installed_versions", lambda: {
        "sample-pkg": ("sample-pkg", "2.0"),
    })
    requested = []
    monkeypatch.setattr(
        manager, "_pip_install",
        lambda requirements, wheels: requested.append((requirements, wheels)),
    )
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: pytest.fail("unattested rollback pip reached"),
    )
    manager._restore({"sample-pkg": ("sample-pkg", "1.0")}, ())
    assert requested == [(["sample-pkg==1.0"], ())]


def test_offline_rollback_does_not_use_unattested_wheelhouse(monkeypatch):
    manager = PythonDependencyManager(allow_index=False)
    monkeypatch.setattr(manager_module, "_installed_versions", lambda: {
        "sample-pkg": ("sample-pkg", "2.0"),
    })
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: pytest.fail("unsafe offline rollback reached pip"),
    )
    with pytest.raises(PythonDependencyError, match="dependency_provenance_unavailable"):
        manager._restore(
            {"sample-pkg": ("sample-pkg", "1.0")}, (Path("/unverified-wheelhouse"),),
        )


def test_rollback_uninstall_failure_does_not_echo_pip_stderr(monkeypatch):
    """Private index credentials must never appear in rollback diagnostics."""
    secret = "https://user:password@private.example.org/simple?token=SECRET"
    manager = PythonDependencyManager(allow_index=True)
    monkeypatch.setattr(manager_module, "_installed_versions", lambda: {
        "new-addon": ("new-addon", "3.4"),
    })
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stderr=secret, stdout=secret,
        ),
    )
    with pytest.raises(PythonDependencyError, match="^dependency_not_eligible$") as error:
        manager._restore({}, ())
    assert secret not in str(error.value)
    assert error.value.__cause__ is None


def test_rollback_quarantine_failure_preserves_added_installed_distributions(monkeypatch):
    """No purge before deciding whether changed versions can be recovered."""
    manager = PythonDependencyManager(allow_index=False)
    before = {"old-pkg": ("old-pkg", "1.0")}
    monkeypatch.setattr(manager_module, "_installed_versions", lambda: {
        "old-pkg": ("old-pkg", "2.0"),
        "new-addon": ("new-addon", "3.0"),
    })
    calls = []
    def reject(requirements, wheel_dirs):
        calls.append(("preflight", tuple(requirements)))
        raise PythonDependencyError("dependency_provenance_unavailable")
    monkeypatch.setattr(manager, "_pip_install", reject)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail(
        "rollback purged a distribution despite rejected wheel provenance",
    ))
    with pytest.raises(PythonDependencyError, match="^dependency_provenance_unavailable$"):
        manager._restore(before, ())
    assert calls == [("preflight", ("old-pkg==1.0",))]


def _approved_offline_release(tmp_path, monkeypatch):
    """An installed release's pre-attested wheelhouse; no live PyPI."""
    from cifereca.wheelhouse_quarantine import attest_wheelhouse
    prefix = tmp_path / ".venv"
    prefix.mkdir()
    trusted = tmp_path / "offline-wheels"
    trusted.mkdir()
    wheel = trusted / "sample_pkg-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"fixture approved wheel contents")
    registry = {
        "info": {"name": "sample-pkg", "version": "1.2.3"},
        "urls": [{
            "filename": wheel.name, "packagetype": "bdist_wheel",
            "url": "https://files.pythonhosted.org/packages/" + wheel.name,
            "digests": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()},
            "yanked": False, "upload_time_iso_8601": (
                NOW - timedelta(days=9)
            ).isoformat(),
        }],
    }
    attest_wheelhouse(trusted, now=NOW, read_release=lambda *_: registry)
    monkeypatch.setattr(manager_module.sys, "prefix", str(prefix))
    return trusted, wheel


def test_offline_plugin_install_resolves_and_installs_only_attested_file(
    tmp_path, monkeypatch,
):
    trusted, wheel = _approved_offline_release(tmp_path, monkeypatch)
    evil = tmp_path / "untrusted-plugin-wheelhouse"
    evil.mkdir()
    (evil / "other-1.0-py3-none-any.whl").write_bytes(b"NOT ATTESTED")
    commands = []
    def fake_pip(command, **kwargs):
        commands.append(command)
        if "--dry-run" in command:
            Path(command[command.index("--report") + 1]).write_text(
                json.dumps({"install": [{
                    "metadata": {"name": "sample-pkg", "version": "1.2.3"},
                    "download_info": {"url": wheel.as_uri()},
                }]}),
                encoding="utf-8",
            )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    events = []
    with update_operation("dev_snapshot", callback=events.append):
        PythonDependencyManager(allow_index=False)._pip_install(
            ("sample-pkg>=1",), (trusted, evil),
        )
    assert [(e["stage"], e["status"]) for e in events if e["stage"].startswith("pip_")] == [
        ("pip_wheelhouse", "RUNNING"), ("pip_wheelhouse", "OK"),
        ("pip_resolve", "RUNNING"), ("pip_resolve", "OK"),
        ("pip_admit", "RUNNING"), ("pip_admit", "OK"),
        ("pip_install", "RUNNING"), ("pip_install", "OK"),
    ]
    assert str(trusted) not in repr(events)
    assert len(commands) == 2
    assert "--no-index" in commands[0] and "--no-index" in commands[1]
    assert "--dry-run" in commands[0] and "--only-binary=:all:" in commands[0]
    assert "--no-deps" in commands[1] and "--no-cache-dir" in commands[1]
    assert str(evil) not in " ".join(commands[0] + commands[1])
    assert wheel.as_uri() + "#sha256=" + hashlib.sha256(wheel.read_bytes()).hexdigest() in commands[1]


@pytest.mark.parametrize("alteration", ["missing", "modified", "recent", "untrusted_only"])
def test_offline_plugin_refuses_unattested_or_recent_before_any_pip(
    tmp_path, monkeypatch, alteration,
):
    trusted, wheel = _approved_offline_release(tmp_path, monkeypatch)
    if alteration == "missing":
        (trusted / "wheelhouse-provenance.json").unlink()
    elif alteration == "modified":
        wheel.write_bytes(b"tampered artifact")
    elif alteration == "recent":
        manifest_path = trusted / "wheelhouse-provenance.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["wheels"][0]["uploaded_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat()
        manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: pytest.fail("pip executed without valid admission"),
    )
    wheel_dirs = (
        (tmp_path / "untrusted-wheels",) if alteration == "untrusted_only"
        else (trusted,)
    )
    with pytest.raises(PythonDependencyError):
        PythonDependencyManager(allow_index=False)._pip_install(
            ("sample-pkg>=1",), wheel_dirs,
        )


@pytest.mark.parametrize("suspicious", ["https", "other_local", "mismatched_version"])
def test_offline_plugin_denies_unattested_pip_report_before_mutation(
    tmp_path, monkeypatch, suspicious,
):
    trusted, wheel = _approved_offline_release(tmp_path, monkeypatch)
    calls = []
    def fake_pip(command, **kwargs):
        calls.append(command)
        if "--dry-run" not in command:
            pytest.fail("untrusted pip candidate reached mutating install")
        url = wheel.as_uri()
        version = "1.2.3"
        if suspicious == "https":
            url = "https://files.pythonhosted.org/packages/" + wheel.name
        elif suspicious == "other_local":
            url = (tmp_path / "unverified-1.0-py3-none-any.whl").as_uri()
        else:
            version = "2.0"
        Path(command[command.index("--report") + 1]).write_text(
            json.dumps({"install": [{
                "metadata": {"name": "sample-pkg", "version": version},
                "download_info": {"url": url},
            }]}),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    with pytest.raises(PythonDependencyError, match="dependency_"):
        PythonDependencyManager(allow_index=False)._pip_install(
            ("sample-pkg",), (trusted,),
        )
    assert len(calls) == 1


def test_offline_plugin_fully_satisfied_installed_dependencies_no_mutation(
    tmp_path, monkeypatch,
):
    trusted, _wheel = _approved_offline_release(tmp_path, monkeypatch)
    calls = []
    def fake_pip(command, **kwargs):
        calls.append(command)
        Path(command[command.index("--report") + 1]).write_text(
            json.dumps({"install": []}), encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_pip)
    PythonDependencyManager(allow_index=False)._pip_install(
        ("sample-pkg",), (trusted,),
    )
    assert len(calls) == 1 and "--dry-run" in calls[0]


def test_offline_plugin_wheel_changed_during_resolve_cannot_repin_new_bytes(
    tmp_path, monkeypatch,
):
    trusted, wheel = _approved_offline_release(tmp_path, monkeypatch)
    calls = []
    def race(command, **kwargs):
        calls.append(command)
        assert "--dry-run" in command, "modified wheel reached pip install"
        Path(command[command.index("--report") + 1]).write_text(
            json.dumps({"install": [{
                "metadata": {"name": "sample-pkg", "version": "1.2.3"},
                "download_info": {"url": wheel.as_uri()},
            }]}), encoding="utf-8",
        )
        wheel.write_bytes(b"attacker modified the file after initial verification")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", race)
    with pytest.raises(PythonDependencyError, match="dependency_provenance_unavailable"):
        PythonDependencyManager(allow_index=False)._pip_install(
            ("sample-pkg",), (trusted,),
        )
    assert len(calls) == 1


def test_real_pip_installs_attested_optional_wheel_in_fresh_offline_venv(tmp_path):
    """Cold local-vendor install without PyPI, with a real pip and child venv."""
    from cifereca.wheelhouse_quarantine import attest_wheelhouse
    root = tmp_path / "release"
    wheels = root / "offline-wheels"
    wheels.mkdir(parents=True)
    wheel = wheels / "sample_pkg-1.2.3-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("sample_pkg/__init__.py", "VALUE = 123\n")
        archive.writestr(
            "sample_pkg-1.2.3.dist-info/METADATA",
            "Metadata-Version: 2.1\nName: sample-pkg\nVersion: 1.2.3\n",
        )
        archive.writestr(
            "sample_pkg-1.2.3.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: cifereca-test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(
            "sample_pkg-1.2.3.dist-info/RECORD",
            "sample_pkg/__init__.py,,\n"
            "sample_pkg-1.2.3.dist-info/METADATA,,\n"
            "sample_pkg-1.2.3.dist-info/WHEEL,,\n"
            "sample_pkg-1.2.3.dist-info/RECORD,,\n",
        )
    registry = {
        "info": {"name": "sample-pkg", "version": "1.2.3"},
        "urls": [{
            "filename": wheel.name, "packagetype": "bdist_wheel",
            "url": "https://files.pythonhosted.org/packages/" + wheel.name,
            "digests": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()},
            "yanked": False,
            "upload_time_iso_8601": (NOW - timedelta(days=9)).isoformat(),
        }],
    }
    attest_wheelhouse(wheels, now=NOW, read_release=lambda *_: registry)
    venv = root / ".venv"
    make_venv = subprocess.run(
        [sys.executable, "-m", "venv", "--system-site-packages", str(venv)],
        check=False, capture_output=True, text=True, timeout=90,
    )
    assert make_venv.returncode == 0
    py = venv / "bin" / "python"
    source = Path(__file__).resolve().parents[1] / "src"
    env = dict(os.environ, PYTHONPATH=str(source), PIP_NO_INDEX="1",
               PIP_DISABLE_PIP_VERSION_CHECK="1")
    command = [
        str(py), "-c",
        "from pathlib import Path; "
        "from cifereca.plugins.python_dependencies import PythonDependencyManager; "
        "PythonDependencyManager(allow_index=False)._pip_install("
        "('sample-pkg==1.2.3',), (Path(" + repr(str(wheels)) + "),)); "
        "from sample_pkg import VALUE; assert VALUE == 123",
    ]
    completed = subprocess.run(
        command, env=env, capture_output=True, text=True,
        check=False, timeout=150,
    )
    assert completed.returncode == 0, (
        completed.stdout[-1600:] + completed.stderr[-1600:]
    )
