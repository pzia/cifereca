#!/usr/bin/env python3
"""Native #8724 witness, using real 3.12 and 3.14 ABIs in isolated fixtures.

Default mode qualifies source staging only. An explicit authorized artifact
set activates the signed direct reconstruction path, with canonical admission
and independent bootstrap. Neither mode performs a real OS upgrade or touches
production data. Never present staging-only as a signed transaction receipt.
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sqlite3
import sys

from cifereca import updater as u


def require(condition: bool, code: str) -> None:
    if not condition:
        raise AssertionError(code)


def run(command: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)


def probe(python: Path, minor: int, desktop: bool) -> dict:
    code = """
import sys,json,apsw,cryptography,sqlite3
from cryptography.hazmat.primitives import hashes
h=hashes.Hash(hashes.SHA256());h.update(b'fixture');assert len(h.finalize())==32
assert apsw.Connection(':memory:').execute('select 42').fetchone()==(42,)
info={'python':list(sys.version_info[:3]),'apsw':apsw.apswversion(),
      'apsw_sqlite':apsw.sqlitelibversion(),'stdlib_sqlite':sqlite3.sqlite_version,
      'cryptography':cryptography.__version__}
if sys.argv[1]=='desktop':
    import gi
    gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
    from gi.repository import Gtk,Adw
    Gtk.init();Adw.init()
    window=Gtk.Window();window.destroy()
    info.update(gtk=Gtk.get_major_version(),adwaita=Adw.get_major_version())
print(json.dumps(info))
"""
    result = run([str(python), "-I", "-B", "-c", code, "desktop" if desktop else "headless"])
    require(result.returncode == 0, f"native_import_failed_py3{minor}")
    info = json.loads(result.stdout)
    require(info["python"][:2] == [3, minor], "wrong_python_abi")
    if desktop:
        require(info["gtk"] == 4 and info["adwaita"] == 1, "wrong_desktop_abi")
    return info


def stage(source: Path, release: Path, python: Path, minor: int, desktop: bool) -> dict:
    u._copy_source(source, release)
    u._create_venv(release, str(python))
    result = u._smoke(release)
    require(result.get("core_ready") is True, "core_smoke_failed")
    if desktop:
        require(result.get("desktop_ready") is True, "desktop_import_failed")
    return probe(release / ".venv/bin/python", minor, desktop)


def wrappers(bin_dir: Path, minor: int) -> None:
    for name in (*u.PUBLIC_COMMANDS, u.PYTHON_COMMAND):
        if name == u.PYTHON_COMMAND:
            args = ["-I", "-c", "import sys; print(sys.version_info.minor)"]
        elif name == "cifereca-update":
            args = ["--help"]
        else:
            args = ["--version"]
        result = run([str(bin_dir / name), *args])
        require(result.returncode == 0, "launcher_baseline_failed:" + name)
        if name == u.PYTHON_COMMAND:
            require(result.stdout.strip() == str(minor), "launcher_python_abi_mismatch")


def signed_recovery(args, fixture: Path, markers: dict, db: Path, db_bytes: bytes) -> dict:
    """Real canonical install -> broken ABI -> signed independent bootstrap.

    This is deliberately separate from the source-only staging receipt. No
    substitute signatures, no mocked native resolver, no synthetic provenance.
    Only runner-local fixture data are accessed; artifact producer is external.
    """
    from cifereca.updater_reconstruction_install import _package_inventory
    from cifereca.updater_runtime_reconstruction import validate_terminal_parent
    require(re.fullmatch(r'[0-9a-f]{40}', args.target_commit or '') is not None, 'exact_target_commit_required')
    artifacts = args.signed_artifacts.resolve(strict=True)
    manifest_path = artifacts / 'qualification.json'
    require(manifest_path.is_file() and not manifest_path.is_symlink() and manifest_path.stat().st_size <= 16384,
            'signed_fixture_manifest_missing')
    manifest = json.loads(manifest_path.read_text())
    fields = {'schema', 'old_commit', 'old_archive', 'old_bundle', 'archive', 'archive_bundle', 'wheel', 'wheel_bundle'}
    require(type(manifest) is dict and set(manifest) == fields and manifest['schema'] == 1,
            'signed_fixture_manifest_invalid')
    old_commit = manifest['old_commit']
    require(type(old_commit) is str and re.fullmatch(r'[0-9a-f]{40}', old_commit) is not None
            and old_commit != args.target_commit, 'distinct_historical_commit_required')
    paths = {}
    for key in ('old_archive', 'old_bundle', 'archive', 'archive_bundle', 'wheel', 'wheel_bundle'):
        name = manifest[key]
        require(type(name) is str and name == Path(name).name and name not in {'.', '..'}, 'signed_fixture_path_invalid')
        path = artifacts / name
        require(path.is_file() and not path.is_symlink(), 'signed_fixture_file_missing')
        paths[key] = path
    require(len(set(paths.values())) == 6, 'signed_fixture_file_alias')
    require(args.cosign is not None and args.cosign.is_absolute(), 'cosign_required')
    os.environ['PATH'] = str(args.cosign.parent) + os.pathsep + os.defpath
    os.environ['CIFERECA_PLUGIN_DEPS_OFFLINE'] = '1'
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    root, bindir = u.install_root(), u.bin_dir()
    # Normal baseline installation into an empty fixture. Its standard policy
    # has no old generations to collect. The actual recovery never calls GC.
    inspection = u.install_archive(paths['old_archive'], signature=paths['old_bundle'],
        require_official=True, python=str(args.python312.resolve()), dry_run=True)
    require(inspection['provenance']['commit'] == old_commit, 'historical_signed_commit_mismatch')
    old_result = u.install_archive(paths['old_archive'], signature=paths['old_bundle'],
        require_official=True, python=str(args.python312.resolve()),
        expected_sha256=inspection['provenance']['sha256'])
    require(old_result.get('ok') is True, 'historical_install_failed')
    old = u._symlink_target(root/'current')
    require(old is not None, 'historical_install_missing')
    old_native = probe(old/'.venv/bin/python', 12, False)
    wrappers(bindir, 12)
    inventory = _package_inventory(u._plugin_packages_root())
    require(bool(inventory) and any(row.get('active') for row in inventory.values()), 'native_active_plugins_missing')
    # Record the baseline after legitimate installation; retain every original
    # transaction byte as well as the actual managed package/profile bytes.
    historic_journals = {p: p.read_bytes() for p in (root/'transactions').glob('*/transaction.json')}
    require(bool(historic_journals), 'historical_transaction_missing')
    require(all(p.read_bytes() == value for p, value in markers.items()) and db.read_bytes() == db_bytes,
            'baseline_persistent_fixture_changed')
    python_link = old/'.venv/bin/python'
    require(python_link.is_symlink(), 'historical_python_not_symlink')
    historical = old/'.venv/bin/historical-python312'
    historical.symlink_to(python_link.resolve(strict=True))
    python_link.unlink(); python_link.symlink_to(historical.name); historical.unlink()
    for name in (*u.PUBLIC_COMMANDS, u.PYTHON_COMMAND):
        result = run([str(bindir/name), '--version'])
        require(result.returncode == 127 and 'active interpreter unavailable' in result.stderr,
                'broken_launcher_not_diagnosed:'+name)
    spec = importlib.util.spec_from_file_location('recovery_bootstrap', Path(__file__).with_name('recovery-bootstrap.py'))
    bootstrap = importlib.util.module_from_spec(spec); spec.loader.exec_module(bootstrap)
    options = dict(python=args.python314.resolve(), cosign=args.cosign, wheel=paths['wheel'],
        wheel_bundle=paths['wheel_bundle'], archive=paths['archive'], archive_bundle=paths['archive_bundle'],
        target_commit=args.target_commit, target_root=root, target_bin_dir=bindir,
        target_data_home=fixture/'data', target_config_home=fixture/'config')
    planned = bootstrap.bootstrap(**options, recovery_mode='plan', recovery_id='direct')
    require(planned['bootstrap_commit'] == args.target_commit, 'bootstrap_not_exact_candidate')
    require(planned['result'].get('existing_intent') is None, 'unexpected_recovery_intent')
    require(planned['result']['activation_authorized'] is False, 'plan_not_read_only')
    # Genuine signed target with intentionally incorrect operator receipt.
    try:
        bootstrap.bootstrap(**options, recovery_mode='install', recovery_id='direct', acknowledgement='0'*64)
    except bootstrap.BootstrapError:
        pass
    else:
        raise AssertionError('wrong_acknowledgement_accepted')
    require(u._symlink_target(root/'current') == old and all(p.read_bytes()==raw for p, raw in historic_journals.items()),
            'rejected_recovery_mutated_history')
    accepted = bootstrap.bootstrap(**options, recovery_mode='install', recovery_id='direct',
        acknowledgement=planned['result']['acknowledgement_sha256'])
    receipt = accepted['result']['reconstruction']
    child_id = receipt['child_id']
    new = u._symlink_target(root/'current')
    require(new is not None and new != old and u._symlink_target(root/'previous') == old, 'new_generation_not_published')
    require(u._core_identity(new)['commit'] == args.target_commit, 'target_commit_mismatch')
    child = u._read_transaction(root/'transactions'/child_id)
    parent_id = child['runtime_reconstruction']['parent_id']
    require(validate_terminal_parent(root, parent_id) == child_id, 'parent_child_receipt_invalid')
    repeated = bootstrap.bootstrap(**options, recovery_mode='resume', recovery_id=child_id)
    require(repeated['result']['state'] == 'runtime_reconstructed', 'native_resume_failed')
    new_native = probe(new/'.venv/bin/python', 14, True)
    wrappers(bindir, 14)
    require(_package_inventory(u._plugin_packages_root()) == inventory, 'native_plugin_store_changed')
    require(not python_link.exists() and old.is_dir(), 'historical_generation_changed')
    require(all(p.read_bytes() == value for p, value in markers.items()) and db.read_bytes() == db_bytes,
            'persistent_fixture_changed')
    require(all(p.read_bytes() == raw for p, raw in historic_journals.items()), 'historical_journal_changed')
    require(accepted['result']['cleanup']['removed'] == 0, 'recovery_gc_reported')
    return {'schema': 'cifereca.8724.native-signed-recovery/1', 'ok': True,
            'os': 'ubuntu-26.04', 'old': old_native, 'new': new_native,
            'old_commit': old_commit, 'target_commit': args.target_commit,
            'diagnosed_launchers': 4, 'active_packages_preserved': True,
            'persistent_fixture_unchanged': True, 'historical_journals_preserved': True,
            'wrong_ack_refused': True, 'idempotent_resume': True, 'activated_fixture': True,
            'migration_os_upgrade': False, 'transaction_recovery': True,
            'official_signature_verified': True, 'gtk_window_probe': True,
            'full_gui_e2e': False, 'interruption_injection': False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-source", type=Path, required=True)
    parser.add_argument("--new-source", type=Path, required=True)
    parser.add_argument("--python312", type=Path, required=True)
    parser.add_argument("--python314", type=Path, required=True)
    parser.add_argument('--signed-artifacts', type=Path, help='Authorized, actually signed fixture artifact directory')
    parser.add_argument('--target-commit')
    parser.add_argument('--cosign', type=Path)
    args = parser.parse_args()
    if args.signed_artifacts is None and (args.target_commit is not None or args.cosign is not None):
        parser.error('signed artifact directory required')
    require(sys.platform == "linux", "not_linux")
    os_release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    require(os_release.get("ID", "").strip('"') == "ubuntu" and
            os_release.get("VERSION_ID", "").strip('"') == "26.04", "wrong_target_os")
    with tempfile.TemporaryDirectory(prefix="cifereca-8724-native-") as temporary:
        fixture = Path(temporary)
        for key in tuple(os.environ):
            if key.startswith(("CIFERECA_", "XDG_", "PYTHON", "PIP_")):
                os.environ.pop(key)
        for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                          ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                          ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run"),
                          ("CIFERECA_INSTALL_ROOT", "runtime"), ("CIFERECA_BIN_DIR", "bin")):
            path = fixture / name
            path.mkdir(mode=0o700)
            os.environ[key] = str(path)
        root, bindir = u.install_root(), u.bin_dir()
        releases = root / "releases"
        releases.mkdir()
        old, new = releases / "native-312", releases / "native-314"
        markers = {fixture / "config/profile-fixture": b"profile fixture",
                   fixture / "config/credentials-fixture": b"not a real credential",
                   fixture / "data/book-fixture": b"synthetic book",
                   fixture / "state/history-fixture": b"history fixture"}
        for path, content in markers.items():
            path.write_bytes(content)
        db = fixture / "data/library-fixture.sqlite3"
        with sqlite3.connect(db) as connection:
            connection.execute("create table fixture(value text)")
            connection.execute("insert into fixture values ('keep')")
        db_bytes = db.read_bytes()
        if args.signed_artifacts is not None:
            print(json.dumps(signed_recovery(args, fixture, markers, db, db_bytes), sort_keys=True))
            return 0
        old_native = stage(args.old_source.resolve(), old, args.python312.resolve(), 12, False)
        # Construct the disappearing-interpreter fixture without touching the
        # system interpreter or the user installation. The venv and ABI are real.
        python_link = old / ".venv/bin/python"
        require(python_link.is_symlink(), "historical_python_not_symlink")
        historical = old / ".venv/bin/historical-python312"
        historical.symlink_to(python_link.resolve(strict=True))
        python_link.unlink()
        python_link.symlink_to(historical.name)
        u._replace_symlink(root / "current", old)
        u._write_launchers(root)
        wrappers(bindir, 12)
        historical.unlink()
        for name in (*u.PUBLIC_COMMANDS, u.PYTHON_COMMAND):
            result = run([str(bindir / name), "--version"])
            require(result.returncode == 127 and "active interpreter unavailable" in result.stderr,
                    "broken_launcher_not_diagnosed:" + name)
        # Real target runtime is staged, but is deliberately not activated.
        new_native = stage(args.new_source.resolve(), new, args.python314.resolve(), 14, True)
        plugin_dir = fixture / "plugin-snapshot"
        plugin_dir.mkdir()
        snapshot = u._build_release_plugin_snapshot(new, plugin_dir)
        require(snapshot is not None and snapshot.is_file(), "plugin_snapshot_missing")
        require(u._symlink_target(root / "current") == old, "staging_changed_current")
        require(not python_link.exists(), "historical_interpreter_was_repaired")
        require(all(p.read_bytes() == v for p, v in markers.items()) and db.read_bytes() == db_bytes,
                "persistent_fixture_changed")
        print(json.dumps({"schema": "cifereca.8724.native-staging/1", "ok": True,
                          "os": "ubuntu-26.04", "old": old_native, "new": new_native,
                          "diagnosed_launchers": 4, "plugin_snapshot_built": True,
                          "persistent_fixture_unchanged": True, "activated": False,
                          "migration_os_upgrade": False, "transaction_recovery": False,
                          "official_signature_verified": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
