"""Private #8524 pilot manifest. Evidence only: never a writer grant.

The manifest binds a fresh native dry run to the observed physical coordinates
and database stamp. It is not a plugin DTO or a production fence override.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import os
from pathlib import Path
import secrets
from threading import Lock
from time import monotonic

from .derived_variant_publication import _verified_variant_file
from .library_inventory import _open_root
from .library_organizer_plan import (
    OrganizerDryRunPlan, confirm_organizer_dry_run, native_relocation_entries,
)
from .library_organizer_review import OrganizerScope, _MAX_HASH_BYTES
from .library_sqlite_freshness import sqlite_source_stamp


@dataclass(frozen=True, slots=True, repr=False)
class _ManifestEntry:
    placement: str
    operation: str
    source: str
    destination: str
    artifact: str
    provider: str
    source_item: str
    signature: tuple
    parent: tuple


def _destination_parent(target, owner, required):
    """Pin nearest existing ancestor, refuse a named collision or symlink.

    Missing classification folders are allowed, but their existing ancestor
    must remain unchanged at confirmation. No directory is created here.
    """
    if not target.is_relative_to(owner) or target == owner:
        raise ValueError("pilot_destination_outside_owner")
    current = owner
    fd = _open_root(owner)
    try:
        for component in target.relative_to(owner).parts[:-1]:
            try:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY |
                                os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            except FileNotFoundError:
                break
            os.close(fd)
            fd = child
            current = current / component
        if current == target.parent:
            try:
                os.stat(target.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError("pilot_destination_occupied")
        info = os.fstat(fd)
        space = os.fstatvfs(fd)
        if space.f_bavail * space.f_frsize < required:
            raise ValueError("pilot_destination_space")
        check = _open_root(current)
        try:
            observed = os.fstat(check)
            if (info.st_dev, info.st_ino) != (observed.st_dev, observed.st_ino):
                raise ValueError("pilot_destination_changed")
        finally:
            os.close(check)
        return (str(current.relative_to(owner)), info.st_dev, info.st_ino,
                info.st_mode, info.st_uid, info.st_gid)
    finally:
        os.close(fd)


def _observe_entry(scope, entry, owner, remaining):
    old, new = owner / entry.current, owner / entry.proposed
    if (not old.is_relative_to(owner) or not new.is_relative_to(owner)
            or ".." in old.parts or ".." in new.parts
            or old == owner or new == owner):
        return None
    row = scope.storage.placement_get(entry.placement_id)
    if (not row or row.get("identity_id") != scope.identity
            or row.get("path") != str(old) or row.get("state") != "present"
            or scope.storage.placement_for_path(new) is not None):
        return None
    artifact = row.get("artifact_id")
    if type(artifact) is not str or not artifact.startswith("sha256:"):
        return None
    size = old.lstat().st_size
    if not 0 < size <= remaining:
        return None
    with _verified_variant_file(old, artifact[7:], expected_size=size) as recheck:
        signature = recheck()
        # Conservatively reserve the full batch budget at each destination
        # even if the native writer can use a same-filesystem hardlink.
        parent = _destination_parent(new, owner, _MAX_HASH_BYTES)
        if signature[0] != parent[1]:
            return None
        if recheck() != signature:
            return None
    return _ManifestEntry(
        entry.placement_id, entry.operation, entry.current, entry.proposed,
        artifact, row.get("provider_id"), row.get("source_item_id"),
        signature, parent)


def _observe(scope, report, plan):
    if (type(scope) is not OrganizerScope or type(plan) is not OrganizerDryRunPlan
            or plan.scope is not scope or plan.anchor.scope is not scope
            or plan.confirmed is not True or plan.executable is not False
            or not native_relocation_entries(plan.entries) or not scope.bound()):
        return None
    stamp = plan.anchor.stamp
    if (stamp is None or sqlite_source_stamp(scope.database) != stamp
            or confirm_organizer_dry_run(
                scope, report, replace(plan, confirmed=False), confirmed=True) != plan):
        return None
    owner = scope.root / scope.directory
    observed = []
    remaining = _MAX_HASH_BYTES
    for entry in plan.entries:
        evidence = _observe_entry(scope, entry, owner, remaining)
        if evidence is None:
            return None
        remaining -= evidence.signature[2]
        observed.append(evidence)
    if not scope.bound() or sqlite_source_stamp(scope.database) != stamp:
        return None
    return tuple(observed)


class _PilotManifest:
    """One-shot process-local exact confirmation, not permission to mutate."""

    def __init__(self, scope, report, plan, entries):
        self._scope, self._report, self._plan = scope, report, plan
        self._entries = entries
        self._expires = monotonic() + 120
        self._challenge = sha256(repr((
            secrets.token_hex(32), scope.identity, plan.anchor.stamp, entries,
            tuple((e.placement, e.operation, e.source, e.destination, e.artifact,
                   e.provider, e.source_item, e.signature, e.parent) for e in entries),
        )).encode()).hexdigest()
        self._used = False
        self._confirmed = False
        self._lock = Lock()

    @property
    def challenge(self):
        return self._challenge

    @property
    def entries(self):
        return self._entries

    def confirm(self, challenge):
        # Even an incorrect or expired attempt consumes this manifest.
        with self._lock:
            if self._used:
                return False
            self._used = True
        try:
            accepted = (type(challenge) is str
                    and secrets.compare_digest(challenge, self._challenge)
                    and monotonic() < self._expires
                    and _observe(self._scope, self._report, self._plan) == self._entries
                    and monotonic() < self._expires)
            with self._lock:
                self._confirmed = accepted
            return accepted
        except Exception:
            return False

    def entry_current(self, scope, plan, entry):
        """Recheck only the exact pending entry after earlier batch receipts.

        Refuse changed destination ancestors, bytes or placement coordinates.
        A directory created by an earlier entry may conservatively stop a
        later entry; it does not implicitly extend the confirmed manifest.
        """
        try:
            with self._lock:
                if not self._confirmed or monotonic() >= self._expires:
                    return False
            if (scope is not self._scope or plan is not self._plan
                    or entry not in plan.entries or not scope.bound()):
                return False
            expected = [e for e in self._entries if e.placement == entry.placement_id]
            return (len(expected) == 1
                    and _observe_entry(scope, entry, scope.root / scope.directory,
                                       _MAX_HASH_BYTES) == expected[0]
                    and scope.bound() and monotonic() < self._expires)
        except Exception:
            return False


def prepare_pilot_manifest(scope, report, plan):
    """Capture a bounded fresh observation; fail closed, no I/O writes."""
    try:
        entries = _observe(scope, report, plan)
        if entries is not None:
            return _PilotManifest(scope, report, plan, entries)
    except Exception:
        pass
    return None
