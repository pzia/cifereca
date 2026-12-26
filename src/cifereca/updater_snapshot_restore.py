"""Active-functional package restoration on isolated #8771 fixtures.

The caller holds the updater/package/runtime leases. Only the exact managed
set is replaced, through the existing legacy package restoration authority.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from .updater_snapshot import (
    _absolute, _Budget, _inventory, _open_directory, _open_file, _read_json_entry,
    _rename_noreplace, _safe_component, _technical_config_row, _write_all,
    materialize_snapshot, validate_snapshot,
)
from .updater_snapshot_runtime import _restored_rows
from .updater_snapshot_transaction import _cleanup_owned_stage, _write_journal

_SCHEMA = 1
_MAX_JOURNAL_BYTES = 16 * 1024 ** 2
_STATES = {"preparing", "restoring", "verification_failed", "complete"}
_ID = re.compile(r"^[0-9a-f]{32}$")
_ABSENT = {"exists": False, "active": None, "versions": [], "sha256": None, "files": {}}


def _package_ids(value: Iterable[str]) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError("snapshot_restore_scope_invalid")
    rows = list(value)
    if (any(type(row) is not str for row in rows) or len(set(rows)) != len(rows)):
        raise ValueError("snapshot_restore_scope_invalid")
    for row in rows:
        _safe_component(row, "snapshot_restore_scope_invalid", package=True)
    return sorted(rows)


def _identities(root: Path, package_ids: list[str]) -> dict:
    root = _absolute(root)
    fd = _open_directory(root)
    os.close(fd)
    budget = _Budget()
    result = {}
    for package_id in package_ids:
        package = root / package_id
        try:
            info = os.stat(package, follow_symlinks=False)
        except FileNotFoundError:
            result[package_id] = dict(_ABSENT)
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("snapshot_restore_package_invalid")
        rows = _inventory(package, budget=budget)
        if any("/" not in name and name == "versions" for name in rows):
            raise ValueError("snapshot_legacy_packages_unsupported")
        from .updater import _package_identity_at
        identity = _package_identity_at(package_id, package)
        files = {name: row["sha256"] for name, row in rows.items()
                 if row.get("kind") == "file"}
        versions = sorted(name for name, row in rows.items()
                          if "/" not in name and row.get("kind") == "directory")
        if identity["files"] != files or identity["versions"] != versions:
            raise ValueError("snapshot_source_changed")
        result[package_id] = identity
    return result


def capture_managed_identities(package_root: Path, managed_packages: Iterable[str]) -> dict:
    """Capture bounded full current identities for post-update comparison."""
    return _identities(package_root, _package_ids(managed_packages))


def _technical_identity(path: Path) -> dict:
    path = _absolute(path)
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return {"exists": False, "row": None}
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("snapshot_restore_technical_invalid")
    return {"exists": True, "row": _technical_config_row(path)}


def capture_technical_identity(path: Path) -> dict:
    """Capture one bounded plugins-state.json identity, including absence."""
    return _technical_identity(path)


def _valid_technical_identity(value) -> bool:
    if (type(value) is not dict or set(value) != {"exists", "row"}
            or type(value["exists"]) is not bool):
        return False
    if not value["exists"]:
        return value["row"] is None
    row = value["row"]
    return (type(row) is dict and set(row) == {"kind", "mode", "size", "sha256"}
            and row["kind"] == "file" and type(row["mode"]) is int
            and type(row["size"]) is int and row["size"] >= 0
            and type(row["sha256"]) is str and len(row["sha256"]) == 64)


def _valid_identity(value) -> bool:
    if (type(value) is not dict
            or set(value) != {"exists", "active", "versions", "sha256", "files"}
            or type(value["exists"]) is not bool or type(value["versions"]) is not list
            or type(value["files"]) is not dict):
        return False
    if not value["exists"]:
        return value == _ABSENT
    return (type(value["active"]) is str or value["active"] is None) and (
        type(value["sha256"]) is str and len(value["sha256"]) == 64)


def _write(journal: Path, record: dict, *, exclude: bool = False) -> None:
    _write_journal(journal, record, exclude=exclude, limit=_MAX_JOURNAL_BYTES)


def _read(journal: Path) -> dict:
    value, _ = _read_json_entry(
        journal.parent, Path(journal.name), limit=_MAX_JOURNAL_BYTES,
        code="snapshot_restore_journal_invalid")
    required = {"schema", "id", "before", "before_id", "root", "stage", "work_stage",
                "managed", "after", "state"}
    optional = {"stage_identity", "before_identities", "technical_config",
                "technical_after", "technical_temporary", "technical_temporary_identity"}
    if (type(value) is not dict or not required <= set(value)
            or not set(value) <= required | optional
            or value["schema"] != _SCHEMA or type(value["id"]) is not str
            or _ID.fullmatch(value["id"]) is None
            or type(value["before_id"]) is not str
            or _ID.fullmatch(value["before_id"]) is None
            or value["state"] not in _STATES):
        raise ValueError("snapshot_restore_journal_invalid")
    for key in ("before", "root", "stage", "work_stage"):
        if (type(value[key]) is not str or not Path(value[key]).is_absolute()
                or ".." in Path(value[key]).parts or "\x00" in value[key]):
            raise ValueError("snapshot_restore_journal_invalid")
    if (Path(value["stage"]).parent != journal.parent
            or Path(value["stage"]).name != f".restore-{value['id']}"
            or Path(value["work_stage"]).parent != journal.parent
            or re.fullmatch(r"\.restore-[0-9a-f]{32}", Path(value["work_stage"]).name) is None
            or value["work_stage"] == value["stage"]):
        raise ValueError("snapshot_restore_journal_invalid")
    for key in ("technical_config", "technical_temporary"):
        if key in value and (type(value[key]) is not str
                             or not Path(value[key]).is_absolute()
                             or ".." in Path(value[key]).parts or "\x00" in value[key]):
            raise ValueError("snapshot_restore_journal_invalid")
    if "technical_after" in value and not _valid_technical_identity(value["technical_after"]):
        raise ValueError("snapshot_restore_journal_invalid")
    if "technical_temporary_identity" in value:
        identity = value["technical_temporary_identity"]
        if (type(identity) is not dict or set(identity) != {"dev", "ino"}
                or any(type(identity[key]) is not int or identity[key] < 0
                       for key in ("dev", "ino"))):
            raise ValueError("snapshot_restore_journal_invalid")
    try:
        managed = _package_ids(value["managed"])
    except (TypeError, ValueError):
        raise ValueError("snapshot_restore_journal_invalid") from None
    if managed != value["managed"] or type(value["after"]) is not dict:
        raise ValueError("snapshot_restore_journal_invalid")
    if set(value["after"]) != set(managed) or any(
            not _valid_identity(value["after"][package_id]) for package_id in managed):
        raise ValueError("snapshot_restore_journal_invalid")
    if "stage_identity" in value:
        identity = value["stage_identity"]
        if (type(identity) is not dict or set(identity) != {"dev", "ino"}
                or any(type(identity[key]) is not int or identity[key] < 0
                       for key in ("dev", "ino"))):
            raise ValueError("snapshot_restore_journal_invalid")
    if (value["state"] == "preparing") == ("before_identities" in value):
        raise ValueError("snapshot_restore_journal_invalid")
    if value["state"] in {"restoring", "complete"} and "stage_identity" not in value:
        raise ValueError("snapshot_restore_journal_invalid")
    if "before_identities" in value:
        before = value["before_identities"]
        if (type(before) is not dict or set(before) != set(managed)
                or any(not _valid_identity(before[package_id]) for package_id in managed)):
            raise ValueError("snapshot_restore_journal_invalid")
    return value


def _validate_scope(journal: Path, record: dict) -> None:
    before = Path(record["before"])
    root = Path(record["root"])
    stage = Path(record["stage"])
    work = Path(record["work_stage"])
    if (journal.is_relative_to(before) or journal.is_relative_to(root)
            or journal.is_relative_to(stage) or stage.is_relative_to(journal)
            or journal.is_relative_to(work) or work.is_relative_to(journal)
            or root.is_relative_to(before) or before.is_relative_to(root)
            or stage.is_relative_to(before) or before.is_relative_to(stage)
            or stage.is_relative_to(root) or root.is_relative_to(stage)
            or work.is_relative_to(before) or before.is_relative_to(work)
            or work.is_relative_to(root) or root.is_relative_to(work)
            or work.is_relative_to(stage) or stage.is_relative_to(work)):
        raise ValueError("snapshot_restore_overlap")
    from . import updater
    if updater._plugin_packages_root() != root:
        raise ValueError("snapshot_restore_root_mismatch")


def _manifest(record: dict, python: Path | None) -> dict:
    manifest = validate_snapshot(Path(record["before"]), python=python)
    if manifest["id"] != record["before_id"] or "managed_packages" not in manifest:
        raise ValueError("snapshot_restore_photo_invalid")
    if set(manifest["managed_packages"]) != set(record["managed"]):
        raise ValueError("snapshot_restore_scope_invalid")
    qualification = manifest.get("qualification")
    if (not isinstance(qualification, dict) or qualification.get("mode") != "static"
            or type(qualification.get("enabled")) is not list):
        raise ValueError("snapshot_qualification_required")
    return manifest


def _has_technical(manifest: dict) -> bool:
    return "technical" in manifest["trees"] or "technical_config" in manifest


def _validate_technical(record: dict, manifest: dict) -> Path | None:
    fields = {"technical_config", "technical_after", "technical_temporary",
              "technical_temporary_identity"}
    if not _has_technical(manifest):
        if fields & set(record):
            raise ValueError("snapshot_restore_journal_invalid")
        return None
    if not {"technical_config", "technical_after", "technical_temporary"} <= set(record):
        raise ValueError("snapshot_restore_technical_required")
    from .paths import config_dir
    path = _absolute(Path(record["technical_config"]))
    temporary = _absolute(Path(record["technical_temporary"]))
    if (path != _absolute(config_dir(create=False) / "plugins-state.json")
            or temporary.parent != path.parent
            or temporary.name != f".plugins-state.json.{record['id']}.tmp"):
        raise ValueError("snapshot_restore_technical_invalid")
    for other in (Path(record["before"]), Path(record["root"]), Path(record["stage"]),
                  Path(record["work_stage"])):
        if path.is_relative_to(other) or other.is_relative_to(path):
            raise ValueError("snapshot_restore_overlap")
    return path


def _receipt(record: dict) -> dict:
    return {"schema": _SCHEMA, "id": record["id"], "state": "complete",
            "snapshot": record["before_id"], "managed_count": len(record["managed"])}


def _materialize(journal: Path, record: dict, manifest: dict, python: Path | None) -> None:
    stage = Path(record["stage"])
    work = Path(record["work_stage"])

    def after_create(created: Path, info: os.stat_result) -> None:
        if created != work:
            raise ValueError("snapshot_restore_staging_invalid")
        record["stage_identity"] = {"dev": info.st_dev, "ino": info.st_ino}
        _write(journal, record)

    materialize_snapshot(Path(record["before"]), stage, python=python,
                         _stage_name=work.name, _after_create=after_create)
    _restored_rows(stage / "core", stage / "plugins", manifest, python,
                   stage / "technical")
    record["before_identities"] = _identities(stage / "plugins", record["managed"])
    record["state"] = "restoring"
    _write(journal, record)


def _before_technical(record: dict, manifest: dict) -> dict | None:
    state = manifest.get("technical_config")
    if state is not None and state["exists"] is False:
        return {"exists": False, "row": None}
    if "technical" not in manifest["trees"]:
        return None
    return {"exists": True, "row": manifest["trees"]["technical"]["plugins-state.json"]}


def _check_technical_current(record: dict, manifest: dict, *, allow_before: bool) -> None:
    path = _validate_technical(record, manifest)
    if path is None:
        return
    current = _technical_identity(path)
    before = _before_technical(record, manifest)
    if current != record["technical_after"] and not (allow_before and current == before):
        raise ValueError("snapshot_restore_state_changed")


def _remove_technical_temporary(record: dict, manifest: dict) -> None:
    path = _validate_technical(record, manifest)
    if path is None:
        return
    temporary = Path(record["technical_temporary"])
    try:
        info = os.stat(temporary, follow_symlinks=False)
    except FileNotFoundError:
        return
    identity = record.get("technical_temporary_identity")
    if (identity is None or not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (identity["dev"], identity["ino"])):
        raise ValueError("snapshot_restore_technical_temporary_invalid")
    parent = _open_directory(temporary.parent)
    try:
        os.unlink(temporary.name, dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)


def _read_exact_file(path: Path, row: dict) -> bytes:
    fd = _open_file(path)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_size != row["size"]
                or stat.S_IMODE(info.st_mode) != row["mode"]):
            raise ValueError("snapshot_restore_technical_invalid")
        chunks = []
        remaining = info.st_size
        while remaining:
            data = os.read(fd, min(1024 * 1024, remaining))
            if not data:
                raise ValueError("snapshot_restore_technical_invalid")
            chunks.append(data)
            remaining -= len(data)
        if os.read(fd, 1):
            raise ValueError("snapshot_restore_technical_invalid")
        payload = b"".join(chunks)
        if hashlib.sha256(payload).hexdigest() != row["sha256"]:
            raise ValueError("snapshot_restore_technical_invalid")
        return payload
    finally:
        os.close(fd)


def _restore_technical(journal: Path, record: dict, manifest: dict) -> None:
    path = _validate_technical(record, manifest)
    if path is None:
        return
    _remove_technical_temporary(record, manifest)
    before = _before_technical(record, manifest)
    if _technical_identity(path) == before:
        if "technical_temporary_identity" in record:
            record.pop("technical_temporary_identity")
            _write(journal, record)
        return
    if _technical_identity(path) != record["technical_after"]:
        raise ValueError("snapshot_restore_state_changed")
    temporary = Path(record["technical_temporary"])
    if before["exists"] is False:
        if "technical_temporary_identity" not in record:
            info = os.stat(path, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("snapshot_restore_technical_invalid")
            record["technical_temporary_identity"] = {
                "dev": info.st_dev, "ino": info.st_ino,
            }
            _write(journal, record)
        parent = _open_directory(path.parent)
        try:
            current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            identity = record["technical_temporary_identity"]
            if ((current.st_dev, current.st_ino) != (identity["dev"], identity["ino"])
                    or not stat.S_ISREG(current.st_mode)):
                raise ValueError("snapshot_restore_state_changed")
            _rename_noreplace(parent, path.name, temporary.name,
                              "snapshot_restore_technical_temporary_invalid")
            os.fsync(parent)
        finally:
            os.close(parent)
        if _technical_identity(path) != before:
            raise ValueError("snapshot_restore_verification_failed")
        _remove_technical_temporary(record, manifest)
        record.pop("technical_temporary_identity", None)
        _write(journal, record)
        return
    row = before["row"]
    payload = _read_exact_file(Path(record["stage"]) / "technical/plugins-state.json", row)
    parent = _open_directory(path.parent)
    fd = None
    created = False
    try:
        fd = os.open(temporary.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=parent)
        created = True
        info = os.fstat(fd)
        record["technical_temporary_identity"] = {"dev": info.st_dev, "ino": info.st_ino}
        _write(journal, record)
        _write_all(fd, payload)
        os.fchmod(fd, row["mode"])
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(temporary.name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        created = False
        os.fsync(parent)
    finally:
        if fd is not None:
            os.close(fd)
        if created:
            try:
                os.unlink(temporary.name, dir_fd=parent)
            except FileNotFoundError:
                pass
        os.close(parent)
    if _technical_identity(path) != before:
        raise ValueError("snapshot_restore_verification_failed")
    record.pop("technical_temporary_identity", None)
    _write(journal, record)


def _check_destinations(record: dict) -> None:
    root = _open_directory(Path(record["root"]))
    try:
        for package_id in record["managed"]:
            try:
                info = os.stat(package_id, dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("snapshot_restore_state_changed")
    finally:
        os.close(root)


def _restore(journal: Path, record: dict, manifest: dict, python: Path | None) -> dict:
    from . import updater
    _check_destinations(record)
    _check_technical_current(record, manifest, allow_before=True)
    stage = Path(record["stage"])
    packages = {package_id: {
        "before": record["before_identities"][package_id],
        "after": record["after"][package_id],
    } for package_id in record["managed"]}
    try:
        updater._restore_transaction_packages(stage, {"packages": packages})
        current = _identities(Path(record["root"]), record["managed"])
        if current != record["before_identities"]:
            raise ValueError("snapshot_restore_verification_failed")
        _restore_technical(journal, record, manifest)
    except ValueError:
        record["state"] = "verification_failed"
        _write(journal, record)
        raise
    except Exception:
        record["state"] = "restoring"
        _write(journal, record)
        raise
    record["state"] = "complete"
    _write(journal, record)
    _cleanup_owned_stage(record, manifest, python)
    return _receipt(record)


def begin_active_functional_restore(before_photo: Path, package_root: Path, journal: Path, *,
                                    managed_packages: Iterable[str], expected_after: Mapping | None = None,
                                    technical_config: Path | None = None,
                                    expected_technical_after: Mapping | None = None,
                                    python: Path | None = None) -> dict:
    """Replace exactly the managed set from a qualified active-only photo."""
    before_photo, package_root, journal = (
        _absolute(path) for path in (before_photo, package_root, journal))
    managed = _package_ids(managed_packages)
    identifier = uuid4().hex
    work_identifier = uuid4().hex
    record = {"schema": _SCHEMA, "id": identifier, "before": str(before_photo),
              "before_id": "", "root": str(package_root),
              "stage": str(journal.parent / f".restore-{identifier}"),
              "work_stage": str(journal.parent / f".restore-{work_identifier}"),
              "managed": managed, "after": {}, "state": "preparing"}
    _validate_scope(journal, record)
    manifest = validate_snapshot(before_photo, python=python)
    record["before_id"] = manifest["id"]
    manifest = _manifest(record, python)
    if set(manifest["managed_packages"]) != set(managed):
        raise ValueError("snapshot_restore_scope_invalid")
    if _has_technical(manifest):
        if technical_config is None:
            raise ValueError("snapshot_restore_technical_required")
        path = _absolute(technical_config)
        record["technical_config"] = str(path)
        record["technical_after"] = _technical_identity(path)
        record["technical_temporary"] = str(
            path.parent / f".plugins-state.json.{identifier}.tmp")
        _validate_technical(record, manifest)
        if (expected_technical_after is not None
                and dict(expected_technical_after) != record["technical_after"]):
            raise ValueError("snapshot_restore_state_changed")
    elif technical_config is not None or expected_technical_after is not None:
        raise ValueError("snapshot_restore_technical_invalid")
    if journal.exists() or journal.is_symlink():
        raise ValueError("snapshot_restore_journal_exists")
    stage = Path(record["stage"])
    work = Path(record["work_stage"])
    if any(path.exists() or path.is_symlink() for path in (stage, work)):
        raise ValueError("snapshot_restore_staging_exists")
    if ("technical_temporary" in record
            and (Path(record["technical_temporary"]).exists()
                 or Path(record["technical_temporary"]).is_symlink())):
        raise ValueError("snapshot_restore_technical_temporary_invalid")
    current = _identities(package_root, managed)
    if expected_after is not None and (dict(expected_after) != current):
        raise ValueError("snapshot_restore_state_changed")
    record["after"] = current
    _write(journal, record, exclude=True)
    _materialize(journal, record, manifest, python)
    return _restore(journal, record, manifest, python)


def recover_active_functional_restore(journal: Path, *, python: Path | None = None) -> dict:
    """Replay one owned restoration without widening its managed scope."""
    journal = _absolute(journal)
    record = _read(journal)
    _validate_scope(journal, record)
    manifest = _manifest(record, python)
    _validate_technical(record, manifest)
    if record["state"] == "verification_failed":
        raise ValueError("snapshot_restore_verification_failed")
    if record["state"] == "complete":
        current = _identities(Path(record["root"]), record["managed"])
        if current != record["before_identities"]:
            raise ValueError("snapshot_restore_verification_failed")
        technical = _validate_technical(record, manifest)
        if technical is not None and _technical_identity(technical) != _before_technical(record, manifest):
            raise ValueError("snapshot_restore_verification_failed")
        _remove_technical_temporary(record, manifest)
        stage = Path(record["stage"])
        if stage.exists() or stage.is_symlink():
            _cleanup_owned_stage(record, manifest, python)
        return _receipt(record)
    if record["state"] == "preparing":
        current = _identities(Path(record["root"]), record["managed"])
        if current != record["after"]:
            raise ValueError("snapshot_restore_state_changed")
        _check_technical_current(record, manifest, allow_before=False)
        for key in ("work_stage", "stage"):
            stage = Path(record[key])
            if stage.exists() or stage.is_symlink():
                _cleanup_owned_stage(dict(record, stage=str(stage)), manifest, python)
        _materialize(journal, record, manifest, python)
        return _restore(journal, record, manifest, python)
    stage = Path(record["stage"])
    try:
        _restored_rows(stage / "core", stage / "plugins", manifest, python,
                       stage / "technical")
    except ValueError as error:
        raise ValueError("snapshot_restore_staging_invalid") from error
    if _identities(stage / "plugins", record["managed"]) != record["before_identities"]:
        raise ValueError("snapshot_restore_journal_invalid")
    return _restore(journal, record, manifest, python)
