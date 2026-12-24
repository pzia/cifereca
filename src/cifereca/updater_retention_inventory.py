"""P0 #5069 B2 — read-only, explicitly partial updater store inventory.

Never scan user libraries, never delete, hash arbitrary directory names before
projection. Under-qualified stores remain out of GC eligibility, not a permit.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import math
from hashlib import sha256
import json
import os
import stat
from pathlib import Path
import re
from typing import Any

from . import updater
from .updater_retention import WINDOW_SECONDS, RetentionObject, plan_retention


_FINAL = {"applied", "rolled_back", "update_failed_restored"}
_UNFINISHED = {
    "prepared", "applying", "restoring", "rolling_back",
    "restoration_incomplete", "reconciled_degraded",
}
_PENDING_STORES = (
    "plugin_versions", "updater_backups", "persistent_staging",
)


def _name_id(prefix: str, name: str) -> str:
    # Source paths and package names may contain sensitive user information.
    return prefix + ":" + sha256(name.encode("utf-8")).hexdigest()


def _created_timestamp(value: Any) -> float | None:
    if type(value) is not str or not re.fullmatch(r"\d{8}T\d{6}Z", value):
        return None
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=timezone.utc,
        ).timestamp()
    except (OverflowError, ValueError):
        return None



def _transaction_retention_timestamp(tx: dict[str, Any]) -> float | None:
    """Retain a finalized transaction for 24h after its latest state change.

    The updater writes updated_at on every finalized/restore transition.
    Legacy receipts lacking updated_at retain their created_at. A malformed,
    stale-before-creation, or non-finite declared update time is uncertain and
    must *retain* its transaction rather than silently shortening its TTL.
    """
    created = _created_timestamp(tx.get("created_at"))
    if created is None:
        return None
    changed = tx.get("updated_at")
    if changed is None:
        return created
    if type(changed) is not str or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", changed,
    ):
        return None
    try:
        updated = datetime.strptime(
            changed, "%Y-%m-%dT%H:%M:%SZ",
        ).replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    if updated < created:
        return None
    return updated


def _rollback_expiration(tx: dict[str, Any]) -> bool:
    """A terminal journal may retain its metadata without retaining rollback bytes.

    The receipt binds the entire original journal, preserves its original
    timestamps, and witnesses the age of an already qualified dependency.
    An invalid receipt is not a missing receipt: readers must fail closed.
    """
    if "rollback_expired" not in tx:
        return False
    marker = tx["rollback_expired"]
    finalized = _transaction_retention_timestamp(tx)
    if (type(marker) is not dict or set(marker) != {
            "schema", "reason", "expired_at", "dependency_installed_at", "original_sha256"}
            or type(marker["schema"]) is not int or marker["schema"] != 1
            or marker["reason"] != "dependency_age"
            or tx.get("state") not in _FINAL
            or "runtime_reconstruction" in tx or "runtime_reconstruction_receipt" in tx
            or "reconciliation" in tx or finalized is None
            or any(type(marker[k]) not in (int, float) or not math.isfinite(marker[k])
                   for k in ("expired_at", "dependency_installed_at"))
            or marker["expired_at"] < finalized
            or marker["expired_at"] - marker["dependency_installed_at"] < WINDOW_SECONDS):
        raise ValueError("invalid_transaction_rollback_expiration")
    original = {key: value for key, value in tx.items() if key != "rollback_expired"}
    digest = sha256(json.dumps(original, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode()).hexdigest()
    if marker["original_sha256"] != digest:
        raise ValueError("invalid_transaction_rollback_expiration")
    return True


def _read_transaction_for_inspection(folder: Path) -> dict[str, Any]:
    """Anchor each directory/receipt to a NOFOLLOW descriptor before reading.

    The normal transactional reader is for trusted updater writes. An
    inventory must not follow a journal symlink swapped after its initial
    pathname check; all openat calls are tied to one checked directory tree.
    """
    dir_flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                 | getattr(os, "O_NOFOLLOW", 0))
    parent_fd = os.open(folder.parent, dir_flags)
    try:
        folder_fd = os.open(folder.name, dir_flags, dir_fd=parent_fd)
        try:
            file_fd = os.open(
                "transaction.json",
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=folder_fd,
            )
            with os.fdopen(file_fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or not 0 < info.st_size <= 32 * 1024 * 1024):
                    raise ValueError("unsafe_journal")
                raw = stream.read(32 * 1024 * 1024 + 1)
                if len(raw) > 32 * 1024 * 1024:
                    raise ValueError("oversized_journal")
        finally:
            os.close(folder_fd)
    finally:
        os.close(parent_fd)
    value = json.loads(raw.decode("utf-8"))
    if type(value) is not dict or value.get("schema") != updater.TRANSACTION_SCHEMA:
        raise ValueError("unqualified_journal")
    _rollback_expiration(value)
    return value


_MAX_RELEASE_RECEIPT_BYTES = 64 * 1024


def _release_receipt_proof(releases: Path, entry: str, *, require_installed_at: bool = False) -> tuple[bool, float | None]:
    """Validate a Core install receipt using anchored, bounded NOFOLLOW reads.

    A pathname check alone can be raced between is_file() and read_text().
    The receipt is a *necessary* provenance witness, not sufficient ownership
    evidence for a future destructive garbage collector.
    """
    directory_flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                       | getattr(os, "O_NOFOLLOW", 0))
    parent_fd = os.open(releases, directory_flags)
    try:
        release_fd = os.open(entry, directory_flags, dir_fd=parent_fd)
        try:
            directory_info = os.fstat(release_fd)
            receipt_fd = os.open(
                ".cifereca-install.json",
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=release_fd,
            )
            try:
                info = os.fstat(receipt_fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or not 0 < info.st_size <= _MAX_RELEASE_RECEIPT_BYTES):
                    return False, None
                with os.fdopen(receipt_fd, "rb", closefd=False) as stream:
                    raw = stream.read(_MAX_RELEASE_RECEIPT_BYTES + 1)
                if len(raw) != info.st_size:
                    return False, None
            finally:
                os.close(receipt_fd)
        finally:
            os.close(release_fd)
    finally:
        os.close(parent_fd)
    value = json.loads(raw.decode("utf-8"))
    if (type(value) is not dict or type(value.get("version")) is not str
            or not value["version"].strip()):
        return False, None
    stamp = value.get("installed_at")
    if stamp is None:
        if require_installed_at:
            return False, None
        # Legacy installed releases predate installed_at. Directory mtime is
        # a conservative fallback, not a provenance proof by itself.
        timestamp = directory_info.st_mtime
    else:
        if type(stamp) is not str or not 15 <= len(stamp) <= 80:
            return False, None
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return False, None
        timestamp = parsed.timestamp()
    if not math.isfinite(timestamp):
        return False, None
    return True, timestamp



def _has_attested_abandoned_previous(root: Path, folder: Path, tx: dict[str, Any]) -> bool:
    """Only an audited, explicitly degraded transaction can drop a lost prior link.

    Never fabricate restoration evidence or load plugin backups. The original
    journal must still agree with the immutable private audit proof.
    """
    if tx.get("state") != "reconciled_degraded":
        return False
    row = tx.get("reconciliation")
    if (type(row) is not dict or row.get("schema") != 1
            or row.get("reason") != "before_previous_missing"):
        return False
    ack, audit_name = row.get("acknowledgement_sha256"), row.get("audit")
    if (type(ack) is not str or re.fullmatch(r"[a-f0-9]{64}", ack) is None
            or type(audit_name) is not str
            or audit_name != folder.name + "-" + ack[:16] + ".json"):
        return False
    audit_root = root / "reconciliation-audit"
    if audit_root.is_symlink() or not audit_root.is_dir():
        return False
    try:
        dir_info = audit_root.stat()
        if dir_info.st_uid != os.getuid() or dir_info.st_mode & 0o077:
            return False
        directory_flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                           | getattr(os, "O_NOFOLLOW", 0))
        dir_fd = os.open(audit_root, directory_flags)
        try:
            fd = os.open(audit_name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                         dir_fd=dir_fd)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or info.st_mode & 0o077
                        or not 0 < info.st_size <= 128 * 1024 * 1024):
                    return False
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    raw = stream.read(128 * 1024 * 1024 + 1)
                if len(raw) != info.st_size:
                    return False
            finally:
                os.close(fd)
        finally:
            os.close(dir_fd)
        receipt = json.loads(raw.decode("utf-8"))
        original = receipt.get("original_transaction") if type(receipt) is dict else None
        return (
            receipt.get("schema") == "cifereca.updater.reconciliation-audit/1"
            and receipt.get("transaction_id") == folder.name
            and receipt.get("reason") == "before_previous_missing"
            and receipt.get("result") == "reconciled_degraded"
            and receipt.get("acknowledgement_sha256") == ack
            and type(original) is dict
            and original.get("schema") == updater.TRANSACTION_SCHEMA
            and original.get("id") == folder.name
            and original.get("state") == "restoration_incomplete"
            and original.get("core") == tx.get("core")
            and original.get("packages") == tx.get("packages")
        )
    except (OSError, UnicodeError, ValueError, TypeError):
        return False


def _release_transaction_record(releases: Path, name: str) -> dict | None:
    """Read a Core-owned release's transaction pointer without following links.

    A missing pointer is legitimate for pre-transaction releases. A present
    malformed/dangling pointer must never be silently treated as absent.
    """
    flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
             | getattr(os, "O_NOFOLLOW", 0))
    parent_fd = os.open(releases, flags)
    try:
        release_fd = os.open(name, flags, dir_fd=parent_fd)
        try:
            try:
                fd = os.open(
                    updater.TRANSACTION_FILE,
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=release_fd,
                )
            except FileNotFoundError:
                return None
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or not 0 < info.st_size <= 4096):
                    raise ValueError("invalid_release_transaction_pointer")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    raw = stream.read(4097)
                if len(raw) != info.st_size:
                    raise ValueError("invalid_release_transaction_pointer")
            finally:
                os.close(fd)
        finally:
            os.close(release_fd)
    finally:
        os.close(parent_fd)
    payload = json.loads(raw.decode("utf-8"))
    identity = payload.get("id") if type(payload) is dict else None
    if (type(payload) is not dict or type(payload.get("schema")) is not int
            or payload["schema"] not in (1, 2)
            or type(identity) is not str
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}", identity) is None
            or ".." in identity):
        raise ValueError("invalid_release_transaction_pointer")
    if payload["schema"] == 2:
        if (set(payload) != {"schema", "id", "release", "finalized_at", "expired_at"}
                or payload["release"] != name
                or any(type(payload[k]) not in (int, float)
                       or not math.isfinite(payload[k])
                       for k in ("finalized_at", "expired_at"))
                or payload["expired_at"] - payload["finalized_at"] < WINDOW_SECONDS):
            raise ValueError("invalid_expired_rollback_receipt")
    return payload


def _release_transaction_pointer(releases: Path, name: str) -> str | None:
    record = _release_transaction_record(releases, name)
    if record is None or record["schema"] == 2:
        return None
    return _name_id("transaction", record["id"])


def inspect_core_transaction_history(root: Path, *, now: float, strict_24h: bool = False) -> dict[str, Any]:
    """Return a bounded read-only projection; **never** an apply plan.

    This B2 tranche inventories releases and transaction envelopes only.
    The unqualified plugin version, backup and staging stores remain explicit
    coverage blockers until their owners and references are attested.
    """
    blockers: set[str] = {"partial_store_coverage"}
    objects: list[RetentionObject] = []
    if root.is_symlink():
        return {"schema": "cifereca.updater.retention-inventory/1",
                "safe_to_apply": False,
                "blockers": ["unsafe_runtime_root"],
                "coverage": [], "pending_stores": list(_PENDING_STORES),
                "plan": None}
    releases = root / "releases"
    transactions = root / "transactions"
    if releases.is_symlink():
        blockers.add("unsafe_releases_root")
    if transactions.is_symlink():
        blockers.add("unsafe_transactions_root")

    # Strict preview: obsolete rollback edges are distinct from execution
    # dependencies. The preview never changes a pointer or a journal.
    expired_journals: dict[str, str] = {}
    unresolved_journals: set[str] = set()
    missing_snapshots: set[str] = set()
    previous_id: str | None = None
    observed: dict[str, str] = {}
    releases_valid = not releases.is_symlink()
    if releases_valid and releases.is_dir():
        release_items = sorted(releases.iterdir(), key=lambda p: p.name)
        if len(release_items) > 20000:
            blockers.add("release_inventory_too_large")
            releases_valid = False
        else:
            for item in release_items:
                if item.is_symlink():
                    blockers.add("unsafe_release_entry")
                    continue
                if not item.is_dir():
                    blockers.add("unexpected_release_entry")
                    continue
                release_id = _name_id("release", item.name)
                observed[item.name] = release_id
                try:
                    owned, installed_at = _release_receipt_proof(
                        releases, item.name, require_installed_at=strict_24h,
                    )
                except (OSError, ValueError, UnicodeError, OverflowError):
                    owned, installed_at = False, None
                if not owned:
                    blockers.add("release_ownership_unqualified")
                try:
                    transaction_ref = _release_transaction_pointer(releases, item.name)
                    references = (transaction_ref,) if transaction_ref else ()
                except (OSError, UnicodeError, ValueError, TypeError):
                    blockers.add("invalid_release_transaction_pointer")
                    references = (_name_id("missing_release_transaction_proof", item.name),)
                # A retained release pins the exact journal used by rollback.
                # A broken pointer blocks all deletion candidates.
                objects.append(RetentionObject(
                    object_id=release_id, store="core_releases",
                    unit="core", generation=release_id,
                    installed_at=installed_at,
                    owned_by_updater=owned,
                    references=references,
                ))

    pins: set[str] = set()
    for name in ("current", "previous"):
        link = root / name
        if not link.is_symlink():
            if link.exists():
                blockers.add("invalid_core_pointer")
            continue
        target = updater._symlink_target(link)
        if (target is None or target.parent != releases
                or target.name not in observed
                or target.is_symlink() or not target.is_dir()):
            blockers.add("unresolved_core_pointer")
        else:
            identity = observed[target.name]
            if strict_24h and name == "previous":
                previous_id = identity
            else:
                pins.add(identity)

    if not transactions.is_symlink() and transactions.is_dir():
        entries = sorted(transactions.iterdir(), key=lambda p: p.name)
        if len(entries) > 20000:
            blockers.add("transaction_inventory_too_large")
        else:
            for folder in entries:
                if folder.is_symlink():
                    blockers.add("unsafe_transaction_entry")
                    continue
                if not folder.is_dir():
                    blockers.add("unexpected_transaction_entry")
                    continue
                journal = folder / "transaction.json"
                if journal.is_symlink():
                    blockers.add("unsafe_transaction_journal")
                    continue
                try:
                    tx = _read_transaction_for_inspection(folder)
                except (OSError, ValueError, UnicodeError):
                    blockers.add("transaction_unreadable")
                    continue
                if tx.get("id") != folder.name:
                    blockers.add("transaction_identity_mismatch")
                    continue
                state = tx.get("state")
                if state not in _FINAL | _UNFINISHED | {"runtime_reconstructed"}:
                    blockers.add("transaction_state_unknown")
                    continue
                core = tx.get("core")
                packages = tx.get("packages")
                if type(core) is not dict or type(packages) is not dict:
                    blockers.add("transaction_proof_invalid")
                    continue
                from .updater_runtime_reconstruction import reconstruction_history_peer
                try:
                    peer = reconstruction_history_peer(root, folder.name, tx)
                except updater.UpdateError:
                    # No GC if either half of the immutable evidence is missing.
                    blockers.add("transaction_proof_invalid")
                    continue
                references: set[str] = set()
                if peer is not None:
                    references.add(_name_id("transaction", peer))
                rollback_expired = _rollback_expiration(tx)
                for key in (() if rollback_expired else ("before_current", "before_previous", "after")):
                    value = core.get(key)
                    if value is None:
                        continue
                    target = updater._path_from_identity(value)
                    if (target is None or not target.is_absolute()
                            or target.parent != releases or target.name not in observed):
                        if (key == "before_previous"
                                and target is not None
                                and target.is_absolute()
                                and target.parent == releases
                                and not target.exists()
                                and _has_attested_abandoned_previous(root, folder, tx)):
                            # An explicitly abandoned prior release is not a
                            # restorable dependency. Its original journal and
                            # acknowledgement remain available in private audit.
                            continue
                        # Ordinary missing references remain fail-closed.
                        references.add(_name_id("missing_core_proof", folder.name + ":" + key))
                        unresolved_journals.add(_name_id("transaction", folder.name))
                        if not strict_24h:
                            blockers.add("unresolved_transaction_reference")
                    else:
                        references.add(observed[target.name])
                transaction_id = _name_id("transaction", folder.name)
                timestamp = _transaction_retention_timestamp(tx)
                if (strict_24h and state in _FINAL and peer is None
                        and timestamp is not None and now - timestamp >= WINDOW_SECONDS):
                    after = updater._path_from_identity(core.get("after"))
                    # Only a qualified terminal journal bound to this exact
                    # release can have its rollback edge proposed for expiry.
                    if (after is not None and after.is_absolute()
                            and after.parent == releases and after.name in observed):
                        expired_journals[transaction_id] = observed[after.name]
                snapshot = folder / "plugins"
                if snapshot.is_symlink():
                    blockers.add("unsafe_transaction_snapshot")
                elif snapshot.is_dir():
                    snapshot_id = _name_id("snapshot", folder.name)
                    objects.append(RetentionObject(
                        object_id=snapshot_id, store="transaction_snapshots",
                        # Snapshot generations belong to ONE updater history.
                        # A per-transaction unit would always retain its
                        # single generation (min=2) and leak snapshots forever.
                        unit="updater", generation=snapshot_id,
                        installed_at=_created_timestamp(tx.get("created_at")),
                        owned_by_updater=True,
                        references=(transaction_id,),
                    ))
                    references.add(snapshot_id)
                elif not rollback_expired and any(type(v) is dict and type(v.get("before")) is dict
                         and v["before"].get("exists") for v in packages.values()):
                    missing_snapshots.add(transaction_id)
                    if not strict_24h:
                        blockers.add("missing_transaction_snapshot")
                    references.add(_name_id("missing_snapshot_proof", folder.name))
                objects.append(RetentionObject(
                    object_id=transaction_id,
                    store="transactions", unit="updater",
                    generation=transaction_id,
                    installed_at=timestamp,
                    owned_by_updater=True,
                    pinned=state in _UNFINISHED or peer is not None,
                    references=tuple(sorted(references)),
                ))
    # Apply the Core current/previous pins after all released objects have
    # been listed. These are references, never independent GC candidates.
    objects = [
        RetentionObject(
            object_id=o.object_id, store=o.store, unit=o.unit,
            generation=o.generation, installed_at=o.installed_at,
            owned_by_updater=o.owned_by_updater,
            pinned=o.pinned or o.object_id in pins,
            active=o.active or o.object_id in pins,
            references=o.references,
        )
        for o in objects
    ]
    expired_edges: dict[str, str] = {}
    if strict_24h:
        for index, obj in enumerate(objects):
            if (obj.store == "core_releases" and obj.owned_by_updater
                    and obj.installed_at is not None
                    and now - obj.installed_at >= WINDOW_SECONDS
                    and len(obj.references) == 1
                    and expired_journals.get(obj.references[0]) == obj.object_id):
                expired_edges[obj.object_id] = obj.references[0]
                objects[index] = replace(obj, references=())
    plan = plan_retention(objects, now=now, strict_24h=strict_24h)
    preview = {}
    if strict_24h:
        candidates = {row["object_id"] for row in plan["objects"]
                      if row["decision"] == "candidate"}
        # An unresolved reference from retained history remains a blocker.
        # Old candidate journals are counted separately, not silently healed.
        if unresolved_journals - candidates:
            blockers.add("unresolved_transaction_reference")
        if missing_snapshots - candidates:
            blockers.add("missing_transaction_snapshot")
        preview = {
            "strict_24h_preview": True,
            "expired_journals_with_unresolved_core_references": len(unresolved_journals & candidates),
            "rollback_links_requiring_retirement": sum(
                release_id not in candidates and journal_id in candidates
                for release_id, journal_id in expired_edges.items()
            ),
            "previous_requires_retirement": previous_id in candidates,
            "pointer_retirement_implemented": False,
        }
    return {
        "schema": "cifereca.updater.retention-inventory/1",
        "safe_to_apply": False,
        "coverage": ["core_releases", "transactions", "transaction_snapshots"],
        "pending_stores": list(_PENDING_STORES),
        "blockers": sorted(blockers | set(plan["blockers"])),
        "plan": plan,
        **preview,
    }
