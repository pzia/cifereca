"""Bounded 24 h photo retention with active-operation protection."""
from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import stat
import time

from .updater_snapshot import (
    WINDOW_SECONDS, _absolute, _open_directory, _read_json_entry, _read_manifest,
    validate_snapshot,
)
from .updater_snapshot_transaction import _write_journal
from . import updater_autonomous_transaction as transaction

_SCHEMA = 1
_MAX_REFERENCES = 128
_MAX_CANDIDATES = 16
_MAX_BYTES = 2 * 1024 ** 3
_MAX_ENTRIES = 30000
_MAX_RETENTION_JOURNAL = 65536
_ACTIVE = {
    "prepared", "applying", "update_failed", "rolling_back", "core_restoring",
    "packages_restoring", "links_restoring", "smoke_pending", "restoration_incomplete",
}
_TERMINAL = {
    "applied", "rolled_back", "update_failed_restored", "abandoned_before_activation",
}


def _photo(root: Path, photo_id: str) -> Path:
    if type(photo_id) is not str or len(photo_id) != 32 or any(
            character not in "0123456789abcdef" for character in photo_id):
        raise ValueError("snapshot_retention_invalid")
    return root / "snapshots" / photo_id


def _read_migration(path: Path) -> dict:
    value, _ = _read_json_entry(path.parent, Path(path.name), limit=65536,
                                code="snapshot_retention_journal_invalid")
    required = {"schema", "id", "state", "photo", "photo_id", "created_at", "managed"}
    if (type(value) is not dict or not required <= set(value)
            or not set(value) <= required | {"photo_expired", "legacy_backup", "coverage",
                                             "legacy_transactions"}
            or value["schema"] != 1 or value["id"] != value["photo_id"]
            or value["state"] != "photo_verified"
            or type(value["photo"]) is not str or not Path(value["photo"]).is_absolute()
            or type(value["created_at"]) not in (int, float)
            or not math.isfinite(value["created_at"]) or value["created_at"] < 0
            or type(value["managed"]) is not list
            or ("photo_expired" in value and type(value["photo_expired"]) is not bool)):
        raise ValueError("snapshot_retention_journal_invalid")
    return value


def _read_reference(path: Path, kind: str, root: Path) -> dict:
    if kind == "transaction":
        record = transaction._read(path)
        transaction._validate_paths(path, record)
    else:
        record = _read_migration(path)
    expected = _photo(root, record["photo_id"])
    if Path(record["photo"]) != expected:
        raise ValueError("snapshot_retention_journal_invalid")
    return record


def _write_reference(path: Path, kind: str, record: dict) -> None:
    if kind == "transaction":
        transaction._write(path, record)
    else:
        _write_journal(path, record, limit=65536)


def _references(root: Path) -> list[dict]:
    references = []
    for kind, pattern in (("transaction", "autonomous-transactions/*/transaction.json"),
                          ("migration", "autonomous-migrations/*.json")):
        base = root / pattern.split("/", 1)[0]
        if not base.exists():
            continue
        if not base.is_dir() or base.is_symlink():
            raise ValueError("snapshot_retention_journal_invalid")
        paths = sorted(base.glob(pattern.split("/", 1)[1]))
        if len(paths) > _MAX_REFERENCES:
            raise ValueError("snapshot_retention_reference_limit")
        for path in paths:
            record = _read_reference(path, kind, root)
            state = record["state"]
            if kind == "transaction" and state not in _ACTIVE | _TERMINAL:
                raise ValueError("snapshot_retention_journal_invalid")
            references.append({
                "journal": path, "kind": kind, "record": record,
                "photo_id": record["photo_id"], "active": state in _ACTIVE,
            })
    if len(references) > _MAX_REFERENCES:
        raise ValueError("snapshot_retention_reference_limit")
    return references


def _identity(path: Path) -> dict | None:
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("snapshot_retention_photo_invalid")
    return {"dev": info.st_dev, "ino": info.st_ino}


def _manifest_size(manifest: dict) -> tuple[int, int]:
    size = 0
    entries = 0
    for rows in manifest["trees"].values():
        entries += len(rows)
        for row in rows.values():
            if row.get("kind") == "file":
                size += row["size"]
    return size, entries


def _evaluate(root: Path, now: float, *, validate_photos: bool = True) -> tuple[dict, list[dict]]:
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ValueError("snapshot_retention_invalid_timestamp")
    if type(validate_photos) is not bool:
        raise ValueError("snapshot_retention_validation_invalid")
    grouped: dict[str, list[dict]] = {}
    for reference in _references(root):
        grouped.setdefault(reference["photo_id"], []).append(reference)
    public = {
        "schema": _SCHEMA, "now": now, "candidates": [], "protected": 0,
        "recent": 0, "deferred": 0, "already_collected": 0,
        "unreferenced": "preserved", "consistency": "unlocked_observation",
    }
    candidates = []
    remaining_bytes = _MAX_BYTES
    remaining_entries = _MAX_ENTRIES
    for photo_id, references in sorted(grouped.items()):
        photo = _photo(root, photo_id)
        identity = _identity(photo)
        marked = all(ref["record"].get("photo_expired") is True for ref in references)
        retention = root / "autonomous-retention" / f"{photo_id}.json"
        if identity is None:
            if marked and retention.exists():
                try:
                    saved = _read_retention(retention)
                except (OSError, ValueError):
                    public["deferred"] += 1
                    continue
                if saved["state"] == "complete":
                    public["already_collected"] += 1
                    continue
                if (saved["id"] != photo_id or Path(saved["photo"]) != photo):
                    public["deferred"] += 1
                    continue
                if len(candidates) >= _MAX_CANDIDATES:
                    public["deferred"] += 1
                    continue
                row = {"id": photo_id, "photo": photo, "identity": saved["identity"],
                       "created_at": saved["created_at"], "finalize": True,
                       "references": references, "retention": retention}
                candidates.append(row)
                public["candidates"].append({"id": photo_id, "finalize": True,
                                             "references": len(references)})
            else:
                public["deferred"] += 1
            continue
        try:
            manifest, _ = _read_manifest(photo)
            created = manifest["created_at"]
            if type(created) not in (int, float) or not math.isfinite(created) or created < 0:
                raise ValueError("snapshot_retention_photo_invalid")
        except (OSError, ValueError, KeyError):
            public["deferred"] += 1
            continue
        if any(ref["active"] for ref in references):
            public["protected"] += 1
            continue
        if now - created < WINDOW_SECONDS:
            public["recent"] += 1
            continue
        if len(candidates) >= _MAX_CANDIDATES:
            public["deferred"] += 1
            continue
        size, entries = _manifest_size(manifest)
        if size > remaining_bytes or entries > remaining_entries:
            public["deferred"] += 1
            continue
        try:
            if validate_photos:
                manifest = validate_snapshot(photo)
            if manifest["created_at"] != created or _identity(photo) != identity:
                raise ValueError("snapshot_retention_photo_changed")
        except (OSError, ValueError):
            public["deferred"] += 1
            continue
        remaining_bytes -= size
        remaining_entries -= entries
        row = {
            "id": photo_id, "photo": photo, "identity": identity, "created_at": created,
            "bytes": size, "entries": entries, "references": references,
            "retention": retention, "finalize": False,
        }
        candidates.append(row)
        public["candidates"].append({
            "id": photo_id, "created_at": created, "bytes": size,
            "references": len(references), "finalize": False,
        })
    return public, candidates


def plan_photo_retention(root: Path, *, now: float | None = None,
                         validate_photos: bool = True) -> dict:
    from . import updater
    root = _absolute(root)
    if root != _absolute(updater.install_root()):
        raise ValueError("snapshot_retention_root_mismatch")
    stamp = time.time() if now is None else now
    try:
        public, _ = _evaluate(root, stamp, validate_photos=validate_photos)
        return public
    except (OSError, ValueError):
        return {"schema": _SCHEMA, "now": stamp, "candidates": [], "protected": 0,
                "recent": 0, "deferred": 1, "already_collected": 0,
                "unreferenced": "preserved", "consistency": "unlocked_observation",
                "reason": "journal_invalid"}


def _read_retention(path: Path) -> dict:
    value, _ = _read_json_entry(path.parent, Path(path.name),
                                limit=_MAX_RETENTION_JOURNAL,
                                code="snapshot_retention_journal_invalid")
    required = {"schema", "id", "state", "photo", "identity", "created_at"}
    if (type(value) is not dict or not required <= set(value)
            or not set(value) <= required | {"bytes", "entries"}
            or value["schema"] != _SCHEMA or value["state"] not in {"planned", "complete"}
            or type(value["id"]) is not str or type(value["photo"]) is not str
            or type(value["identity"]) is not dict
            or set(value["identity"]) != {"dev", "ino"}
            or any(type(value["identity"][key]) is not int or value["identity"][key] < 0
                   for key in ("dev", "ino"))
            or type(value["created_at"]) not in (int, float)):
        raise ValueError("snapshot_retention_journal_invalid")
    return value


def _ensure_retention(candidate: dict) -> dict:
    path = candidate["retention"]
    if path.exists() or path.is_symlink():
        record = _read_retention(path)
        if (record["id"] != candidate["id"] or record["state"] != "planned"
                or Path(record["photo"]) != candidate.get("photo")
                or record["identity"] != candidate.get("identity")
                or record["created_at"] != candidate.get("created_at")):
            raise ValueError("snapshot_retention_journal_invalid")
        return record
    record = {
        "schema": _SCHEMA, "id": candidate["id"], "state": "planned",
        "photo": str(candidate.get("photo")), "identity": candidate.get("identity"),
        "created_at": candidate.get("created_at"),
    }
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    _write_journal(path, record, exclude=True, limit=_MAX_RETENTION_JOURNAL)
    return record


def _fresh_references(root: Path, candidate: dict) -> list[dict]:
    rows = []
    for reference in candidate["references"]:
        record = _read_reference(reference["journal"], reference["kind"], root)
        if record["photo_id"] != candidate["id"]:
            raise ValueError("snapshot_retention_journal_invalid")
        state = record["state"]
        if state in _ACTIVE or state not in _TERMINAL | {"photo_verified"}:
            raise ValueError("snapshot_retention_active_operation")
        rows.append({"journal": reference["journal"], "kind": reference["kind"],
                     "record": record})
    return rows


def _apply_candidate(root: Path, candidate: dict) -> tuple[int, int]:
    retention = _ensure_retention(candidate)
    references = _fresh_references(root, candidate)
    if candidate["finalize"]:
        if _identity(_photo(root, candidate["id"])) is not None:
            raise ValueError("snapshot_retention_photo_changed")
        if any(ref["record"].get("photo_expired") is not True for ref in references):
            raise ValueError("snapshot_retention_journal_invalid")
        retention["state"] = "complete"
        _write_journal(candidate["retention"], retention, limit=_MAX_RETENTION_JOURNAL)
        return 0, 0
    photo = candidate["photo"]
    if validate_snapshot(photo)["created_at"] != candidate["created_at"] \
            or _identity(photo) != candidate["identity"]:
        raise ValueError("snapshot_retention_photo_changed")
    for reference in references:
        record = reference["record"]
        if record.get("photo_expired") is not True:
            record["photo_expired"] = True
            _write_reference(reference["journal"], reference["kind"], record)
    references = _fresh_references(root, candidate)
    if any(ref["record"].get("photo_expired") is not True for ref in references):
        raise ValueError("snapshot_retention_journal_invalid")
    manifest = validate_snapshot(photo)
    if manifest["created_at"] != candidate["created_at"] \
            or _identity(photo) != candidate["identity"]:
        raise ValueError("snapshot_retention_photo_changed")
    if not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("snapshot_retention_cleanup_unsupported")
    store = _open_directory(photo.parent)
    try:
        info = os.stat(photo.name, dir_fd=store, follow_symlinks=False)
        if ((info.st_dev, info.st_ino) != (candidate["identity"]["dev"],
                                          candidate["identity"]["ino"])
                or not stat.S_ISDIR(info.st_mode)):
            raise ValueError("snapshot_retention_photo_changed")
        shutil.rmtree(photo.name, dir_fd=store)
        os.fsync(store)
    finally:
        os.close(store)
    retention["state"] = "complete"
    retention["bytes"] = candidate["bytes"]
    retention["entries"] = candidate["entries"]
    _write_journal(candidate["retention"], retention, limit=_MAX_RETENTION_JOURNAL)
    return 1, candidate["bytes"]


def collect_expired_photos(root: Path, *, now: float | None = None,
                           apply: bool = False) -> dict:
    from . import updater
    from .updater_runtime_use import collection_lease
    root = _absolute(root)
    if root != _absolute(updater.install_root()):
        raise ValueError("snapshot_retention_root_mismatch")
    if type(apply) is not bool:
        raise ValueError("snapshot_retention_apply_invalid")
    stamp = time.time() if now is None else now
    if not apply:
        return plan_photo_retention(root, now=stamp)
    with updater._exclusive_updater_lock(root), updater._trusted_package_lease(), \
            collection_lease(root, updater._plugin_packages_root()):
        public, candidates = _evaluate(root, stamp)
        public["consistency"] = "locked"
        removed = 0
        bytes_removed = 0
        for candidate in candidates:
            try:
                count, size = _apply_candidate(root, candidate)
            except (OSError, ValueError):
                public["deferred"] += 1
                break
            removed += count
            bytes_removed += size
        public["removed"] = removed
        public["bytes_removed"] = bytes_removed
        return public
