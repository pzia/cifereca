"""Coordinated Core/package/technical rollback on explicitly marked fixtures."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from .paths import config_dir
from .updater_snapshot import (
    WINDOW_SECONDS, _Budget, _absolute, _inventory, _open_directory,
    _read_json_entry, create_snapshot, validate_snapshot,
)
from .updater_snapshot_transaction import _write_journal
from .updater_snapshot_runtime import _smoke_result
from . import updater_snapshot_core_restore as core_restore
from . import updater_snapshot_restore as package_restore

_SCHEMA = 2
_MAX_JOURNAL_BYTES = 16 * 1024 ** 2
_ID = re.compile(r"^[0-9a-f]{32}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_PREPARED_STATES = {"prepared", "applying"}
_AFTER_STATES = {
    "applied", "update_failed", "rolling_back", "core_restoring",
    "packages_restoring", "links_restoring", "smoke_pending",
    "rolled_back", "update_failed_restored", "restoration_incomplete",
    "abandoned_before_activation",
}
_FINAL_STATES = {"rolled_back", "update_failed_restored"}
_ACTIVE_STATES = {
    "rolling_back", "core_restoring", "packages_restoring", "links_restoring",
    "smoke_pending",
}


def _encoded(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _digest(value) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def _valid_digest(value) -> bool:
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _compact_core(identity: dict | None) -> dict:
    if identity is None:
        return {"exists": False}
    return {
        "exists": True,
        "dev": identity["dev"],
        "ino": identity["ino"],
        "mode": identity["mode"],
        "rows_sha256": _digest(identity["rows"]),
    }


def _valid_compact_core(value, *, allow_absent: bool) -> bool:
    if type(value) is not dict or type(value.get("exists")) is not bool:
        return False
    if not value["exists"]:
        return allow_absent and value == {"exists": False}
    return (set(value) == {"exists", "dev", "ino", "mode", "rows_sha256"}
            and all(type(value[key]) is int and value[key] >= 0
                    for key in ("dev", "ino", "mode"))
            and value["mode"] <= 0o7777 and _valid_digest(value["rows_sha256"]))


def _capture_core(target: Path, python: Path | None) -> dict | None:
    try:
        info = os.stat(target, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("snapshot_transaction_state_changed") from None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("snapshot_transaction_state_changed")
    try:
        return core_restore.capture_core_identity(target, python=python)
    except (OSError, ValueError):
        raise ValueError("snapshot_transaction_state_changed") from None


def _capture_link(path: Path) -> dict:
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return {"exists": False, "raw": None, "target": None}
    except OSError:
        raise ValueError("snapshot_transaction_state_changed") from None
    if not stat.S_ISLNK(info.st_mode):
        raise ValueError("snapshot_transaction_state_changed")
    try:
        raw = os.readlink(path)
        candidate = Path(raw)
        target = (path.parent / candidate).resolve() if not candidate.is_absolute() \
            else candidate.resolve()
    except (OSError, RuntimeError):
        raise ValueError("snapshot_transaction_state_changed") from None
    return {
        "exists": True, "dev": info.st_dev, "ino": info.st_ino,
        "raw": raw, "target": str(target),
    }


def _valid_link(value) -> bool:
    if type(value) is not dict or type(value.get("exists")) is not bool:
        return False
    if not value["exists"]:
        return value == {"exists": False, "raw": None, "target": None}
    return (set(value) == {"exists", "dev", "ino", "raw", "target"}
            and all(type(value[key]) is int and value[key] >= 0 for key in ("dev", "ino"))
            and type(value["raw"]) is str and "\x00" not in value["raw"]
            and type(value["target"]) is str and Path(value["target"]).is_absolute())


def _valid_links(value) -> bool:
    return (type(value) is dict and set(value) == {"current", "previous"}
            and all(_valid_link(value[name]) for name in ("current", "previous")))


def _same_link_state(actual: dict, expected: dict) -> bool:
    return all(actual.get(key) == expected.get(key) for key in ("exists", "raw", "target"))


def _capture_links(root: Path) -> dict:
    return {name: _capture_link(root / name) for name in ("current", "previous")}


def _capture_unmanaged(root: Path, managed: list[str]) -> dict:
    rows = _inventory(root, budget=_Budget())
    excluded = set(managed)
    return {name: row for name, row in rows.items() if name.split("/", 1)[0] not in excluded}


def _capture_after(record: dict, python: Path | None) -> dict:
    root = Path(record["root"])
    package_root = Path(record["package_root"])
    managed = record["managed"]
    return {
        "core": _capture_core(Path(record["target"]), python),
        "packages": package_restore.capture_managed_identities(package_root, managed),
        "unmanaged": _capture_unmanaged(package_root, managed),
        "technical": package_restore.capture_technical_identity(
            Path(record["technical_config"])),
        "links": _capture_links(root),
    }


def _compact_packages(identities: dict) -> dict:
    return {package_id: _digest(identity) for package_id, identity in identities.items()}


def _require_package_after(record: dict, evidence: dict) -> None:
    if (_compact_packages(evidence["packages"]) != record["packages_after"]
            or _digest(evidence["unmanaged"]) != record["unmanaged_after"]
            or evidence["technical"] != record["technical_after"]):
        raise ValueError("snapshot_transaction_state_changed")


def _require_after(record: dict, evidence: dict) -> None:
    if (_compact_core(evidence["core"]) != record["core_after"]
            or evidence["links"] != record["links_after"]):
        raise ValueError("snapshot_transaction_state_changed")
    _require_package_after(record, evidence)


def _require_before(record: dict, evidence: dict) -> None:
    required = {"packages_before", "unmanaged_before", "technical_before"}
    if not required <= set(record):
        raise ValueError("snapshot_transaction_update_recovery_required")
    if (_compact_core(evidence["core"]) != record["core_before"]
            or _compact_packages(evidence["packages"]) != record["packages_before"]
            or _digest(evidence["unmanaged"]) != record["unmanaged_before"]
            or evidence["technical"] != record["technical_before"]
            or evidence["links"] != record["links_before"]):
        raise ValueError("snapshot_transaction_state_changed")


def _write(journal: Path, record: dict, *, exclude: bool = False) -> None:
    _write_journal(journal, record, exclude=exclude, limit=_MAX_JOURNAL_BYTES)


def _valid_runtime(value, photo_id: str) -> bool:
    required = {"schema", "snapshot", "qualification_sha256", "enabled",
                "core_ready", "plugins_ready"}
    return (type(value) is dict and set(value) in (required, required | {"desktop_ready"})
            and type(value["schema"]) is int and value["schema"] == 1
            and value["snapshot"] == photo_id
            and _valid_digest(value["qualification_sha256"])
            and type(value["enabled"]) is list
            and all(type(plugin_id) is str for plugin_id in value["enabled"])
            and value["core_ready"] is True and value["plugins_ready"] is True
            and ("desktop_ready" not in value or type(value["desktop_ready"]) is bool))


def _read(journal: Path) -> dict:
    value, _ = _read_json_entry(
        journal.parent, Path(journal.name), limit=_MAX_JOURNAL_BYTES,
        code="snapshot_transaction_journal_invalid")
    base = {
        "schema", "id", "state", "root", "photo", "photo_id", "target", "release",
        "package_root", "technical_config", "managed", "core_before", "links_before",
        "created_at",
    }
    after = {"core_after", "core_mode", "packages_after", "unmanaged_after",
             "technical_after", "links_after"}
    optional = after | {
        "runtime", "update_failed", "link_temporary", "operation_started_at",
        "packages_before", "unmanaged_before", "technical_before", "photo_expired",
    }
    if (type(value) is not dict or not base <= set(value)
            or not set(value) <= base | optional
            or type(value["schema"]) is not int or value["schema"] not in (1, _SCHEMA)
            or type(value["id"]) is not str or _ID.fullmatch(value["id"]) is None
            or type(value["photo_id"]) is not str
            or _ID.fullmatch(value["photo_id"]) is None
            or type(value["state"]) is not str
            or value["state"] not in _PREPARED_STATES | _AFTER_STATES
            or type(value["created_at"]) not in (int, float)
            or not math.isfinite(value["created_at"]) or value["created_at"] < 0
            or not _valid_compact_core(value["core_before"], allow_absent=False)
            or not _valid_links(value["links_before"])):
        raise ValueError("snapshot_transaction_journal_invalid")
    for key in ("root", "photo", "target", "release", "package_root", "technical_config"):
        if (type(value[key]) is not str or not Path(value[key]).is_absolute()
                or ".." in Path(value[key]).parts or "\x00" in value[key]):
            raise ValueError("snapshot_transaction_journal_invalid")
    try:
        managed = package_restore._package_ids(value["managed"])
    except (TypeError, ValueError):
        raise ValueError("snapshot_transaction_journal_invalid") from None
    if managed != value["managed"]:
        raise ValueError("snapshot_transaction_journal_invalid")
    before_evidence = {"packages_before", "unmanaged_before", "technical_before"}
    if value["schema"] == _SCHEMA and not before_evidence <= set(value):
        raise ValueError("snapshot_transaction_journal_invalid")
    if before_evidence & set(value):
        if (not before_evidence <= set(value)
                or type(value["packages_before"]) is not dict
                or set(value["packages_before"]) != set(managed)
                or any(not _valid_digest(row) for row in value["packages_before"].values())
                or not _valid_digest(value["unmanaged_before"])
                or not package_restore._valid_technical_identity(value["technical_before"])):
            raise ValueError("snapshot_transaction_journal_invalid")
    if value["state"] in _PREPARED_STATES | {"abandoned_before_activation"}:
        if after & set(value):
            raise ValueError("snapshot_transaction_journal_invalid")
    else:
        if (not after <= set(value)
                or not _valid_compact_core(value["core_after"], allow_absent=True)
                or type(value["core_mode"]) is not str
                or value["core_mode"] not in {"verify", "restore_absent", "changed"}
                or type(value["packages_after"]) is not dict
                or set(value["packages_after"]) != set(managed)
                or any(not _valid_digest(row) for row in value["packages_after"].values())
                or not _valid_digest(value["unmanaged_after"])
                or not package_restore._valid_technical_identity(value["technical_after"])
                or not _valid_links(value["links_after"])):
            raise ValueError("snapshot_transaction_journal_invalid")
    if "update_failed" in value and type(value["update_failed"]) is not bool:
        raise ValueError("snapshot_transaction_journal_invalid")
    if "photo_expired" in value and type(value["photo_expired"]) is not bool:
        raise ValueError("snapshot_transaction_journal_invalid")
    if "operation_started_at" in value and (
            type(value["operation_started_at"]) not in (int, float)
            or not math.isfinite(value["operation_started_at"])
            or value["operation_started_at"] < 0):
        raise ValueError("snapshot_transaction_journal_invalid")
    if (value["state"] in _ACTIVE_STATES | _FINAL_STATES | {"restoration_incomplete"}
            and "operation_started_at" not in value):
        raise ValueError("snapshot_transaction_journal_invalid")
    if "runtime" in value and not _valid_runtime(value["runtime"], value["photo_id"]):
        raise ValueError("snapshot_transaction_journal_invalid")
    if (value["state"] in _FINAL_STATES) != ("runtime" in value):
        raise ValueError("snapshot_transaction_journal_invalid")
    if "link_temporary" in value:
        temporary = value["link_temporary"]
        if (type(temporary) is not dict or not set(temporary) <= {"current", "previous"}):
            raise ValueError("snapshot_transaction_journal_invalid")
        for row in temporary.values():
            if (type(row) is not dict or set(row) != {"dev", "ino", "raw"}
                    or any(type(row[key]) is not int or row[key] < 0 for key in ("dev", "ino"))
                    or type(row["raw"]) is not str or "\x00" in row["raw"]):
                raise ValueError("snapshot_transaction_journal_invalid")
    return value


def _validate_paths(journal: Path, record: dict) -> None:
    from . import updater
    root = Path(record["root"])
    photo = Path(record["photo"])
    target = Path(record["target"])
    release = Path(record["release"])
    if (photo.parent != root / "snapshots" or photo.name != record["photo_id"]
            or target.parent != root / "releases" or release.parent != root / "releases"
            or target == release
            or journal.parent.parent != root / "autonomous-transactions"
            or journal.parent.name != record["id"] or journal.name != "transaction.json"
            or Path(record["package_root"]) != _absolute(updater._plugin_packages_root())
            or Path(record["technical_config"]) != _absolute(
                config_dir(create=False) / "plugins-state.json")):
        raise ValueError("snapshot_transaction_journal_invalid")
    descriptor = _open_directory(root)
    os.close(descriptor)


def _child(journal: Path, name: str) -> Path:
    if name not in {"core", "packages"}:
        raise ValueError("snapshot_transaction_journal_invalid")
    return journal.parent / f"{name}.json"


def _state(journal: Path, record: dict, state: str) -> dict:
    record["state"] = state
    _write(journal, record)
    return record


def _receipt(record: dict) -> dict:
    result = {"schema": record["schema"], "id": record["id"], "state": record["state"],
              "snapshot": record["photo_id"]}
    if "runtime" in record:
        result["runtime"] = dict(record["runtime"])
    return result


def prepare_autonomous_transaction(
        root: Path, target: Path, release: Path, *, managed_packages: Iterable[str],
        enabled_plugins: Iterable[str], technical_config: Path,
        python: Path | None = None, now: float | None = None) -> tuple[Path, dict]:
    from . import updater
    root, target, release, technical_config = (
        _absolute(path) for path in (root, target, release, technical_config))
    if root != _absolute(updater.install_root()):
        raise ValueError("snapshot_transaction_root_mismatch")
    managed = package_restore._package_ids(managed_packages)
    identifier = uuid4().hex
    journal = root / "autonomous-transactions" / identifier / "transaction.json"
    core_before = _capture_core(target, python)
    if core_before is None or not release.is_dir() or release.is_symlink():
        raise ValueError("snapshot_transaction_initial_update_unsupported")
    descriptor = _open_directory(release)
    os.close(descriptor)
    links_before = _capture_links(root)
    if not links_before["current"]["exists"] or links_before["current"]["target"] != str(target):
        raise ValueError("snapshot_transaction_state_changed")
    package_root = _absolute(updater._plugin_packages_root())
    packages_before = package_restore.capture_managed_identities(package_root, managed)
    unmanaged_before = _capture_unmanaged(package_root, managed)
    technical_before = package_restore.capture_technical_identity(technical_config)
    store = root / "snapshots"
    store.mkdir(mode=0o700, exist_ok=True)
    journal.parent.mkdir(parents=True, mode=0o700, exist_ok=False)
    photo = create_snapshot(
        store, target, package_root, now=now, python=python,
        active_packages=True, enabled_plugins=enabled_plugins,
        managed_packages=managed, technical_config=technical_config)
    manifest = validate_snapshot(photo, python=python)
    if _digest(manifest["trees"]["core"]) != _digest(core_before["rows"]):
        raise ValueError("snapshot_transaction_core_mismatch")
    if _compact_core(_capture_core(target, python)) != _compact_core(core_before):
        raise ValueError("snapshot_transaction_state_changed")
    if _capture_links(root) != links_before:
        raise ValueError("snapshot_transaction_state_changed")
    if (_compact_packages(package_restore.capture_managed_identities(
            package_root, managed)) != _compact_packages(packages_before)
            or _digest(_capture_unmanaged(package_root, managed)) != _digest(unmanaged_before)
            or package_restore.capture_technical_identity(technical_config) != technical_before):
        raise ValueError("snapshot_transaction_state_changed")
    record = {
        "schema": _SCHEMA, "id": identifier, "state": "prepared", "root": str(root),
        "photo": str(photo), "photo_id": manifest["id"], "target": str(target),
        "release": str(release), "package_root": str(package_root),
        "technical_config": str(technical_config), "managed": managed,
        "core_before": _compact_core(core_before), "links_before": links_before,
        "packages_before": _compact_packages(packages_before),
        "unmanaged_before": _digest(unmanaged_before),
        "technical_before": technical_before,
        "created_at": manifest["created_at"],
    }
    _validate_paths(journal, record)
    _write(journal, record, exclude=True)
    return journal, record


def mark_autonomous_applying(journal: Path) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    _validate_paths(journal, record)
    if record["state"] != "prepared":
        raise ValueError("snapshot_transaction_state_changed")
    return _state(journal, record, "applying")


def complete_autonomous_transaction(journal: Path, *, python: Path | None = None,
                                    update_failed: bool = False,
                                    now: float | None = None) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    _validate_paths(journal, record)
    if record["state"] != "applying" or type(update_failed) is not bool:
        raise ValueError("snapshot_transaction_state_changed")
    evidence = _capture_after(record, python)
    if (not evidence["links"]["current"]["exists"]
            or evidence["links"]["current"]["target"] != record["release"]):
        raise ValueError("snapshot_transaction_state_changed")
    core_after = _compact_core(evidence["core"])
    if core_after == record["core_before"]:
        mode = "verify"
    elif evidence["core"] is None:
        mode = "restore_absent"
    else:
        mode = "changed"
    record.update({
        "core_after": core_after,
        "core_mode": mode,
        "packages_after": _compact_packages(evidence["packages"]),
        "unmanaged_after": _digest(evidence["unmanaged"]),
        "technical_after": evidence["technical"],
        "links_after": evidence["links"],
    })
    if update_failed:
        stamp = time.time() if now is None else now
        if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0):
            raise ValueError("snapshot_transaction_invalid_timestamp")
        record["update_failed"] = True
        record["operation_started_at"] = stamp
    return _state(journal, record, "update_failed" if update_failed else "applied")


def recover_autonomous_update(
        journal: Path, *, python: Path | None = None, now: float | None = None,
        smoke: Callable[[Path, Path], Mapping],
        write_launchers: Callable[[Path, Path | None, Path | None], None]) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    _validate_paths(journal, record)
    if record["state"] == "abandoned_before_activation":
        return _receipt(record)
    if record["state"] == "update_failed":
        if "operation_started_at" not in record:
            raise ValueError("snapshot_transaction_update_recovery_required")
        return rollback_autonomous_transaction(
            journal, python=python, now=record["operation_started_at"],
            smoke=smoke, write_launchers=write_launchers)
    if record["state"] not in _PREPARED_STATES:
        raise ValueError("snapshot_transaction_state_changed")
    evidence = _capture_after(record, python)
    current = evidence["links"]["current"]
    if not current["exists"] or current["target"] != record["release"]:
        _require_before(record, evidence)
        record.pop("operation_started_at", None)
        record.pop("runtime", None)
        _state(journal, record, "abandoned_before_activation")
        return _receipt(record)
    if record["state"] != "applying":
        raise ValueError("snapshot_transaction_state_changed")
    complete_autonomous_transaction(
        journal, python=python, update_failed=True, now=now)
    record = _read(journal)
    return rollback_autonomous_transaction(
        journal, python=python, now=record["operation_started_at"],
        smoke=smoke, write_launchers=write_launchers)


def _restore_core(journal: Path, record: dict, python: Path | None) -> None:
    child = _child(journal, "core")
    def structural_smoke(_: Path) -> dict:
        return {"core_ready": True}
    if child.exists() or child.is_symlink():
        receipt = core_restore.recover_core_restore(
            child, python=python, smoke=structural_smoke)
    else:
        current = _capture_core(Path(record["target"]), python)
        if _compact_core(current) != record["core_after"]:
            raise ValueError("snapshot_transaction_state_changed")
        receipt = core_restore.begin_core_restore(
            Path(record["photo"]), Path(record["target"]), child,
            expected_after=None, python=python, smoke=structural_smoke,
            now=record["operation_started_at"], defer_cleanup=True)
    if receipt["state"] != "complete":
        raise ValueError("snapshot_transaction_core_restore_failed")


def _restore_packages(journal: Path, record: dict, python: Path | None) -> None:
    current_core = _capture_core(Path(record["target"]), python)
    if record["core_mode"] == "verify":
        if _compact_core(current_core) != record["core_before"]:
            raise ValueError("snapshot_transaction_state_changed")
    else:
        core_child = _child(journal, "core")
        core_child_record = core_restore._read(core_child)
        if (core_child_record["state"] != "complete"
                or current_core != core_child_record["before_identity"]):
            raise ValueError("snapshot_transaction_state_changed")
    if _capture_links(Path(record["root"])) != record["links_after"]:
        raise ValueError("snapshot_transaction_state_changed")
    child = _child(journal, "packages")
    if child.exists() or child.is_symlink():
        receipt = package_restore.recover_active_functional_restore(child, python=python)
    else:
        evidence = _capture_after(record, python)
        _require_package_after(record, evidence)
        receipt = package_restore.begin_active_functional_restore(
            Path(record["photo"]), Path(record["package_root"]), child,
            managed_packages=record["managed"], expected_after=evidence["packages"],
            technical_config=Path(record["technical_config"]),
            expected_technical_after=evidence["technical"], python=python)
    if receipt["state"] != "complete":
        raise ValueError("snapshot_transaction_package_restore_failed")


def _remove_stale_link_temporary(journal: Path, record: dict, name: str, root: Path) -> None:
    temporary = record.get("link_temporary", {})
    if name not in temporary:
        return
    path = root / f".{name}.{record['id']}.tmp"
    if path.exists() or path.is_symlink():
        raise ValueError("snapshot_transaction_state_changed")
    temporary.pop(name)
    if not temporary:
        record.pop("link_temporary")
    _write(journal, record)


def _restore_link(journal: Path, record: dict, name: str) -> None:
    root = Path(record["root"])
    path = root / name
    actual = _capture_link(path)
    before = record["links_before"][name]
    if _same_link_state(actual, before):
        _remove_stale_link_temporary(journal, record, name, root)
        return
    if actual != record["links_after"][name]:
        raise ValueError("snapshot_transaction_state_changed")
    parent = _open_directory(root)
    try:
        if not before["exists"]:
            os.unlink(name, dir_fd=parent)
            os.fsync(parent)
            if _capture_link(path)["exists"]:
                raise ValueError("snapshot_transaction_verification_failed")
            return
        temporary = root / f".{name}.{record['id']}.tmp"
        saved = record.get("link_temporary", {}).get(name)
        if temporary.exists() or temporary.is_symlink():
            info = os.stat(temporary, follow_symlinks=False)
            if (saved is None or not stat.S_ISLNK(info.st_mode)
                    or (info.st_dev, info.st_ino) != (saved["dev"], saved["ino"])
                    or os.readlink(temporary) != saved["raw"]):
                raise ValueError("snapshot_transaction_temporary_invalid")
        else:
            if saved is not None:
                raise ValueError("snapshot_transaction_temporary_invalid")
            os.symlink(before["raw"], temporary.name, dir_fd=parent)
            info = os.stat(temporary.name, dir_fd=parent, follow_symlinks=False)
            record.setdefault("link_temporary", {})[name] = {
                "dev": info.st_dev, "ino": info.st_ino, "raw": before["raw"],
            }
            _write(journal, record)
        os.replace(temporary.name, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)
    if not _same_link_state(_capture_link(path), before):
        raise ValueError("snapshot_transaction_verification_failed")
    _remove_stale_link_temporary(journal, record, name, root)


def _restore_links(journal: Path, record: dict,
                   write_launchers: Callable[[Path, Path | None, Path | None], None]) -> None:
    if not callable(write_launchers):
        raise ValueError("snapshot_transaction_launcher_writer_required")
    for name in ("current", "previous"):
        _restore_link(journal, record, name)
    targets = []
    for name in ("current", "previous"):
        row = record["links_before"][name]
        targets.append(Path(row["target"]) if row["exists"] else None)
    write_launchers(Path(record["root"]), targets[0], targets[1])


def _verify_restored(journal: Path, record: dict, python: Path | None) -> dict:
    manifest = validate_snapshot(Path(record["photo"]), python=python)
    current_core = _capture_core(Path(record["target"]), python)
    if current_core is None or _digest(current_core["rows"]) != _digest(manifest["trees"]["core"]):
        raise ValueError("snapshot_transaction_verification_failed")
    if record["core_mode"] == "verify":
        if _compact_core(current_core) != record["core_before"]:
            raise ValueError("snapshot_transaction_verification_failed")
    elif record["core_mode"] == "restore_absent":
        child = _child(journal, "core")
        child_record = core_restore._read(child)
        core_restore._validate_scope(child, child_record)
        if (child_record["state"] != "complete"
                or current_core != child_record["before_identity"]):
            raise ValueError("snapshot_transaction_verification_failed")
    else:
        raise ValueError("snapshot_transaction_verification_failed")
    child = _child(journal, "packages")
    child_record = package_restore._read(child)
    package_restore._validate_scope(child, child_record)
    if child_record["state"] != "complete" or package_restore._identities(
            Path(record["package_root"]), record["managed"]) != child_record["before_identities"]:
        raise ValueError("snapshot_transaction_verification_failed")
    expected_technical = package_restore._before_technical(child_record, manifest)
    if package_restore.capture_technical_identity(
            Path(record["technical_config"])) != expected_technical:
        raise ValueError("snapshot_transaction_verification_failed")
    if _digest(_capture_unmanaged(
            Path(record["package_root"]), record["managed"])) != record["unmanaged_after"]:
        raise ValueError("snapshot_transaction_verification_failed")
    links = _capture_links(Path(record["root"]))
    if any(not _same_link_state(links[name], record["links_before"][name])
           for name in ("current", "previous")):
        raise ValueError("snapshot_transaction_verification_failed")
    return manifest


def _combined_smoke(journal: Path, record: dict, python: Path | None,
                    smoke: Callable[[Path, Path], Mapping]) -> dict:
    if not callable(smoke):
        raise ValueError("snapshot_transaction_smoke_required")
    try:
        manifest = _verify_restored(journal, record, python)
        result = _smoke_result(smoke(Path(record["target"]), Path(record["package_root"])))
        if validate_snapshot(Path(record["photo"]), python=python) != manifest:
            raise ValueError("snapshot_transaction_photo_changed")
        _verify_restored(journal, record, python)
        child = _child(journal, "core")
        if child.exists() or child.is_symlink():
            child_record = core_restore._read(child)
            if child_record.get("cleanup_deferred") is True:
                core_restore.finalize_core_restore_cleanup(child, python=python)
    except Exception:
        record["state"] = "restoration_incomplete"
        record.pop("runtime", None)
        _write(journal, record)
        raise ValueError("snapshot_transaction_smoke_failed") from None
    evidence = {
        "schema": 1, "snapshot": record["photo_id"],
        "qualification_sha256": _digest(manifest["qualification"]),
        "enabled": list(manifest["qualification"]["enabled"]),
        "core_ready": True, "plugins_ready": True,
    }
    if "desktop_ready" in result:
        evidence["desktop_ready"] = result["desktop_ready"]
    record["runtime"] = evidence
    final = "update_failed_restored" if record.get("update_failed") is True else "rolled_back"
    _state(journal, record, final)
    return _receipt(record)


def _advance(journal: Path, record: dict, python: Path | None,
             smoke: Callable[[Path, Path], Mapping],
             write_launchers: Callable[[Path, Path | None, Path | None], None]) -> dict:
    _validate_paths(journal, record)
    if record["state"] in _FINAL_STATES:
        if record.get("photo_expired") is not True:
            _verify_restored(journal, record, python)
        return _receipt(record)
    if record.get("photo_expired") is True:
        raise ValueError("snapshot_transaction_expired")
    if record["state"] == "restoration_incomplete":
        raise ValueError("snapshot_transaction_restoration_incomplete")
    if record["state"] in _PREPARED_STATES:
        raise ValueError("snapshot_transaction_update_recovery_required")
    if record["state"] == "rolling_back":
        if record["core_mode"] == "restore_absent":
            record = _state(journal, record, "core_restoring")
        elif record["core_mode"] == "verify":
            current = _capture_core(Path(record["target"]), python)
            if _compact_core(current) != record["core_before"]:
                raise ValueError("snapshot_transaction_state_changed")
            record = _state(journal, record, "packages_restoring")
        else:
            raise ValueError("snapshot_transaction_state_changed")
    if record["state"] == "core_restoring":
        _restore_core(journal, record, python)
        record = _state(journal, record, "packages_restoring")
    if record["state"] == "packages_restoring":
        _restore_packages(journal, record, python)
        record = _state(journal, record, "links_restoring")
    if record["state"] == "links_restoring":
        _restore_links(journal, record, write_launchers)
        record = _state(journal, record, "smoke_pending")
    if record["state"] == "smoke_pending":
        return _combined_smoke(journal, record, python, smoke)
    raise ValueError("snapshot_transaction_state_changed")


def rollback_autonomous_transaction(
        journal: Path, *, python: Path | None = None, now: float | None = None,
        smoke: Callable[[Path, Path], Mapping],
        write_launchers: Callable[[Path, Path | None, Path | None], None]) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    _validate_paths(journal, record)
    if record["state"] not in {"applied", "update_failed"}:
        raise ValueError("snapshot_transaction_state_changed")
    if record.get("photo_expired") is True:
        raise ValueError("snapshot_transaction_expired")
    manifest = validate_snapshot(Path(record["photo"]), python=python)
    if record["state"] == "update_failed" and "operation_started_at" in record:
        stamp = record["operation_started_at"]
    else:
        stamp = time.time() if now is None else now
    if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0):
        raise ValueError("snapshot_transaction_invalid_timestamp")
    if stamp - manifest["created_at"] >= WINDOW_SECONDS:
        raise ValueError("snapshot_transaction_expired")
    evidence = _capture_after(record, python)
    _require_after(record, evidence)
    if record["core_mode"] == "changed":
        raise ValueError("snapshot_transaction_state_changed")
    record["operation_started_at"] = stamp
    record = _state(journal, record, "rolling_back")
    return _advance(journal, record, python, smoke, write_launchers)


def recover_autonomous_transaction(
        journal: Path, *, python: Path | None = None,
        smoke: Callable[[Path, Path], Mapping],
        write_launchers: Callable[[Path, Path | None, Path | None], None]) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    if record["state"] not in _ACTIVE_STATES | _FINAL_STATES | {"restoration_incomplete"}:
        raise ValueError("snapshot_transaction_state_changed")
    return _advance(journal, record, python, smoke, write_launchers)
