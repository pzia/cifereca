"""Crash-safe Core restoration from one qualified photo on isolated fixtures."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import math
import os
from pathlib import Path
import re
import shutil
import stat
import time
from uuid import uuid4

from .updater_snapshot import (
    WINDOW_SECONDS, _Budget, _absolute, _copy_tree, _inventory, _open_directory,
    _read_json_entry, _rename_noreplace, _safe_component, validate_snapshot,
)
from .updater_snapshot_transaction import _write_journal

_SCHEMA = 2
_MAX_JOURNAL_BYTES = 16 * 1024 ** 2
_ID = re.compile(r"^[0-9a-f]{32}$")
_STATES = {
    "preparing", "publishing", "staged", "retiring", "restoring",
    "smoke_pending", "verification_failed", "complete",
}


def capture_core_identity(core: Path, *, python: Path | None = None) -> dict:
    core = _absolute(core)
    descriptor = _open_directory(core)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISDIR(before.st_mode):
            raise ValueError("snapshot_core_restore_state_changed")
        rows = _inventory(core, core=True, python=python, budget=_Budget())
        current = os.stat(core, follow_symlinks=False)
        if ((current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISDIR(current.st_mode)):
            raise ValueError("snapshot_core_restore_state_changed")
        return {
            "dev": before.st_dev,
            "ino": before.st_ino,
            "mode": stat.S_IMODE(before.st_mode),
            "rows": rows,
        }
    finally:
        os.close(descriptor)


def _valid_identity(value) -> bool:
    return (type(value) is dict and set(value) == {"dev", "ino", "mode", "rows"}
            and all(type(value[key]) is int and value[key] >= 0
                    for key in ("dev", "ino", "mode"))
            and value["mode"] <= 0o7777 and type(value["rows"]) is dict
            and all(type(name) is str and type(row) is dict
                    for name, row in value["rows"].items()))


def _valid_file_identity(value) -> bool:
    return (type(value) is dict and set(value) == {"dev", "ino"}
            and all(type(value[key]) is int and value[key] >= 0
                    for key in ("dev", "ino")))


def _write(journal: Path, record: dict, *, exclude: bool = False) -> None:
    _write_journal(journal, record, exclude=exclude, limit=_MAX_JOURNAL_BYTES)


def _read(journal: Path) -> dict:
    value, _ = _read_json_entry(
        journal.parent, Path(journal.name), limit=_MAX_JOURNAL_BYTES,
        code="snapshot_core_restore_journal_invalid")
    required = {
        "schema", "id", "photo", "photo_id", "target", "stage", "work", "retired",
        "after", "state",
    }
    optional = {"stage_identity", "before_identity", "runtime", "cleanup_deferred"}
    if (type(value) is not dict or not required <= set(value)
            or not set(value) <= required | optional
            or type(value["schema"]) is not int or value["schema"] not in (1, _SCHEMA)
            or type(value["id"]) is not str or _ID.fullmatch(value["id"]) is None
            or type(value["photo_id"]) is not str
            or _ID.fullmatch(value["photo_id"]) is None
            or type(value["state"]) is not str or value["state"] not in _STATES
            or (value["schema"] == 1 and not _valid_identity(value["after"]))
            or (value["schema"] == 2 and value["after"] is not None
                and not _valid_identity(value["after"]))):
        raise ValueError("snapshot_core_restore_journal_invalid")
    for key in ("photo", "target", "stage", "work", "retired"):
        if (type(value[key]) is not str or not Path(value[key]).is_absolute()
                or ".." in Path(value[key]).parts or "\x00" in value[key]):
            raise ValueError("snapshot_core_restore_journal_invalid")
    if "stage_identity" in value and not _valid_file_identity(value["stage_identity"]):
        raise ValueError("snapshot_core_restore_journal_invalid")
    if "before_identity" in value and not _valid_identity(value["before_identity"]):
        raise ValueError("snapshot_core_restore_journal_invalid")
    if "cleanup_deferred" in value and type(value["cleanup_deferred"]) is not bool:
        raise ValueError("snapshot_core_restore_journal_invalid")
    if (value["state"] == "preparing") != ("stage_identity" not in value):
        raise ValueError("snapshot_core_restore_journal_invalid")
    if value["state"] != "publishing" and (
            (value["state"] in {"staged", "retiring", "restoring", "smoke_pending",
                                "verification_failed", "complete"})
            != ("before_identity" in value)):
        raise ValueError("snapshot_core_restore_journal_invalid")
    if (value["state"] == "complete") != ("runtime" in value):
        raise ValueError("snapshot_core_restore_journal_invalid")
    if "runtime" in value:
        runtime = value["runtime"]
        if (type(runtime) is not dict
                or set(runtime) not in (
                    {"schema", "snapshot", "core_ready"},
                    {"schema", "snapshot", "core_ready", "desktop_ready"})
                or type(runtime.get("schema")) is not int or runtime.get("schema") != 1
                or runtime.get("snapshot") != value["photo_id"]
                or runtime.get("core_ready") is not True
                or ("desktop_ready" in runtime
                    and type(runtime["desktop_ready"]) is not bool)):
            raise ValueError("snapshot_core_restore_journal_invalid")
    return value


def _validate_scope(journal: Path, record: dict) -> None:
    photo = Path(record["photo"])
    target = Path(record["target"])
    stage = Path(record["stage"])
    work = Path(record["work"])
    retired = Path(record["retired"])
    try:
        _safe_component(target.name, "snapshot_core_restore_journal_invalid")
    except ValueError:
        raise ValueError("snapshot_core_restore_journal_invalid") from None
    identifier = record["id"]
    if (stage.parent != target.parent or work.parent != target.parent
            or retired.parent != target.parent
            or stage.name != f".core-restore-{identifier}"
            or retired.name != f".core-retired-{identifier}"
            or re.fullmatch(r"\.restore-[0-9a-f]{32}", work.name) is None):
        raise ValueError("snapshot_core_restore_journal_invalid")
    paths = (photo, target, stage, work, retired)
    for index, left in enumerate(paths):
        for right in paths[index + 1:]:
            if left.is_relative_to(right) or right.is_relative_to(left):
                raise ValueError("snapshot_core_restore_overlap")
    for path in paths:
        if journal.is_relative_to(path) or path.is_relative_to(journal):
            raise ValueError("snapshot_core_restore_overlap")


def _manifest(record: dict, python: Path | None) -> dict:
    manifest = validate_snapshot(Path(record["photo"]), python=python)
    qualification = manifest.get("qualification")
    if (manifest["id"] != record["photo_id"]
            or "active_packages" not in manifest or "managed_packages" not in manifest
            or not isinstance(qualification, dict)
            or qualification.get("mode") != "static"
            or type(qualification.get("enabled")) is not list):
        raise ValueError("snapshot_core_restore_photo_invalid")
    return manifest


def _identity_at(path: Path, python: Path | None, code: str) -> dict | None:
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError(code) from None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(code)
    try:
        return capture_core_identity(path, python=python)
    except (OSError, ValueError):
        raise ValueError(code) from None


def _require_identity(actual: dict | None, expected: dict, code: str) -> dict:
    if actual != expected:
        raise ValueError(code)
    return actual


def _require_target_after(record: dict, target: Path, python: Path | None) -> None:
    actual = _identity_at(target, python, "snapshot_core_restore_state_changed")
    expected = record["after"]
    if expected is None:
        if actual is not None:
            raise ValueError("snapshot_core_restore_state_changed")
    else:
        _require_identity(actual, expected, "snapshot_core_restore_state_changed")


def _require_retired(record: dict, retired: Path, python: Path | None) -> None:
    actual = _identity_at(retired, python, "snapshot_core_restore_state_changed")
    expected = record["after"]
    if expected is None:
        if actual is not None:
            raise ValueError("snapshot_core_restore_state_changed")
    else:
        _require_identity(actual, expected, "snapshot_core_restore_state_changed")


def _cleanup_core(path: Path, identity: dict, rows: dict, python: Path | None, *,
                  exact: bool) -> bool:
    parent = _open_directory(path.parent)
    try:
        try:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if (not stat.S_ISDIR(info.st_mode)
                or (info.st_dev, info.st_ino) != (identity["dev"], identity["ino"])):
            raise ValueError("snapshot_core_restore_stage_unowned")
        if not shutil.rmtree.avoids_symlink_attacks:
            raise ValueError("snapshot_core_restore_cleanup_unsupported")
        descriptor = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                             dir_fd=parent)
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                raise ValueError("snapshot_core_restore_stage_changed")
            actual = _inventory(path, core=True, python=python, budget=_Budget())
            if exact:
                if (actual != rows or stat.S_IMODE(opened.st_mode) != identity["mode"]):
                    raise ValueError("snapshot_core_restore_stage_changed")
            else:
                for relative, row in actual.items():
                    expected = rows.get(relative)
                    if not isinstance(expected, dict) or row.get("kind") != expected.get("kind"):
                        raise ValueError("snapshot_core_restore_stage_foreign")
                    if (row["kind"] == "file" and row["size"] > expected["size"]):
                        raise ValueError("snapshot_core_restore_stage_foreign")
                    if (row["kind"] == "symlink"
                            and row.get("target") != expected.get("target")):
                        raise ValueError("snapshot_core_restore_stage_foreign")
        finally:
            os.close(descriptor)
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if ((current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)
                or not stat.S_ISDIR(current.st_mode)):
            raise ValueError("snapshot_core_restore_stage_changed")
        shutil.rmtree(path.name, dir_fd=parent)
        os.fsync(parent)
        return True
    except ValueError:
        raise
    except OSError:
        raise ValueError("snapshot_core_restore_stage_changed") from None
    finally:
        os.close(parent)


def _stage_core(journal: Path, record: dict, manifest: dict,
                python: Path | None) -> dict:
    photo = Path(record["photo"])
    work = Path(record["work"])
    stage = Path(record["stage"])

    def after_create(created: Path, info: os.stat_result) -> None:
        if created != work or record["state"] != "preparing":
            raise ValueError("snapshot_core_restore_staging_invalid")
        record["stage_identity"] = {"dev": info.st_dev, "ino": info.st_ino}
        record["state"] = "publishing"
        _write(journal, record)

    _copy_tree(photo / "core", work, manifest["trees"]["core"], core=True,
               python=python, changed_error="snapshot_core_restore_copy_failed",
               _after_create=after_create)
    parent = _open_directory(work.parent)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    current = _identity_at(work, python, "snapshot_core_restore_staging_invalid")
    if (current is None or current["rows"] != manifest["trees"]["core"]
            or (current["dev"], current["ino"]) != (
                record["stage_identity"]["dev"], record["stage_identity"]["ino"])):
        raise ValueError("snapshot_core_restore_staging_invalid")
    record["before_identity"] = current
    _write(journal, record)
    if validate_snapshot(photo, python=python) != manifest:
        raise ValueError("snapshot_core_restore_photo_changed")
    parent = _open_directory(stage.parent)
    try:
        _rename_noreplace(parent, work.name, stage.name,
                          "snapshot_core_restore_staging_exists")
        os.fsync(parent)
    finally:
        os.close(parent)
    record["state"] = "staged"
    _write(journal, record)
    return record


def _recover_staging(journal: Path, record: dict, manifest: dict,
                     python: Path | None) -> dict:
    target = Path(record["target"])
    work = Path(record["work"])
    stage = Path(record["stage"])
    _require_target_after(record, target, python)
    work_exists = work.exists() or work.is_symlink()
    stage_exists = stage.exists() or stage.is_symlink()
    if work_exists and stage_exists:
        raise ValueError("snapshot_core_restore_staging_ambiguity")
    if stage_exists:
        current = _identity_at(stage, python, "snapshot_core_restore_staging_invalid")
        if current is None or (current["dev"], current["ino"]) != (
                record["stage_identity"]["dev"], record["stage_identity"]["ino"]):
            raise ValueError("snapshot_core_restore_stage_unowned")
        if current["rows"] != manifest["trees"]["core"]:
            raise ValueError("snapshot_core_restore_staging_invalid")
        if "before_identity" in record:
            _require_identity(current, record["before_identity"],
                              "snapshot_core_restore_staging_invalid")
        else:
            record["before_identity"] = current
        record["state"] = "staged"
        _write(journal, record)
        return record
    if work_exists and "before_identity" in record:
        _require_identity(_identity_at(work, python, "snapshot_core_restore_staging_invalid"),
                          record["before_identity"], "snapshot_core_restore_staging_invalid")
        parent = _open_directory(stage.parent)
        try:
            _rename_noreplace(parent, work.name, stage.name,
                              "snapshot_core_restore_staging_exists")
            os.fsync(parent)
        finally:
            os.close(parent)
        record["state"] = "staged"
        _write(journal, record)
        return record
    if "before_identity" in record:
        raise ValueError("snapshot_core_restore_staging_invalid")
    if work_exists:
        _cleanup_core(work, record["stage_identity"], manifest["trees"]["core"], python,
                      exact=False)
    record["state"] = "preparing"
    record.pop("stage_identity", None)
    _write(journal, record)
    return _stage_core(journal, record, manifest, python)


def _publish_staged(journal: Path, record: dict, manifest: dict,
                    python: Path | None) -> dict:
    target = Path(record["target"])
    stage = Path(record["stage"])
    retired = Path(record["retired"])
    parent = _open_directory(target.parent)
    try:
        if os.path.lexists(target) or os.path.lexists(stage) is False:
            raise ValueError("snapshot_core_restore_state_changed")
        _require_identity(_identity_at(stage, python, "snapshot_core_restore_staging_invalid"),
                          record["before_identity"], "snapshot_core_restore_staging_invalid")
        _require_retired(record, retired, python)
        _rename_noreplace(parent, stage.name, target.name,
                          "snapshot_core_restore_target_exists")
        os.fsync(parent)
    finally:
        os.close(parent)
    _require_identity(_identity_at(target, python, "snapshot_core_restore_verification_failed"),
                      record["before_identity"], "snapshot_core_restore_verification_failed")
    record["state"] = "smoke_pending"
    _write(journal, record)
    return record


def _retire_and_publish(journal: Path, record: dict, manifest: dict,
                        python: Path | None) -> dict:
    target = Path(record["target"])
    stage = Path(record["stage"])
    retired = Path(record["retired"])
    work = Path(record["work"])
    if work.exists() or work.is_symlink():
        raise ValueError("snapshot_core_restore_staging_ambiguity")
    current = _identity_at(target, python, "snapshot_core_restore_state_changed")
    old = _identity_at(retired, python, "snapshot_core_restore_state_changed")
    staged = _identity_at(stage, python, "snapshot_core_restore_staging_invalid")
    if record["after"] is None:
        if current is None and old is None and staged == record["before_identity"]:
            if record["state"] not in {"staged", "restoring"}:
                raise ValueError("snapshot_core_restore_state_changed")
            record["state"] = "restoring"
            _write(journal, record)
            return _publish_staged(journal, record, manifest, python)
        if current == record["before_identity"] and old is None and staged is None:
            if record["state"] not in {"restoring", "smoke_pending"}:
                raise ValueError("snapshot_core_restore_state_changed")
            record["state"] = "smoke_pending"
            _write(journal, record)
            return record
        raise ValueError("snapshot_core_restore_state_changed")
    if current == record["after"] and old is None and staged == record["before_identity"]:
        if record["state"] != "retiring" and record["state"] != "staged":
            raise ValueError("snapshot_core_restore_state_changed")
        record["state"] = "retiring"
        _write(journal, record)
        parent = _open_directory(target.parent)
        try:
            _rename_noreplace(parent, target.name, retired.name,
                              "snapshot_core_restore_retired_exists")
            os.fsync(parent)
        finally:
            os.close(parent)
        record["state"] = "restoring"
        _write(journal, record)
        return _publish_staged(journal, record, manifest, python)
    if current is None and old == record["after"] and staged == record["before_identity"]:
        if record["state"] not in {"retiring", "restoring"}:
            raise ValueError("snapshot_core_restore_state_changed")
        record["state"] = "restoring"
        _write(journal, record)
        return _publish_staged(journal, record, manifest, python)
    if current == record["before_identity"] and old == record["after"] and staged is None:
        if record["state"] not in {"retiring", "restoring", "smoke_pending"}:
            raise ValueError("snapshot_core_restore_state_changed")
        record["state"] = "smoke_pending"
        _write(journal, record)
        return record
    raise ValueError("snapshot_core_restore_state_changed")


def _smoke_result(value) -> dict:
    if (type(value) is not dict
            or set(value) not in ({"core_ready"}, {"core_ready", "desktop_ready"})
            or value["core_ready"] is not True
            or ("desktop_ready" in value and type(value["desktop_ready"]) is not bool)):
        raise ValueError("snapshot_core_restore_smoke_failed")
    return value


def _complete_smoke(journal: Path, record: dict, manifest: dict, python: Path | None,
                    smoke: Callable[[Path], Mapping]) -> dict:
    target = Path(record["target"])
    retired = Path(record["retired"])
    for key in ("stage", "work"):
        path = Path(record[key])
        if path.exists() or path.is_symlink():
            raise ValueError("snapshot_core_restore_staging_ambiguity")
    _require_identity(_identity_at(target, python, "snapshot_core_restore_state_changed"),
                      record["before_identity"], "snapshot_core_restore_state_changed")
    _require_retired(record, retired, python)
    record["state"] = "smoke_pending"
    _write(journal, record)
    try:
        result = _smoke_result(smoke(target))
        if validate_snapshot(Path(record["photo"]), python=python) != manifest:
            raise ValueError("snapshot_core_restore_photo_changed")
        _require_identity(
            _identity_at(target, python, "snapshot_core_restore_verification_failed"),
            record["before_identity"], "snapshot_core_restore_verification_failed")
    except Exception:
        record["state"] = "verification_failed"
        record.pop("runtime", None)
        _write(journal, record)
        raise ValueError("snapshot_core_restore_smoke_failed") from None
    evidence = {"schema": 1, "snapshot": record["photo_id"], "core_ready": True}
    if "desktop_ready" in result:
        evidence["desktop_ready"] = result["desktop_ready"]
    record["runtime"] = evidence
    record["state"] = "complete"
    _write(journal, record)
    if not record.get("cleanup_deferred", False):
        _cleanup_retired(record, python)
    return _receipt(record)


def _cleanup_retired(record: dict, python: Path | None) -> None:
    retired = Path(record["retired"])
    if record["after"] is None:
        if retired.exists() or retired.is_symlink():
            raise ValueError("snapshot_core_restore_state_changed")
        return
    if not retired.exists() and not retired.is_symlink():
        return
    _cleanup_core(retired, record["after"], record["after"]["rows"], python, exact=True)


def _receipt(record: dict) -> dict:
    result = {"schema": record["schema"], "id": record["id"], "state": record["state"],
              "snapshot": record["photo_id"]}
    if "runtime" in record:
        result["runtime"] = dict(record["runtime"])
    if record.get("cleanup_deferred", False):
        result["cleanup_deferred"] = True
    return result


def _recover(journal: Path, record: dict, manifest: dict, python: Path | None,
             smoke: Callable[[Path], Mapping] | None) -> dict:
    _validate_scope(journal, record)
    if record["state"] == "verification_failed":
        raise ValueError("snapshot_core_restore_verification_failed")
    if record["state"] == "complete":
        _require_identity(
            _identity_at(Path(record["target"]), python,
                         "snapshot_core_restore_verification_failed"),
            record["before_identity"], "snapshot_core_restore_verification_failed")
        for key in ("stage", "work"):
            path = Path(record[key])
            if path.exists() or path.is_symlink():
                raise ValueError("snapshot_core_restore_staging_ambiguity")
        if not record.get("cleanup_deferred", False):
            _cleanup_retired(record, python)
        return _receipt(record)
    if not callable(smoke):
        raise ValueError("snapshot_core_restore_smoke_required")
    if record["state"] in {"preparing", "publishing"}:
        record = _recover_staging(journal, record, manifest, python)
    if record["state"] == "staged":
        record["state"] = "restoring" if record["after"] is None else "retiring"
        _write(journal, record)
    if record["state"] in {"retiring", "restoring"}:
        record = _retire_and_publish(journal, record, manifest, python)
    if record["state"] == "smoke_pending":
        return _complete_smoke(journal, record, manifest, python, smoke)
    raise ValueError("snapshot_core_restore_state_changed")


def begin_core_restore(photo: Path, target: Path, journal: Path, *,
                       expected_after: Mapping | None, python: Path | None = None,
                       smoke: Callable[[Path], Mapping], now: float | None = None,
                       defer_cleanup: bool = False) -> dict:
    photo, target, journal = (_absolute(path) for path in (photo, target, journal))
    if type(defer_cleanup) is not bool:
        raise ValueError("snapshot_core_restore_cleanup_invalid")
    if not callable(smoke):
        raise ValueError("snapshot_core_restore_smoke_required")
    identifier = uuid4().hex
    work_identifier = uuid4().hex
    provisional = {"photo": str(photo), "photo_id": "", "target": str(target),
                   "stage": str(target.parent / f".core-restore-{identifier}"),
                   "work": str(target.parent / f".restore-{work_identifier}"),
                   "retired": str(target.parent / f".core-retired-{identifier}"),
                   "after": {}, "state": "preparing", "id": identifier, "schema": _SCHEMA}
    manifest = validate_snapshot(photo, python=python)
    provisional["photo_id"] = manifest["id"]
    qualification = manifest.get("qualification")
    if ("active_packages" not in manifest or "managed_packages" not in manifest
            or not isinstance(qualification, dict)
            or qualification.get("mode") != "static"
            or type(qualification.get("enabled")) is not list):
        raise ValueError("snapshot_core_restore_photo_invalid")
    stamp = time.time() if now is None else now
    if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0):
        raise ValueError("snapshot_core_restore_invalid_timestamp")
    if stamp - manifest["created_at"] >= WINDOW_SECONDS:
        raise ValueError("snapshot_core_restore_expired")
    after = _identity_at(target, python, "snapshot_core_restore_state_changed")
    if expected_after is None:
        if after is not None:
            raise ValueError("snapshot_core_restore_state_changed")
    else:
        try:
            expected = dict(expected_after)
        except (TypeError, ValueError):
            raise ValueError("snapshot_core_restore_state_changed") from None
        if expected != after:
            raise ValueError("snapshot_core_restore_state_changed")
    record = dict(provisional, after=after)
    if defer_cleanup:
        record["cleanup_deferred"] = True
    _validate_scope(journal, record)
    if journal.exists() or journal.is_symlink():
        raise ValueError("snapshot_core_restore_journal_exists")
    for key in ("stage", "work", "retired"):
        path = Path(record[key])
        if path.exists() or path.is_symlink():
            raise ValueError("snapshot_core_restore_staging_exists")
    try:
        _write(journal, record, exclude=True)
    except FileExistsError:
        raise ValueError("snapshot_core_restore_journal_exists") from None
    record = _stage_core(journal, record, manifest, python)
    record["state"] = "restoring" if after is None else "retiring"
    _write(journal, record)
    record = _retire_and_publish(journal, record, manifest, python)
    return _complete_smoke(journal, record, manifest, python, smoke)


def recover_core_restore(journal: Path, *, python: Path | None = None,
                         smoke: Callable[[Path], Mapping] | None = None) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    manifest = _manifest(record, python)
    return _recover(journal, record, manifest, python, smoke)


def finalize_core_restore_cleanup(journal: Path, *, python: Path | None = None) -> dict:
    journal = _absolute(journal)
    record = _read(journal)
    manifest = _manifest(record, python)
    _validate_scope(journal, record)
    if record["state"] != "complete" or record.get("cleanup_deferred") is not True:
        raise ValueError("snapshot_core_restore_cleanup_invalid")
    _require_identity(
        _identity_at(Path(record["target"]), python,
                     "snapshot_core_restore_verification_failed"),
        record["before_identity"], "snapshot_core_restore_verification_failed")
    for key in ("stage", "work"):
        path = Path(record[key])
        if path.exists() or path.is_symlink():
            raise ValueError("snapshot_core_restore_staging_ambiguity")
    _cleanup_retired(record, python)
    record.pop("cleanup_deferred")
    _write(journal, record)
    return _receipt(record)
