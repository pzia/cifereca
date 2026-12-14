"""#8724: target-bound runtime reconstruction, no live plugin writes.

Only the canonical signed ZIP path may enter this internal operation. A new
runtime is built and its existing active packages are admitted in a private,
offline sandbox. The live package store is never replaced, even on failure.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

from . import updater as u
from . import updater_runtime_reconstruction as r

_QUALIFICATION = {"core": "passed", "desktop": "passed", "plugins": "passed", "preactivation": "passed"}
_STAGE_SCHEMA = "cifereca.reconstruction-stage/1"


def _package_inventory(root: Path) -> dict:
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise u.UpdateError("recovery_package_store_unsafe")
    if not root.exists():
        return {}
    result = {}
    for path in sorted(root.iterdir()):
        if path.is_symlink() or not path.is_dir():
            raise u.UpdateError("recovery_package_store_unsafe")
        key = u._safe_package_id(path.name)
        result[key] = u._package_identity_at(key, path)
    return result


def _quarantine_policy() -> int:
    from .plugins.python_quarantine import DEFAULT_QUARANTINE_HOURS, quarantine_duration, QuarantineRejected
    location = u.config_dir(create=False)
    config = location / "config.json"
    if location.is_symlink() or (location.exists() and not location.is_dir()):
        raise u.UpdateError("recovery_quarantine_configuration_unsafe")
    if config.is_symlink():
        raise u.UpdateError("recovery_quarantine_configuration_unsafe")
    hours = DEFAULT_QUARANTINE_HOURS
    if config.exists():
        try:
            fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as file:
                info = os.fstat(file.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_nlink != 1 or info.st_size > 16 * 1024 * 1024):
                    raise ValueError()
                raw = file.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise ValueError()
            obj = json.loads(raw)
            if type(obj) is not dict:
                raise ValueError()
            security = obj.get('security', {})
            if type(security) is not dict:
                raise ValueError()
            hours = security.get('python_dependency_quarantine_hours', hours)
        except (OSError, ValueError, UnicodeError, RecursionError):
            raise u.UpdateError("recovery_quarantine_configuration_unsafe") from None
    try:
        _, hours = quarantine_duration(hours)
    except QuarantineRejected:
        raise u.UpdateError("dependency_quarantine_configuration_invalid") from None
    return hours


def _stage_policy(stage: Path, hours: int) -> None:
    # Deliberately pass only the admission setting, never credentials, books,
    # provider configuration or absolute paths from the actual profile.
    directory = stage / 'config/cifereca'
    directory.mkdir(mode=0o700)
    r._write_once(directory, 'config.json', json.dumps({
        'security': {'python_dependency_quarantine_hours': hours}
    }).encode())


def _scratch(root: Path) -> Path:
    base = root / "reconstruction-staging"
    base.mkdir(mode=0o700, exist_ok=True)
    info = base.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise u.UpdateError("recovery_staging_store_unsafe")
    stage = Path(tempfile.mkdtemp(prefix="runtime-", dir=base))
    for name in ("home", "config", "data", "state", "cache", "run", "tmp", "bin"):
        (stage / name).mkdir(mode=0o700)
    r._sync_directory(base)
    return stage


def _snapshot_packages(stage: Path, expected: dict) -> None:
    source = u._plugin_packages_root()
    target = stage / "data/cifereca/plugins/packages"
    target.mkdir(mode=0o700, parents=True)
    for key, identity in expected.items():
        if identity.get("exists"):
            shutil.copytree(source / key, target / key)
            if u._package_identity_at(key, target / key) != identity:
                raise u.UpdateError("recovery_staged_package_mismatch")
    if _package_inventory(source) != expected or _package_inventory(target) != expected:
        raise u.UpdateError("recovery_package_inventory_changed")


def _environment(stage: Path) -> dict[str, str]:
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "PIP_CONFIG_FILE": os.devnull,
           "PIP_NO_INDEX": "1", "CIFERECA_PLUGIN_DEPS_OFFLINE": "1"}
    for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                      ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run"),
                      ("TMPDIR", "tmp"), ("CIFERECA_BIN_DIR", "bin"),
                      ("CIFERECA_INSTALL_ROOT", "runtime")):
        env[key] = str(stage / name)
    return env


# Admission uses the existing Core resolver, not pip commands invented here.
# Offline only: the signed Core wheelhouse must suffice, otherwise refuse.
_ADMIT = r'''
from cifereca.plugins.packages import PackageStore
from cifereca.plugins.python_dependencies import PythonDependencyManager
packages = PackageStore().active_packages()
resolver = PythonDependencyManager(allow_index=False)
transaction = resolver.ensure([p.manifest for p in packages], package_roots=[p.root for p in packages])
transaction.commit()
'''

# No actual profile, books, database or credentials are mounted. The Core's
# canonical smoke and inventory checks run in the candidate interpreter.
_SMOKE = r'''
import json, sys, pathlib, apsw, cryptography, gi
from cifereca import updater
# A historical Core that cannot interpret the newly committed journals would
# make the next ordinary update fail or replay an obsolete restore. Reject it
# before the activation boundary, even if its Python imports are healthy.
from cifereca.updater_runtime_reconstruction import guard_pending_reconstruction
from cifereca.updater_reconstruction_install import activate_prepared
assert callable(updater.resume_runtime_reconstruction)
assert callable(guard_pending_reconstruction) and callable(activate_prepared)
from cryptography.hazmat.primitives import hashes
from gi.repository import GLib
release = pathlib.Path(sys.argv[1])
assert sys.prefix == str(release / '.venv')
assert tuple(sys.version_info[:2]) == tuple(json.loads(sys.argv[3]))
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw
assert Gtk.get_major_version() == 4
assert apsw.Connection(':memory:').execute('select 42').fetchone() == (42,)
h = hashes.Hash(hashes.SHA256()); h.update(b'recovery'); assert len(h.finalize()) == 32
smoke = updater._smoke(release)
assert smoke['core_ready'] is True and smoke['desktop_ready'] is True
proc = updater._run_bounded_process([str(updater._command_path(release, 'cifereca-update')), '--help'], text=True, capture_output=True, timeout=30, check=False)
assert proc.returncode == 0
updater._smoke_restored_plugins(release, {'packages': json.loads(sys.argv[2])})
print('reconstruction_native_smoke_passed')
'''


def _sandbox(stage: Path, release: Path, *, write_release: bool, code: str, args: list[str]) -> None:
    # Match the existing recette.py confinement principles. Never fall back
    # to an XDG-only subprocess: that would expose real files and sockets.
    bwrap = Path('/usr/bin/bwrap')
    if not bwrap.is_file() or not os.access(bwrap, os.X_OK):
        raise u.UpdateError("recovery_sandbox_unavailable")
    command = [str(bwrap), '--unshare-all', '--die-with-parent', '--new-session',
               '--cap-drop', 'ALL', '--clearenv']
    for name in ('/usr', '/bin', '/lib', '/lib64'):
        if Path(name).exists():
            command += ['--ro-bind', name, name]
    command += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/run', '--dir', '/etc']
    for name in ('/etc/ld.so.cache', '/etc/fonts', '/etc/passwd', '/etc/group'):
        if Path(name).exists():
            command += ['--ro-bind', name, name]
    command += ['--bind', str(stage), str(stage), '--ro-bind', str(release), str(release)]
    if write_release:
        command += ['--bind', str(release / '.venv'), str(release / '.venv')]
    command += ['--chdir', str(stage)]
    for key, value in _environment(stage).items():
        command += ['--setenv', key, value]
    command += ['--remount-ro', '/', '--', str(release / '.venv/bin/python'), '-B', '-I', '-c', code, *args]
    proc = u._run_bounded_process(command, timeout=900, check=False, text=True, capture_output=True,
                                  env={"PATH": os.defpath, "LANG": "C.UTF-8"})
    if proc.returncode != 0:
        raise u.UpdateError("recovery_sandbox_admission_failed" if write_release else "recovery_sandbox_smoke_failed")
    if not write_release and proc.stdout.strip() != 'reconstruction_native_smoke_passed':
        raise u.UpdateError("recovery_sandbox_smoke_unqualified")


def _generation_digest(release: Path, *, sync: bool = False) -> str:
    """Seal all candidate bytes, executable modes and symlink targets.

    The transaction marker is created after staging and checked independently.
    External OS interpreter bytes are not sealed; native smoke is repeated.
    """
    digest = hashlib.sha256(b'cifereca.reconstruction-generation/1\0')
    for folder, dirs, files in os.walk(release, followlinks=False):
        base = Path(folder)
        for name in sorted(dirs + files):
            path = base / name
            relative = path.relative_to(release).as_posix()
            if relative == u.TRANSACTION_FILE:
                continue
            info = path.lstat()
            digest.update(json.dumps([relative, stat.S_IMODE(info.st_mode), stat.S_IFMT(info.st_mode)], ensure_ascii=True).encode() + b'\0')
            if stat.S_ISLNK(info.st_mode):
                if not relative.startswith('.venv/'):
                    raise u.UpdateError("recovery_generation_symlink_unsafe")
                target = path.resolve(strict=True)
                if not target.is_relative_to(release) and target.parent != Path('/usr/bin'):
                    raise u.UpdateError('recovery_generation_symlink_unsafe')
                digest.update(os.fsencode(os.readlink(path)) + b'\0')
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise u.UpdateError("recovery_generation_hardlink_unsafe")
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as stream:
                    observed = os.fstat(stream.fileno())
                    if (observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns) != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                        raise u.UpdateError("recovery_generation_changed")
                    digest.update(str(info.st_size).encode() + b'\0')
                    for block in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(block)
                    if sync:
                        os.fsync(stream.fileno())
            elif not stat.S_ISDIR(info.st_mode):
                raise u.UpdateError("recovery_generation_entry_unsafe")
        dirs.sort()
        if sync:
            r._sync_directory(base)
    return digest.hexdigest()


def _check_same_core(root: Path, parent_id: str, acknowledge: str, version: str, provenance: dict,
                     target: tuple[str, ...] = ()) -> tuple[Path, Path | None]:
    binding, raw = r.child_binding(root, parent_id, acknowledge, *target)
    parent = json.loads(raw)
    before = u._path_from_identity(parent['core']['before_current'])
    previous = u._path_from_identity(parent['core']['before_previous'])
    core = parent['core']['before_current']
    commit = provenance.get('commit')
    if (provenance.get('verification') != 'official_sigstore' or type(commit) is not str
            or not re.fullmatch(r'[0-9a-f]{40}', commit) or before is None):
        raise u.UpdateError("recovery_same_signed_core_required")
    if target:
        if (commit, provenance.get('sha256')) != target:
            raise u.UpdateError('recovery_signed_target_mismatch')
    elif core.get('commit') != commit or core.get('version') != version:
        raise u.UpdateError('recovery_same_signed_core_required')
    return before, previous


def _read_stage(child: dict) -> dict:
    stage = child.get('recovery_stage')
    if (type(stage) is not dict or set(stage) != {'schema', 'mode', 'generation_sha256', 'python', 'package_ids', 'quarantine_hours'}
            or stage['schema'] != _STAGE_SCHEMA or stage['mode'] != 'preserve_store_offline'
            or type(stage['generation_sha256']) is not str or not re.fullmatch(r'[0-9a-f]{64}', stage['generation_sha256'])
            or type(stage['python']) is not list or len(stage['python']) != 2 or any(type(v) is not int for v in stage['python'])
            or not (3, 11) <= tuple(stage['python']) <= (3, 14)
            or type(stage['package_ids']) is not list or any(type(v) is not str for v in stage['package_ids'])
            or stage['package_ids'] != sorted(set(stage['package_ids']))
            or type(stage['quarantine_hours']) is not int or stage['quarantine_hours'] <= 0):
        raise u.UpdateError('recovery_stage_unqualified')
    return stage


def _verify_staged_generation(root: Path, child: dict, *, fresh_smoke: bool) -> Path:
    stage = _read_stage(child)
    if _quarantine_policy() != stage['quarantine_hours']:
        raise u.UpdateError('recovery_quarantine_policy_changed')
    core = child['core']
    release = u._path_from_identity(core['after'])
    if (release is None or release.parent != root / 'releases' or release.is_symlink()
            or not release.is_dir() or u._core_identity(release) != core['after']
            or _generation_digest(release) != stage['generation_sha256']):
        raise u.UpdateError('recovery_staged_generation_changed')
    expected = {key: row['before'] for key, row in child['packages'].items() if row['before'].get('exists')}
    if sorted(expected) != stage['package_ids'] or _package_inventory(u._plugin_packages_root()) != expected:
        raise u.UpdateError('recovery_package_inventory_changed')
    folder = r._checked_folder(root, child['id'])
    snapshot = folder / 'plugins'
    if _package_inventory(snapshot) != expected:
        raise u.UpdateError('recovery_child_snapshot_changed')
    if fresh_smoke:
        scratch = _scratch(root)
        _stage_policy(scratch, stage['quarantine_hours'])
        _snapshot_packages(scratch, expected)
        _sandbox(scratch, release, write_release=False, code=_SMOKE,
                 args=[str(release), json.dumps(child['packages']), json.dumps(stage['python'])])
        if (_generation_digest(release) != stage['generation_sha256']
                or _package_inventory(scratch / 'data/cifereca/plugins/packages') != expected):
            raise u.UpdateError('recovery_staged_generation_changed')
    return release


def _check_other_transactions(root: Path, parent_id: str, child_id: str) -> None:
    store = root / 'transactions'
    for folder in sorted(store.iterdir()):
        if folder.is_symlink() or not folder.is_dir():
            raise u.UpdateError('recovery_transaction_store_unsafe')
        if folder.name in {parent_id, child_id}:
            continue
        tx = u._read_transaction(folder)
        if tx.get('id') != folder.name:
            raise u.UpdateError('recovery_transaction_identity_invalid')
        if 'runtime_reconstruction' in tx:
            r.reconstruction_history_peer(root, folder.name, tx)
        elif tx.get('state') == 'runtime_reconstructed':
            r.validate_terminal_parent(root, folder.name)
        elif tx.get('state') not in {'applied', 'rolled_back', 'update_failed_restored', 'reconciled_degraded', 'abandoned_unrecoverable_previous'}:
            raise u.UpdateError('recovery_other_transaction_pending')


def activate_prepared(root: Path, child_id: str) -> dict:
    """Only pointer/launcher changes. Idempotent after either pointer switch."""
    r._require_updater_lease()
    with u._trusted_package_lease():
        folder, _, child = r._read_bound_journal(root, child_id)
        binding = child.get('runtime_reconstruction')
        raw, original = r._original_parent(folder, binding)
        parent_id = binding['parent_id']
        _, parent_raw, _ = r._read_bound_journal(root, parent_id)
        if child.get('state') == 'applied':
            return r.resume_applied_child(root, child_id)
        if child.get('state') not in {'prepared', 'applying'} or parent_raw != raw:
            raise u.UpdateError('recovery_child_not_resumable')
        _check_other_transactions(root, parent_id, child_id)
        for key in ('before_current', 'before_previous'):
            if child['core'][key] != original['core'][key]:
                raise u.UpdateError('recovery_child_core_mismatch')
        for key, row in original['packages'].items():
            if child['packages'].get(key, {}).get('before') != row.get('before'):
                raise u.UpdateError('recovery_child_package_evidence_mismatch')
        from .updater_direct_recovery import verify_child
        verify_child(original, child)
        release = _verify_staged_generation(root, child, fresh_smoke=True)
        before = u._path_from_identity(child['core']['before_current'])
        previous = u._path_from_identity(child['core']['before_previous'])
        if before is None or release == before or u._core_identity(before) != child['core']['before_current']:
            raise u.UpdateError('recovery_child_core_mismatch')
        if previous is not None and u._core_identity(previous) != child['core']['before_previous']:
            raise u.UpdateError('recovery_child_core_mismatch')
        pair = tuple(u._symlink_target(root / key) for key in ('current', 'previous'))
        allowed = {(before, previous)} if child['state'] == 'prepared' else {(before, previous), (before, before), (release, before)}
        if pair not in allowed or any((root / key).exists() and not (root / key).is_symlink() for key in ('current', 'previous')):
            raise u.UpdateError('recovery_pointer_state_unexpected')
        # A crash just after publishing the journal may precede the marker.
        marker = release / u.TRANSACTION_FILE
        if marker.exists() or marker.is_symlink():
            if json.loads(r._journal_bytes(marker)) != {'schema': 1, 'id': child_id}:
                raise u.UpdateError('recovery_child_marker_mismatch')
        else:
            u._write_json_atomic(marker, {'schema': 1, 'id': child_id})
        r._sync_directory(release)
        u._save_transaction(folder, child, 'applying')
        r._sync_directory(folder)
        u._replace_symlink(root / 'previous', before)
        r._sync_directory(root)
        u._replace_symlink(root / 'current', release)
        r._sync_directory(root)
        launchers = u._write_launchers(root)
        for name in launchers.values():
            with open(name, 'rb') as file:
                os.fsync(file.fileno())
        r._sync_directory(u.bin_dir())
        _verify_staged_generation(root, child, fresh_smoke=True)
        for row in child['packages'].values():
            row['after'] = row['before']
        child['recovery_qualification'] = dict(_QUALIFICATION)
        u._save_transaction(folder, child, 'applied')
        r._sync_directory(folder)
        # No rollback to the dead runtime on exception. The journal and all
        # generation bytes remain; explicit resume rechecks the exact state.
        return r.finish_child(root, child_id)


def install_preserving_runtime(source: Path, root: Path, *, version: str, python: str,
                               provenance: dict, reconstruction: tuple[str, ...]) -> dict:
    r._require_updater_lease()
    parent_id, acknowledge, *target_args = reconstruction
    # A compatible independently installed OS interpreter is mandatory. The
    # sandbox only exposes OS system paths; arbitrary home interpreters fail.
    try:
        py = Path(python).resolve(strict=True)
    except (OSError, RuntimeError):
        raise u.UpdateError('recovery_system_python_required') from None
    if py.parent != Path('/usr/bin'):
        raise u.UpdateError('recovery_system_python_required')
    version_info = u._python_version(str(py))
    if not version_info or not (3, 11) <= tuple(version_info[:2]) <= (3, 14):
        raise u.UpdateError('recovery_system_python_required')
    from . import updater_direct_recovery as direct
    if parent_id != 'direct':
        r.guard_pending_reconstruction(root)
    with u._trusted_package_lease():
        if parent_id == 'direct':
            target = direct._target(provenance.get('commit'), provenance.get('sha256'))
            plan = direct.plan(root, **target)
            if plan['acknowledgement_sha256'] != acknowledge:
                raise u.UpdateError('recovery_parent_evidence_changed')
            before = u._symlink_target(root / 'current')
            previous = u._symlink_target(root / 'previous')
        else:
            before, previous = _check_same_core(root, parent_id, acknowledge, version, provenance, tuple(target_args))
        inventory = _package_inventory(u._plugin_packages_root())
        stage = _scratch(root)
        hours = _quarantine_policy()
        _stage_policy(stage, hours)
        _snapshot_packages(stage, inventory)
        release = root / 'releases' / f'{version}-recovery-{time.time_ns()}-{os.getpid()}'
        u._copy_source(source, release)
        release.chmod(0o700)
        u._create_venv(release, str(py), environment=_environment(stage), quarantine_hours=hours)
        u._write_json_atomic(release / '.cifereca-install.json', {
            'version': version, 'installed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'provenance': dict(provenance),
        })
        _sandbox(stage, release, write_release=True, code=_ADMIT, args=[])
        if _package_inventory(stage / 'data/cifereca/plugins/packages') != inventory:
            raise u.UpdateError('recovery_staged_package_mismatch')
        rows = {key: {'before': identity} for key, identity in inventory.items()}
        _sandbox(stage, release, write_release=False, code=_SMOKE,
                 args=[str(release), json.dumps(rows), json.dumps(list(version_info[:2]))])
        if _package_inventory(stage / 'data/cifereca/plugins/packages') != inventory:
            raise u.UpdateError('recovery_staged_package_mismatch')
        proof = {'schema': _STAGE_SCHEMA, 'mode': 'preserve_store_offline',
                 'generation_sha256': _generation_digest(release, sync=True),
                 'python': list(version_info[:2]), 'package_ids': sorted(inventory),
                 'quarantine_hours': hours}
        r._sync_directory(release.parent)
        if _quarantine_policy() != hours:
            raise u.UpdateError('recovery_quarantine_policy_changed')
        if _package_inventory(u._plugin_packages_root()) != inventory:
            raise u.UpdateError('recovery_package_inventory_changed')
        if parent_id == 'direct':
            parent_id = direct.ensure_intent(root, provenance, acknowledge, stage)
            reconstruction = (parent_id, acknowledge)
        folder, tx = u._create_update_transaction(root, release, before, previous, list(inventory),
                                                     reconstruction=reconstruction, recovery_stage=proof)
        receipt = activate_prepared(root, tx['id'])
        return {'ok': True, 'dry_run': False, 'version': version, 'release': str(release),
                'core_ready': True, 'desktop_ready': True, 'reconstruction': receipt,
                'plugins': {'store_preserved': True}, 'cleanup': {'removed': 0, 'deferred': 1}}
