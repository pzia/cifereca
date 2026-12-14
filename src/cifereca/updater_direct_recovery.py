"""Direct recovery of a dead interpreter, without inventing a failed rollback.

The read-only plan binds live Core/package identity, pointer evidence, policy and
exact target signed archive. The intent is published only after staging passes.
A crash before child publication permits a retry of the identical plan; after
child publication only the canonical child-resume path is allowed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import updater as u
from . import updater_runtime_reconstruction as r

STATE = 'recovery_intent'
SCHEMA = 'cifereca.direct-recovery/1'
_FINAL = {'applied', 'rolled_back', 'update_failed_restored', 'reconciled_degraded', 'abandoned_unrecoverable_previous'}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def _target(commit, sha256):
    if (type(commit) is not str or not re.fullmatch(r'[0-9a-f]{40}', commit)
            or type(sha256) is not str or not r._SHA.fullmatch(sha256)):
        raise u.UpdateError('recovery_direct_target_invalid')
    return {'commit': commit, 'sha256': sha256}


def _core(root: Path, key: str, *, required: bool):
    pointer = root / key
    if not pointer.is_symlink():
        if required or os.path.lexists(pointer):
            raise u.UpdateError('recovery_direct_pointer_invalid')
        return None
    path = u._symlink_target(pointer)
    if (path is None or path.parent != root / 'releases' or path.is_symlink()
            or not path.is_dir() or (root / 'releases').is_symlink()):
        raise u.UpdateError('recovery_direct_pointer_invalid')
    identity = u._core_identity(path)
    provenance = identity.get('provenance') if type(identity) is dict else None
    known_origin = type(provenance) is dict and (
        provenance.get('verification') == 'official_sigstore'
        or (provenance.get('type') == 'github' and provenance.get('repository') == u.DEFAULT_GITHUB_REPOSITORY))
    if (type(identity) is not dict or identity.get('path') != str(path)
            or type(identity.get('commit')) is not str
            or not re.fullmatch(r'[0-9a-f]{40}', identity['commit'])
            or not known_origin or provenance.get('commit') != identity['commit']):
        raise u.UpdateError('recovery_direct_core_identity_unqualified')
    return identity


def _history(root: Path):
    store = root / 'transactions'
    if store.is_symlink() or (store.exists() and not store.is_dir()):
        raise u.UpdateError('recovery_transaction_store_unsafe')
    if not store.exists():
        return None
    intent = None
    for folder in sorted(store.iterdir()):
        _, _, tx = r._read_bound_journal(root, folder.name)
        state = tx.get('state')
        if state == STATE:
            if intent is not None:
                raise u.UpdateError('recovery_other_transaction_pending')
            intent = tx
        elif state == 'runtime_reconstructed' or 'runtime_reconstruction' in tx:
            r.reconstruction_history_peer(root, folder.name, tx)
        elif state not in _FINAL:
            raise u.UpdateError('recovery_other_transaction_pending')
    return intent


def _evidence(root: Path, target: dict):
    from .updater_reconstruction_install import _package_inventory, _quarantine_policy
    if root.is_symlink() or not root.is_dir():
        raise u.UpdateError('recovery_direct_root_invalid')
    before = _core(root, 'current', required=True)
    previous = _core(root, 'previous', required=False)
    current = Path(before['path'])
    if any(p.is_symlink() or not p.is_dir() for p in (current / '.venv', current / '.venv/bin')):
        raise u.UpdateError('recovery_parent_runtime_layout_invalid')
    py = current / '.venv/bin/python'
    if not py.exists():
        reason = 'interpreter_missing'
    elif py.is_file() and not os.access(py, os.X_OK):
        reason = 'interpreter_not_executable'
    else:
        raise u.UpdateError('recovery_parent_runtime_failure_not_proven')
    # If the installed release has a canonical marker, do not accept a broken
    # or non-applied history. Older installations may lack this marker.
    marker = current / u.TRANSACTION_FILE
    history = None
    if os.path.lexists(marker):
        value = json.loads(r._journal_bytes(marker))
        if type(value) is not dict or value.get('schema') != 1:
            raise u.UpdateError('recovery_direct_marker_invalid')
        _, raw, tx = r._read_bound_journal(root, value.get('id'))
        if tx.get('state') != 'applied' or tx.get('core', {}).get('after') != before:
            raise u.UpdateError('recovery_direct_marker_invalid')
        history = hashlib.sha256(raw).hexdigest()
    return {'schema': SCHEMA, 'target': target, 'before_current': before,
            'before_previous': previous, 'links': {k: os.readlink(root/k) if (root/k).is_symlink() else None for k in ('current','previous')},
            'python_link': os.readlink(py) if py.is_symlink() else None,
            'reason': reason, 'installed_transaction_sha256': history,
            'inventory_sha256': _digest(_package_inventory(u._plugin_packages_root())),
            'quarantine_hours': _quarantine_policy()}


def _token(evidence):
    return _digest({'purpose': SCHEMA, 'evidence': evidence})


def validate_intent(tx: dict) -> dict:
    e = tx.get('direct_intent')
    if (type(e) is not dict or e.get('schema') != SCHEMA or type(e.get('target')) is not dict
            or e.get('reason') not in {'interpreter_missing', 'interpreter_not_executable'}
            or type(e.get('inventory_sha256')) is not str or not r._SHA.fullmatch(e['inventory_sha256'])
            or type(e.get('quarantine_hours')) is not int or e['quarantine_hours'] <= 0
            or tx.get('direct_acknowledgement') != _token(e)
            or tx.get('packages') != {} or tx.get('core') != {'before_current': e.get('before_current'), 'before_previous': e.get('before_previous'), 'after': None}
            or not isinstance(e.get('before_current'), dict)
            or 'restoration_proof' in tx or 'restoration_errors' in tx):
        raise u.UpdateError('recovery_direct_intent_invalid')
    if _target(e['target'].get('commit'), e['target'].get('sha256')) != e['target']:
        raise u.UpdateError('recovery_direct_intent_invalid')
    return e


def plan(root: Path, commit: str, sha256: str) -> dict:
    target = _target(commit, sha256)
    existing = _history(root)
    evidence = _evidence(root, target)
    if existing is not None and validate_intent(existing) != evidence:
        raise u.UpdateError('recovery_direct_intent_changed')
    return {'ok': True, 'read_only': True, 'id': 'direct', 'reason': evidence['reason'],
            'target': target, 'acknowledgement_sha256': _token(evidence),
            'requires_new_generation': True, 'activation_authorized': False,
            'existing_intent': existing['id'] if existing else None}


def ensure_intent(root: Path, provenance: dict, acknowledge: str, stage: Path) -> str:
    r._require_updater_lease()
    if provenance.get('verification') != 'official_sigstore':
        raise u.UpdateError('recovery_verified_archive_required')
    target = _target(provenance.get('commit'), provenance.get('sha256'))
    current = plan(root, **target)
    if type(acknowledge) is not str or not hmac.compare_digest(current['acknowledgement_sha256'], acknowledge):
        raise u.UpdateError('recovery_parent_evidence_changed')
    if current['existing_intent'] is not None:
        return current['existing_intent']
    evidence = _evidence(root, target)
    if _token(evidence) != acknowledge:
        raise u.UpdateError('recovery_parent_evidence_changed')
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    identifier = stamp + '-' + acknowledge[:16]
    intent = {'schema': u.TRANSACTION_SCHEMA, 'id': identifier, 'state': STATE,
              'created_at': stamp, 'core': {'before_current': evidence['before_current'], 'before_previous': evidence['before_previous'], 'after': None},
              'packages': {}, 'direct_intent': evidence, 'direct_acknowledgement': acknowledge}
    validate_intent(intent)
    store = root / 'transactions'
    store.mkdir(mode=0o700, exist_ok=True)
    if store.is_symlink() or not store.is_dir():
        raise u.UpdateError('recovery_transaction_store_unsafe')
    r._sync_directory(root)
    temporary = Path(tempfile.mkdtemp(prefix='intent-', dir=stage))
    r._write_once(temporary, 'transaction.json', json.dumps(intent, sort_keys=True).encode())
    # The source and destination are both within the runtime filesystem.
    final = store / identifier
    if os.path.lexists(final):
        raise u.UpdateError('recovery_direct_intent_collision')
    os.rename(temporary, final)
    r._sync_directory(store)
    r._sync_directory(stage)
    return identifier


def bound_plan(root: Path, tx: dict):
    e = validate_intent(tx)
    current = plan(root, **e['target'])
    if current['existing_intent'] != tx['id'] or current['acknowledgement_sha256'] != tx['direct_acknowledgement']:
        raise u.UpdateError('recovery_direct_intent_changed')
    return current


def verify_child(original: dict, child: dict):
    binding = child.get('runtime_reconstruction', {})
    if original.get('state') == STATE:
        evidence = validate_intent(original)
    elif binding.get('schema') == 2:
        evidence = binding
    else:
        return
    core = child.get('core', {}).get('after') or {}
    provenance = core.get('provenance', {})
    try:
        inventory = {key: row['before'] for key, row in child['packages'].items() if row['before']['exists']}
    except (AttributeError, KeyError, TypeError):
        raise u.UpdateError('recovery_direct_child_mismatch') from None
    if (core.get('commit') != evidence['target']['commit'] or provenance.get('commit') != evidence['target']['commit']
            or provenance.get('sha256') != evidence['target']['sha256'] or provenance.get('verification') != 'official_sigstore'
            or _digest(inventory) != evidence['inventory_sha256']
            or child.get('recovery_stage', {}).get('quarantine_hours') != evidence['quarantine_hours']):
        raise u.UpdateError('recovery_direct_child_mismatch')
