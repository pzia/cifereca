"""Trusted #8188 broker composition. No GTK/Storage reentry in SQL guards."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
import json
import os
import stat
import time

from .device_usb_import_staging import (
    _Plan, _comparison_in_db, _overlaps, _source, admit_reader_import, prepare_reader_import,
)
from . import device_usb_mount as linux_mount
from .device_usb_mount import observe_linux_usb_mount
from .device_usb_managed_scan import _file_stamp
from .device_usb_preview import _relative
from .library_audit_roots import configured_identity_roots
from .source_context import source_context_epoch
from ..paths import data_dir, state_dir


@dataclass(frozen=True, slots=True, repr=False)
class _Admission:
    plan: _Plan
    identity: Any
    config_data: Any
    manager: Any
    generation: Any
    source_epoch: int
    roots: tuple


def _roots(config):
    return tuple((row['id'], configured_identity_roots(config, row['id'])[row['id']])
                 for row in config.identities())


def prepare_existing_import(broker, *, identity_id, device_id, mountpoint,
                            expected_profile_epoch, inventory, entry):
    """Worker-only exact preview; does not create any import journal."""
    try:
        service = broker.service
        manager = getattr(service, '_plugin_manager', None)
        identity = service.current_identity
        data = service.config.data
        roots = _roots(service.config)
        generation = getattr(manager, 'registry_generation', -1)
        epoch = source_context_epoch(service)
        plan = prepare_reader_import(broker, identity_id=identity_id, device_id=device_id,
            mountpoint=mountpoint, inventory=inventory, entry=entry, _allow_stream=True)
        if (type(plan) is not _Plan or type(expected_profile_epoch) is not int
                or plan.scope.epoch != expected_profile_epoch
                or plan.scope.identity is not identity
                or plan.entry.format_hint not in ('epub', 'kepub')
                or plan.review.protection != 'not_detected'):
            return None
        admission = _Admission(plan, identity, data, manager, generation, epoch, roots)
        return admission if _memory(broker, admission) and _physical(broker, admission) else None
    except Exception:
        return None


def _memory(broker, admission):
    """Pure in-memory guard, safe on confirmation thread and inside SQL."""
    try:
        p = admission.plan
        service = p.service
        return (broker is p.broker and broker.service is service
                and service.storage is p.storage and service.config is p.config
                and service.config.data is admission.config_data
                and service.current_identity is admission.identity
                and admission.identity.identity_id == p.inventory.identity_id
                and service._account_context_epoch == p.scope.epoch
                and source_context_epoch(service) == admission.source_epoch
                and getattr(service, '_plugin_manager', None) is admission.manager
                and getattr(admission.manager, 'registry_generation', -1) == admission.generation
                and p.scope.binding == p.binding and time.monotonic() < p.expires_at
                and _roots(p.config) == admission.roots)
    except Exception:
        return False


def _selected_stamp_current(plan, proof):
    """Recheck the selected leaf (no content reread) with pinned parents."""
    if not _relative(plan.entry.relative_path):
        return False
    components = plan.entry.relative_path.split('/')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptors = []
    fd = None
    try:
        for name in (plan.mountpoint, *components[:-1]):
            child = os.open(name, flags, dir_fd=descriptors[-1] if descriptors else None)
            descriptors.append(child)
            if (linux_mount._fd_mount_id(child) != proof.mount_id
                    or os.fstat(child).st_dev != os.makedev(proof.major, proof.minor)):
                return False
        name = components[-1]
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=descriptors[-1])
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or linux_mount._fd_mount_id(fd) != proof.mount_id
                or _file_stamp(info) != plan.entry.file_stamp):
            return False
        if not linux_mount._directory_chain_current(plan.mountpoint,
                '/'.join(components[:-1]) or None, descriptors, proof.mount_id):
            return False
        named = os.stat(name, dir_fd=descriptors[-1], follow_symlinks=False)
        return (stat.S_ISREG(named.st_mode) and named.st_nlink == 1
                and _file_stamp(named) == _file_stamp(os.fstat(fd)) == plan.entry.file_stamp)
    finally:
        if fd is not None:
            os.close(fd)
        for child in reversed(descriptors):
            os.close(child)


def _physical(broker, admission):
    """No storage calls; repeat kernel attestation and root separation."""
    try:
        p = admission.plan
        if not _memory(broker, admission):
            return False
        proof = observe_linux_usb_mount(identity_id=p.inventory.identity_id,
                                       binding=p.binding, mountpoint=p.mountpoint)
        if proof is None or proof.scope_key() != p.inventory.mount_key:
            return False
        for _, roots in admission.roots:
            for root in roots:
                if _overlaps(p.mountpoint, root) or _overlaps(p.mountpoint, root.resolve()):
                    return False
        return (_selected_stamp_current(p, proof)
                and observe_linux_usb_mount(identity_id=p.inventory.identity_id,
                    binding=p.binding, mountpoint=p.mountpoint).scope_key() == p.inventory.mount_key
                and _memory(broker, admission))
    except Exception:
        return False


def _sql(db, admission):
    """Exact durable binding and comparison, using the active connection only."""
    try:
        p = admission.plan
        if not _memory(p.broker, admission):
            return False
        rows = db.execute('SELECT device_id,identity_id,label,enabled,target_directory,metadata_json,created_at,updated_at '
                          'FROM device_bindings LIMIT 4097').fetchall()
        if len(rows) > 4096:
            return False
        # No acquisition work or lease may be written inside any reader,
        # including a different identity's local reader. Check before locking
        # as well as during the publication transaction.
        app_roots = (data_dir(create=False), state_dir(create=False))
        if any(not root.is_absolute() or root.resolve() != root
               for root in app_roots):
            return False
        if any(_overlaps(root, p.mountpoint) for root in app_roots):
            return False
        if any(_overlaps(root, library) or _overlaps(root, library.resolve())
               for root in app_roots for _, roots in admission.roots for library in roots):
            return False
        matched = 0
        for device, owner, label, enabled, directory, raw, created, updated in rows:
            meta = json.loads(raw)
            if type(meta) is not dict:
                return False
            fingerprint = meta.get('usb_fingerprint')
            if meta.get('reader_transport') == 'local':
                local = Path(meta['local_root'])
                if (not local.is_absolute() or any(_overlaps(root, local)
                        or _overlaps(root, local.resolve()) for root in app_roots)):
                    return False
            if device == p.inventory.device_id:
                if (enabled != 1 or dict(device_id=device, identity_id=owner, label=label,
                        enabled=True, target_directory=directory, metadata=meta,
                        created_at=created, updated_at=updated) != p.binding):
                    return False
                matched += 1
            elif (type(fingerprint) is str and fingerprint.casefold() == p.inventory.fingerprint.casefold()):
                return False
            elif meta.get('reader_transport') == 'local':
                other = Path(meta['local_root'])
                if not other.is_absolute() or _overlaps(other, p.mountpoint) or _overlaps(other.resolve(), p.mountpoint):
                    return False
        if matched != 1:
            return False
        # The writer calls this guard both before and after its own inserts.
        # Exclude ONLY its exact newly published placement at the latter edge.
        excluded = ''
        receipt = db.execute('SELECT status,metadata_json FROM acquisition_ledger WHERE acquisition_id=?',
                             (p.operation_id,)).fetchone()
        if receipt and receipt[0] == 'reader_import_published':
            data = json.loads(receipt[1])
            if data.get('source') != _source(p):
                return False
            excluded = data['placement_id']
            if type(excluded) is not str or not excluded:
                return False
        return (_comparison_in_db(db, p.inventory.identity_id, p.entry, p.review, excluded=excluded)
                == (p.comparison, p.comparison_witness))
    except Exception:
        return False


def admit_existing_import(broker, admission, *, confirmed, rights_confirmed,
                          keep_distinct=False, cancelled=None):
    """One exact user consent; no provider right inferred or created."""
    if (type(admission) is not _Admission or confirmed is not True or rights_confirmed is not True
            or not _memory(broker, admission)
            or (cancelled is not None and not callable(cancelled))):
        return None
    def memory():
        return _memory(broker, admission) and (cancelled is None or cancelled() is False)
    def physical():
        return memory() and _physical(broker, admission)
    return admit_reader_import(admission.plan, confirmed=True, keep_distinct=keep_distinct,
        cancelled=cancelled, _final_context=(memory, lambda db: _sql(db, admission), physical))
