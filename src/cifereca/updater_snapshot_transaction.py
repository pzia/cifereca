"""Durable materialization transactions for isolated #8771 fixtures.

The caller holds the updater/package/runtime leases and a private journal store.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from .updater_snapshot import (
    _absolute, _Budget, _DIR_FLAGS, _inventory, _open_directory,
    _read_json_entry, _write_all, materialize_snapshot, validate_snapshot,
)
from .updater_snapshot_runtime import _restored_rows, smoke_restored_snapshot

_SCHEMA = 2
_MAX_JOURNAL_BYTES = 65536
_STATES = {"pending", "publishing", "applied", "smoke_pending", "complete"}
_ID = re.compile(r"^[0-9a-f]{32}$")


def _write_journal(journal: Path, value: dict, *, exclude: bool = False,
                   limit: int = _MAX_JOURNAL_BYTES) -> None:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    if len(payload) > limit:
        raise ValueError("snapshot_transaction_journal_invalid")
    journal = _absolute(journal)
    parent = _open_directory(journal.parent)
    temporary = f".{journal.name}.{uuid4().hex}.tmp"
    fd = None
    created = False
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=parent)
        created = True
        _write_all(fd, payload)
        os.fsync(fd)
        os.close(fd)
        fd = None
        if exclude:
            os.link(temporary, journal.name, src_dir_fd=parent, dst_dir_fd=parent,
                    follow_symlinks=False)
            os.unlink(temporary, dir_fd=parent)
        else:
            os.rename(temporary, journal.name, src_dir_fd=parent, dst_dir_fd=parent)
        created = False
        os.fsync(parent)
    finally:
        if fd is not None:
            os.close(fd)
        if created:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass
        os.close(parent)


def _read_journal(journal: Path) -> dict:
    journal = _absolute(journal)
    value, _ = _read_json_entry(
        journal.parent, Path(journal.name), limit=_MAX_JOURNAL_BYTES,
        code="snapshot_transaction_journal_invalid")
    required = {"schema", "id", "snapshot", "snapshot_id", "destination", "stage", "state"}
    optional = {"runtime", "stage_identity"}
    if (type(value) is not dict or not required <= set(value)
            or not set(value) <= required | optional
            or type(value["schema"]) is not int or value["schema"] != _SCHEMA
            or type(value["id"]) is not str or _ID.fullmatch(value["id"]) is None
            or type(value["snapshot_id"]) is not str
            or _ID.fullmatch(value["snapshot_id"]) is None
            or type(value["state"]) is not str or value["state"] not in _STATES):
        raise ValueError("snapshot_transaction_journal_invalid")
    for key in ("snapshot", "destination", "stage"):
        if (type(value[key]) is not str or "\x00" in value[key]
                or not Path(value[key]).is_absolute() or ".." in Path(value[key]).parts):
            raise ValueError("snapshot_transaction_journal_invalid")
    destination = Path(value["destination"])
    stage = Path(value["stage"])
    if stage == destination or stage.name != f".restore-{value['id']}":
        raise ValueError("snapshot_transaction_journal_invalid")
    if (value["state"] == "pending") == ("stage_identity" in value):
        raise ValueError("snapshot_transaction_journal_invalid")
    if "stage_identity" in value:
        identity = value["stage_identity"]
        if (type(identity) is not dict or set(identity) != {"dev", "ino"}
                or any(type(identity[key]) is not int or identity[key] < 0
                       for key in ("dev", "ino"))):
            raise ValueError("snapshot_transaction_journal_invalid")
    if (value["state"] == "complete") != ("runtime" in value):
        raise ValueError("snapshot_transaction_journal_invalid")
    if "runtime" in value and type(value["runtime"]) is not dict:
        raise ValueError("snapshot_transaction_journal_invalid")
    return value


def _require_qualification(manifest: dict) -> dict:
    qualification = manifest.get("qualification")
    if (not isinstance(qualification, dict) or qualification.get("mode") != "static"
            or type(qualification.get("enabled")) is not list
            or "active_packages" not in manifest):
        raise ValueError("snapshot_qualification_required")
    return qualification


def _manifest_for(record: dict, python: Path | None) -> dict:
    manifest = validate_snapshot(Path(record["snapshot"]), python=python)
    if manifest["id"] != record["snapshot_id"]:
        raise ValueError("snapshot_transaction_snapshot_mismatch")
    _require_qualification(manifest)
    return manifest


def _validate_overlap(journal: Path, record: dict) -> None:
    snapshot = Path(record["snapshot"])
    destination = Path(record["destination"])
    stage = Path(record["stage"])
    if (journal.is_relative_to(snapshot) or journal.is_relative_to(destination)
            or journal.is_relative_to(stage) or stage.is_relative_to(journal)
            or destination.is_relative_to(snapshot) or snapshot.is_relative_to(destination)
            or stage.is_relative_to(snapshot) or snapshot.is_relative_to(stage)
            or stage.is_relative_to(destination) or destination.is_relative_to(stage)):
        raise ValueError("snapshot_transaction_overlap")
    if stage.parent != destination.parent:
        raise ValueError("snapshot_transaction_journal_invalid")


def _verify_destination(record: dict, manifest: dict, python: Path | None) -> None:
    destination = Path(record["destination"])
    try:
        _restored_rows(destination / "core", destination / "plugins", manifest, python,
                       destination / "technical")
    except ValueError:
        raise ValueError("snapshot_recovery_destination_mismatch") from None


def _cleanup_owned_stage(record: dict, manifest: dict, python: Path | None) -> bool:
    stage = Path(record["stage"])
    expected_identity = record.get("stage_identity")
    parent = _open_directory(stage.parent)
    try:
        try:
            info = os.stat(stage.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if (expected_identity is None or not stat.S_ISDIR(info.st_mode)
                or (info.st_dev, info.st_ino) != (
                    expected_identity["dev"], expected_identity["ino"])):
            raise ValueError("snapshot_recovery_stage_unowned")
        if not shutil.rmtree.avoids_symlink_attacks:
            raise ValueError("snapshot_recovery_stage_cleanup_unsupported")
        stage_identity = (info.st_dev, info.st_ino)
        stage_fd = os.open(stage.name, _DIR_FLAGS, dir_fd=parent)
        try:
            opened = os.fstat(stage_fd)
            if (opened.st_dev, opened.st_ino) != stage_identity:
                raise ValueError("snapshot_recovery_stage_changed")
            names = os.listdir(stage_fd)
            allowed = set(manifest["trees"])
            if len(names) > len(allowed) or not set(names) <= allowed:
                raise ValueError("snapshot_recovery_stage_foreign")
            budget = _Budget()
            for name in sorted(names):
                info = os.stat(name, dir_fd=stage_fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode):
                    raise ValueError("snapshot_recovery_stage_foreign")
                actual = _inventory(stage / name, core=name == "core",
                                    python=python if name != "technical" else None,
                                    budget=budget)
                expected_rows = manifest["trees"][name]
                for relative, row in actual.items():
                    expected = expected_rows.get(relative)
                    if (not isinstance(expected, dict)
                            or row.get("kind") != expected.get("kind")):
                        raise ValueError("snapshot_recovery_stage_foreign")
                    if (row["kind"] == "file" and row["size"] > expected["size"]):
                        raise ValueError("snapshot_recovery_stage_foreign")
                    if (row["kind"] == "symlink"
                            and row["target"] != expected["target"]):
                        raise ValueError("snapshot_recovery_stage_foreign")
        finally:
            os.close(stage_fd)
        current = os.stat(stage.name, dir_fd=parent, follow_symlinks=False)
        if ((current.st_dev, current.st_ino) != stage_identity
                or not stat.S_ISDIR(current.st_mode)):
            raise ValueError("snapshot_recovery_stage_changed")
        shutil.rmtree(stage.name, dir_fd=parent)
        os.fsync(parent)
        return True
    except ValueError:
        raise
    except OSError:
        raise ValueError("snapshot_recovery_stage_changed") from None
    finally:
        os.close(parent)


def _write_state(journal: Path, record: dict, state: str, runtime=None) -> dict:
    updated = dict(record)
    updated["state"] = state
    if runtime is None:
        updated.pop("runtime", None)
    else:
        updated["runtime"] = runtime
    _write_journal(journal, updated)
    return updated


def _materialize_record(journal: Path, record: dict, manifest: dict,
                        python: Path | None) -> dict:
    stage = Path(record["stage"])

    def after_create(created: Path, info: os.stat_result) -> None:
        nonlocal record
        if created != stage or manifest["id"] != record["snapshot_id"]:
            raise ValueError("snapshot_runtime_mutation")
        updated = dict(record, state="publishing", stage_identity={
            "dev": info.st_dev, "ino": info.st_ino,
        })
        _write_journal(journal, updated)
        record = updated

    def before_publish(staged: Path, current: dict) -> None:
        if (staged != stage or current["id"] != manifest["id"]
                or current["id"] != record["snapshot_id"]
                or record["state"] != "publishing"):
            raise ValueError("snapshot_runtime_mutation")

    materialize_snapshot(
        Path(record["snapshot"]), Path(record["destination"]), python=python,
        _before_publish=before_publish, _stage_name=stage.name,
        _after_create=after_create)
    _verify_destination(record, manifest, python)
    return _write_state(journal, record, "applied")


def _receipt(record: dict) -> dict:
    result = {"schema": _SCHEMA, "id": record["id"],
              "state": record["state"], "snapshot": record["snapshot_id"]}
    if "runtime" in record:
        result["runtime"] = dict(record["runtime"])
    return result


def _validate_runtime(record: dict, manifest: dict) -> None:
    runtime = record.get("runtime")
    required = {"schema", "snapshot", "qualification_sha256", "enabled",
                "core_ready", "plugins_ready"}
    if (type(runtime) is not dict or set(runtime) not in (
            required, required | {"desktop_ready"})
            or type(runtime["schema"]) is not int or runtime["schema"] != 1
            or runtime["snapshot"] != manifest["id"]
            or runtime["enabled"] != manifest["qualification"]["enabled"]
            or runtime["core_ready"] is not True or runtime["plugins_ready"] is not True
            or ("desktop_ready" in runtime and type(runtime["desktop_ready"]) is not bool)):
        raise ValueError("snapshot_transaction_journal_invalid")
    encoded = json.dumps(manifest["qualification"], sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    if runtime["qualification_sha256"] != hashlib.sha256(encoded).hexdigest():
        raise ValueError("snapshot_transaction_journal_invalid")


def _complete_smoke(journal: Path, record: dict, manifest: dict, python: Path | None,
                    smoke: Callable[[Path, Path], Mapping]) -> dict:
    record = _write_state(journal, record, "smoke_pending")
    destination = Path(record["destination"])
    evidence = smoke_restored_snapshot(
        Path(record["snapshot"]), destination / "core", destination / "plugins",
        python=python, technical=destination / "technical", smoke=smoke)
    candidate = dict(record, state="complete", runtime=evidence)
    _validate_runtime(candidate, manifest)
    record = _write_state(journal, record, "complete", evidence)
    return _receipt(record)


def begin_snapshot_materialization(snapshot: Path, destination: Path, journal: Path, *,
                                   python: Path | None = None,
                                   smoke: Callable[[Path, Path], Mapping] | None = None) -> dict:
    """Journal and materialize a qualified photo, optionally through runtime smoke."""
    snapshot, destination, journal = (_absolute(path) for path in (snapshot, destination, journal))
    if smoke is not None and not callable(smoke):
        raise ValueError("snapshot_runtime_smoke_required")
    manifest = validate_snapshot(snapshot, python=python)
    _require_qualification(manifest)
    identifier = uuid4().hex
    stage = destination.parent / f".restore-{identifier}"
    record = {"schema": _SCHEMA, "id": identifier,
              "snapshot": str(snapshot), "snapshot_id": manifest["id"],
              "destination": str(destination), "stage": str(stage), "state": "pending"}
    _validate_overlap(journal, record)
    if destination.exists() or destination.is_symlink():
        raise ValueError("snapshot_destination_exists")
    if journal.exists() or journal.is_symlink():
        raise ValueError("snapshot_transaction_journal_exists")
    if stage.exists() or stage.is_symlink():
        raise ValueError("snapshot_transaction_stage_exists")
    try:
        _write_journal(journal, record, exclude=True)
    except FileExistsError:
        raise ValueError("snapshot_transaction_journal_exists") from None
    record = _materialize_record(journal, record, manifest, python)
    if smoke is not None:
        return _complete_smoke(journal, record, manifest, python, smoke)
    return _receipt(record)


def recover_snapshot_materialization(journal: Path, *, python: Path | None = None,
                                     smoke: Callable[[Path, Path], Mapping] | None = None) -> dict:
    """Resolve one journal; only its identity-pinned stage may be removed."""
    journal = _absolute(journal)
    if smoke is not None and not callable(smoke):
        raise ValueError("snapshot_runtime_smoke_required")
    record = _read_journal(journal)
    destination = Path(record["destination"])
    stage = Path(record["stage"])
    _validate_overlap(journal, record)
    manifest = _manifest_for(record, python)
    exists = destination.exists() or destination.is_symlink()
    if not exists:
        if record["state"] not in {"pending", "publishing"}:
            raise ValueError("snapshot_recovery_destination_mismatch")
        _cleanup_owned_stage(record, manifest, python)
        record = _materialize_record(journal, record, manifest, python)
    else:
        _verify_destination(record, manifest, python)
        if record["state"] in {"pending", "publishing"}:
            if stage.exists() or stage.is_symlink():
                raise ValueError("snapshot_recovery_stage_overlap")
            record = _write_state(journal, record, "applied")
    if record["state"] == "complete":
        _validate_runtime(record, manifest)
        return _receipt(record)
    if record["state"] == "smoke_pending":
        if smoke is None:
            raise ValueError("snapshot_runtime_smoke_required")
        return _complete_smoke(journal, record, manifest, python, smoke)
    if smoke is not None:
        return _complete_smoke(journal, record, manifest, python, smoke)
    return _receipt(record)
