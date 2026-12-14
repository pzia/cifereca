#!/usr/bin/env python3
"""P0 #8724: independent authenticated bootstrap for inspection and recovery.

Authenticate this script itself before execution. Default modes use only a
private fixture. Explicit recovery modes select existing target directories;
mutation requires a canonical parent acknowledgement or an existing child.
All installation and receipt work delegates to the canonical Updater.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

IDENTITY = (r"^https://github\.com/pzia/cifereca/\.github/workflows/release\.yml@"
            r"(refs/heads/main|refs/tags/v[0-9][A-Za-z0-9.+_-]{0,79})$")
ISSUER = "https://token.actions.githubusercontent.com"
REPO = "pzia/cifereca"
CORE_NAME = re.compile(r"cifereca-[A-Za-z0-9.!+_-]+-py3-none-any\.whl\Z")
MAX_ARCHIVE = 1040 * 1024 * 1024
MAX_WHEEL = 128 * 1024 * 1024
MAX_BUNDLE = 1024 * 1024


class BootstrapError(RuntimeError):
    pass


def _copy(source: Path, destination: Path, limit: int) -> None:
    """Use exactly the private bytes that will be authenticated and consumed."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as src:
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise BootstrapError("artifact_not_regular")
            with destination.open("xb") as out:
                total = 0
                while chunk := src.read(1024 * 1024):
                    total += len(chunk)
                    if total > limit:
                        raise BootstrapError("artifact_too_large")
                    out.write(chunk)
                if total == 0:
                    raise BootstrapError("artifact_empty")
    except OSError:
        raise BootstrapError("artifact_snapshot_failed") from None


def _run(command: list[str], cwd: Path, env: dict[str, str], timeout: int,
         error: str) -> str:
    try:
        result = subprocess.run(command, cwd=cwd, env=env, text=True,
                                capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise BootstrapError(error) from None
    if result.returncode:
        raise BootstrapError(error)
    return result.stdout


def _verify(cosign: str, artifact: Path, bundle: Path, cwd: Path,
            env: dict[str, str]) -> None:
    _run([cosign, "verify-blob", str(artifact), "--bundle", str(bundle),
          "--certificate-identity-regexp", IDENTITY,
          "--certificate-oidc-issuer", ISSUER,
          "--certificate-github-workflow-repository", REPO],
         cwd, env, 120, "official_signature_failed")


def _fixture_environment(scratch: Path) -> dict[str, str]:
    # Never point the inspection/staging child at live user data, pip caches,
    # Python import overrides or inherited updater lock descriptors.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "PIP_", "CIFERECA_", "XDG_", "LD_", "DYLD_"))
           and k not in {"VIRTUAL_ENV", "CONDA_PREFIX", "HOME", "TMPDIR", "TEMP", "TMP", "BASH_ENV", "ENV"}}
    for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                      ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run"),
                      ("TMPDIR", "tmp"), ("CIFERECA_INSTALL_ROOT", "runtime"),
                      ("CIFERECA_BIN_DIR", "bin")):
        path = scratch / name
        env[key] = str(path)
        if key not in {"CIFERECA_INSTALL_ROOT", "CIFERECA_BIN_DIR"}:
            path.mkdir(mode=0o700)
    # Cosign and OS tools must be selected independently of the broken current.
    env["PATH"] = os.defpath
    return env


# This child only runs after the first-party wheel and archive have both been
# authenticated. No alternate extraction, wheel admission or updater engine.
_CHILD = r'''
import json, sys
from importlib.resources import files
from pathlib import Path
from cifereca import updater
archive, bundle, scratch = map(Path, sys.argv[1:4])
version = json.loads(sys.argv[4])
if list(sys.version_info[:3]) != version:
    raise SystemExit("bootstrap_python_mismatch")
identity = json.loads(files("cifereca").joinpath("_build_identity.json").read_text())
if identity.get("origin") != "git_clean_checkout":
    raise SystemExit("bootstrap_identity_invalid")
result = updater.install_archive(archive, signature=bundle, require_official=True,
                                 python=sys.executable, dry_run=True)
if (not result.get("ok") or not result.get("dry_run")
        or result.get("provenance", {}).get("verification") != "official_sigstore"
        or identity.get("commit_sha") != result["provenance"].get("commit")
        or identity.get("build_version") != result.get("version")):
    raise SystemExit("bootstrap_archive_identity_mismatch")
receipt = {"ok": True, "mode": "inspect", "commit": identity["commit_sha"],
           "version": identity["build_version"], "python_version": version,
           "activated": False, "native_staging": False}
if sys.argv[5] == "stage":
    source = updater._extract_release(archive, scratch / "source")
    release = scratch / "candidate"
    updater._copy_source(source, release)
    updater._create_venv(release, sys.executable)
    smoke = updater._smoke(release)
    if smoke.get("core_ready") is not True or smoke.get("desktop_ready") is not True:
        raise SystemExit("bootstrap_native_smoke_failed")
    update_help = updater._run_bounded_process([
        str(release / ".venv/bin/cifereca-update"), "--help"
    ], text=True, capture_output=True, timeout=30, check=False)
    if update_help.returncode:
        raise SystemExit("bootstrap_updater_entrypoint_failed")
    native = updater._run_bounded_process([
        str(release / ".venv/bin/python"), "-I", "-c",
        "import sys,json,apsw,cryptography,gi;"
        "gi.require_version('Gtk','4.0');gi.require_version('Adw','1');"
        "from gi.repository import Gtk,Adw;"
        "print(json.dumps({'python':list(sys.version_info[:3]),"
        "'apsw':apsw.apswversion(),'sqlite':apsw.sqlitelibversion(),"
        "'cryptography':cryptography.__version__,'gtk':Gtk.get_major_version()}))"
    ], text=True, capture_output=True, timeout=30, check=False)
    if native.returncode:
        raise SystemExit("bootstrap_native_imports_failed")
    info = json.loads(native.stdout)
    if info.get("python") != version or info.get("gtk") != 4:
        raise SystemExit("bootstrap_native_identity_mismatch")
    plugin_dir = scratch / "plugin-snapshot"
    plugin_dir.mkdir()
    snapshot = updater._build_release_plugin_snapshot(release, plugin_dir)
    if snapshot is None:
        raise SystemExit("bootstrap_plugin_snapshot_missing")
    receipt.update(mode="stage_fixture", native_staging=True, native=info,
                   plugin_snapshot_present=True)
print(json.dumps(receipt))
'''


# Recovery authority remains with the signed Updater wheel. The target ZIP
# may be a different signed build. The canonical plan binds both exact commit
# and archive digest, while preserving the installed package store.
_RECOVERY_CHILD = r'''
import json, sys, re
from importlib.resources import files
from pathlib import Path
from cifereca import updater
archive, bundle, base_python = map(Path, sys.argv[1:4])
version = json.loads(sys.argv[4])
mode, identifier, acknowledge, target_commit = sys.argv[5:9]
if list(sys.version_info[:3]) != version:
    raise SystemExit("bootstrap_python_mismatch")
identity = json.loads(files("cifereca").joinpath("_build_identity.json").read_text())
if (identity.get("origin") != "git_clean_checkout" or
        not re.fullmatch(r"[a-f0-9]{40}", str(identity.get("commit_sha", "")))):
    raise SystemExit("bootstrap_identity_invalid")
inspection = updater.install_archive(archive, signature=bundle, require_official=True,
                                     python=str(base_python), dry_run=True)
if (inspection.get("ok") is not True or inspection.get("dry_run") is not True
        or inspection.get("provenance", {}).get("verification") != "official_sigstore"
        or inspection["provenance"].get("commit") != target_commit
        or not re.fullmatch(r"[a-f0-9]{64}", str(inspection["provenance"].get("sha256", "")))):
    raise SystemExit("bootstrap_target_identity_mismatch")
if mode == "plan":
    from cifereca.updater_runtime_reconstruction import runtime_reconstruction_plan
    result = runtime_reconstruction_plan(updater.install_root(), identifier,
        target_commit=target_commit, target_sha256=inspection['provenance']['sha256'])
    if result.get("read_only") is not True or result.get("activation_authorized") is not False:
        raise SystemExit("bootstrap_plan_receipt_invalid")
elif mode == "install":
    reconstruction = (identifier, acknowledge)
    if identifier != 'direct':
        reconstruction += (target_commit, inspection['provenance']['sha256'])
    result = updater.install_archive(archive, signature=bundle, require_official=True,
                                     python=str(base_python), reconstruction=reconstruction)
    if (result.get("dry_run") is not False or result.get("core_ready") is not True
            or result.get("desktop_ready") is not True
            or result.get("plugins", {}).get("store_preserved") is not True
            or result.get("cleanup", {}).get("removed") != 0
            or not isinstance(result.get("reconstruction"), dict)):
        raise SystemExit("bootstrap_recovery_receipt_invalid")
elif mode == "resume":
    result = updater.resume_runtime_reconstruction(identifier, expected_commit=target_commit,
        expected_sha256=inspection['provenance']['sha256'])
    if result.get("state") != "runtime_reconstructed":
        raise SystemExit("bootstrap_resume_receipt_invalid")
else:
    raise SystemExit("bootstrap_recovery_mode_invalid")
if result.get("ok") is not True:
    raise SystemExit("bootstrap_recovery_failed")
print(json.dumps({"ok": True, "mode": "recovery_"+mode, "bootstrap_commit": identity["commit_sha"],
                  "target_commit": target_commit, "python_version": version, "result": result}))
'''


def _recovery_environment(*, recovery_mode: str | None, recovery_id: str | None,
                          acknowledgement: str | None, target_commit: str | None,
                          target_root: Path | None, target_data_home: Path | None,
                          target_config_home: Path | None, target_bin_dir: Path | None,
                          stage_fixture: bool) -> dict[str, str] | None:
    targets = {"CIFERECA_INSTALL_ROOT": target_root, "XDG_DATA_HOME": target_data_home,
               "XDG_CONFIG_HOME": target_config_home, "CIFERECA_BIN_DIR": target_bin_dir}
    if recovery_mode is None:
        if any(value is not None for value in (recovery_id, acknowledgement, target_commit, *targets.values())):
            raise BootstrapError("recovery_mode_required")
        return None
    if (stage_fixture or recovery_mode not in {"plan", "install", "resume"}
            or type(recovery_id) is not str or not (re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8,24}", recovery_id)
                or (recovery_id == 'direct' and recovery_mode in {'plan', 'install'}))
            or type(target_commit) is not str or not re.fullmatch(r"[a-f0-9]{40}", target_commit)
            or (recovery_mode == "install" and (type(acknowledgement) is not str
                 or not re.fullmatch(r"[a-f0-9]{64}", acknowledgement)))
            or (recovery_mode != "install" and acknowledgement is not None)):
        raise BootstrapError("recovery_arguments_invalid")
    result = {}
    for key, path in targets.items():
        if (not isinstance(path, Path) or not path.is_absolute() or path.is_symlink()
                or not path.is_dir() or path.resolve(strict=True) != path):
            raise BootstrapError("explicit_recovery_target_required")
        result[key] = str(path)
    if len(set(result.values())) != len(result):
        raise BootstrapError("recovery_target_alias")
    return result


def bootstrap(*, python: Path, cosign: Path, wheel: Path, wheel_bundle: Path,
              archive: Path, archive_bundle: Path, stage_fixture: bool = False,
              recovery_mode: str | None = None, recovery_id: str | None = None,
              acknowledgement: str | None = None, target_commit: str | None = None,
              target_root: Path | None = None, target_data_home: Path | None = None,
              target_config_home: Path | None = None, target_bin_dir: Path | None = None) -> dict:
    target_env = _recovery_environment(recovery_mode=recovery_mode, recovery_id=recovery_id,
        acknowledgement=acknowledgement, target_commit=target_commit, target_root=target_root,
        target_data_home=target_data_home, target_config_home=target_config_home,
        target_bin_dir=target_bin_dir, stage_fixture=stage_fixture)
    if not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK):
        raise BootstrapError("explicit_python_required")
    if CORE_NAME.fullmatch(wheel.name) is None:
        raise BootstrapError("invalid_core_wheel_filename")
    if not archive.name.endswith(".zip"):
        raise BootstrapError("invalid_archive_filename")
    # The caller selects a trusted, independently installed Cosign executable.
    if (not cosign.is_absolute() or cosign.name != "cosign"
            or not cosign.is_file() or not os.access(cosign, os.X_OK)):
        raise BootstrapError("explicit_cosign_required")
    cosign = cosign.resolve(strict=True)
    if cosign.name != "cosign":
        raise BootstrapError("explicit_cosign_required")
    with tempfile.TemporaryDirectory(prefix="cifereca-recovery-fixture-") as temp:
        scratch = Path(temp)
        env = _fixture_environment(scratch)
        # The canonical verifier also resolves cosign by name; bind it to the
        # same trusted executable rather than inheriting the caller PATH.
        env["PATH"] = str(cosign.parent) + os.pathsep + os.defpath
        version_json = _run([str(python), "-I", "-c",
                            "import json,sys; print(json.dumps({'version':list(sys.version_info[:3]),"
                            "'base':sys.prefix==sys.base_prefix}))"],
                           scratch, env, 15, "explicit_python_unavailable")
        try:
            evidence = json.loads(version_json)
            version = evidence["version"]
            if (evidence["base"] is not True or type(version) is not list
                    or len(version) != 3 or any(type(v) is not int for v in version)
                    or not (3, 11) <= tuple(version[:2]) <= (3, 14)):
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise BootstrapError("explicit_python_incompatible") from None
        w, wb = scratch / wheel.name, scratch / "wheel.sigstore.json"
        z, zb = scratch / "release.zip", scratch / "release.sigstore.json"
        for source, target, limit in ((wheel, w, MAX_WHEEL), (wheel_bundle, wb, MAX_BUNDLE),
                                      (archive, z, MAX_ARCHIVE), (archive_bundle, zb, MAX_BUNDLE)):
            _copy(source, target, limit)
        # Both authentic artifacts before installing or importing ANY Core.
        _verify(str(cosign), w, wb, scratch, env)
        _verify(str(cosign), z, zb, scratch, env)
        venv = scratch / "bootstrap"
        _run([str(python), "-I", "-m", "venv", "--system-site-packages", str(venv)],
             scratch, env, 300, "bootstrap_venv_failed")
        py = venv / "bin/python"
        # Only the signed first-party wheel, no dependency resolver until the
        # canonical admission gate. OS Python modules are prerequisites.
        _run([str(py), "-I", "-m", "pip", "--isolated", "install", "--no-index",
              "--no-deps", "--ignore-installed", "--disable-pip-version-check", str(w)],
             scratch, env, 300, "bootstrap_core_wheel_failed")
        if target_env is None:
            output = _run([str(py), "-I", "-c", _CHILD, str(z), str(zb), str(scratch),
                           json.dumps(version), "stage" if stage_fixture else "inspect"],
                          scratch, env, 4800, "canonical_updater_fixture_failed")
        else:
            # Both signatures and the first-party wheel were verified before
            # exposing the explicit target. Never inherit live updater locks,
            # interpreter settings or implicit paths from the environment.
            output = _run([str(py), "-I", "-c", _RECOVERY_CHILD, str(z), str(zb), str(python),
                           json.dumps(version), recovery_mode, recovery_id, acknowledgement or "",
                           target_commit], scratch, dict(env, **target_env), 4800,
                          "canonical_updater_recovery_failed")
        try:
            receipt = json.loads(output)
            if type(receipt) is not dict or receipt.get("ok") is not True:
                raise ValueError()
            if target_env is None and receipt.get("activated") is not False:
                raise ValueError()
            if target_env is not None and (receipt.get("mode") != "recovery_" + recovery_mode
                    or receipt.get("target_commit") != target_commit or type(receipt.get("result")) is not dict):
                raise ValueError()
        except (ValueError, TypeError):
            raise BootstrapError("invalid_bootstrap_receipt") from None
        return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("python", "cosign", "wheel", "wheel-bundle", "archive", "archive-bundle"):
        parser.add_argument("--" + arg, required=True, type=Path)
    parser.add_argument("--stage-fixture", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--recovery-plan", metavar="PARENT_ID")
    modes.add_argument("--recovery-parent", metavar="PARENT_ID")
    modes.add_argument("--recovery-resume", metavar="CHILD_ID")
    parser.add_argument("--acknowledge", dest="acknowledgement", metavar="SHA256")
    parser.add_argument("--target-commit")
    for option in ("root", "data-home", "config-home", "bin-dir"):
        parser.add_argument("--target-" + option, type=Path)
    values = vars(parser.parse_args(argv))
    for option, mode in (("recovery_plan", "plan"), ("recovery_parent", "install"), ("recovery_resume", "resume")):
        identifier = values.pop(option)
        if identifier is not None:
            values.update(recovery_mode=mode, recovery_id=identifier)
    try:
        print(json.dumps(bootstrap(**values), sort_keys=True))
    except BootstrapError as exc:
        print(json.dumps({"ok": False, "reason": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
