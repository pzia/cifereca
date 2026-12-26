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
from uuid import uuid4

from .updater_snapshot import (
    _absolute, _open_directory, _read_json_entry, _write_all,
    materialize_snapshot, validate_snapshot,
)
from .updater_snapshot_runtime import _restored_rows, smoke_restored_snapshot

_SCHEMA = 1
_MAX_JOURNAL_BYTES = 65536
_STATES = {"pending", "publishing", "applied", "smoke_pending", "complete"}
_ID = re.compile(r"^[0-9a-f]{32}$")


def _write_journal(journal: Path, value: dict, *, exclude: bool = False) -> None:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    if len(payload) > _MAX_JOURNAL_BYTES:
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
    required = {"schema", "id", "snapshot", "snapshot_id", "destination", "state"}
    if (type(value) is not dict or set(value) not in (required, required | {"runtime"})
            or type(value["schema"]) is not int or value["schema"] != _SCHEMA
            or type(value["id"]) is not str or _ID.fullmatch(value["id"]) is None
            or type(value["snapshot_id"]) is not str
            or _ID.fullmatch(value["snapshot_id"]) is None
            or type(value["state"]) is not str or value["state"] not in _STATES):
        raise ValueError("snapshot_transaction_journal_invalid")
    for key in ("snapshot", "destination"):
        if (type(value[key]) is not str or "\x00" in value[key]
                or not Path(value[key]).is_absolute() or ".." in Path(value[key]).parts):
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


def _verify_destination(record: dict, manifest: dict, python: Path | None) -> None:
    destination = Path(record["destination"])
    try:
        _restored_rows(destination / "core", destination / "plugins", manifest, python)
    except ValueError:
        raise ValueError("snapshot_recovery_destination_mismatch") from None


def _write_state(journal: Path, record: dict, state: str, runtime=None) -> dict:
    updated = dict(record)
    updated["state"] = state
    if runtime is None:
        updated.pop("runtime", None)
    else:
        updated["runtime"] = runtime
    _write_journal(journal, updated)
    return updated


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
        python=python, smoke=smoke)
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
    if (journal.is_relative_to(snapshot) or journal.is_relative_to(destination)
            or destination.is_relative_to(snapshot) or snapshot.is_relative_to(destination)):
        raise ValueError("snapshot_transaction_overlap")
    if destination.exists() or destination.is_symlink():
        raise ValueError("snapshot_destination_exists")
    if journal.exists() or journal.is_symlink():
        raise ValueError("snapshot_transaction_journal_exists")
    record = {"schema": _SCHEMA, "id": uuid4().hex,
              "snapshot": str(snapshot), "snapshot_id": manifest["id"],
              "destination": str(destination), "state": "pending"}
    try:
        _write_journal(journal, record, exclude=True)
    except FileExistsError:
        raise ValueError("snapshot_transaction_journal_exists") from None

    def publishing(_stage: Path, current: dict) -> None:
        nonlocal record
        if current["id"] != manifest["id"]:
            raise ValueError("snapshot_runtime_mutation")
        record = _write_state(journal, record, "publishing")

    materialize_snapshot(snapshot, destination, python=python, _before_publish=publishing)
    _verify_destination(record, manifest, python)
    record = _write_state(journal, record, "applied")
    if smoke is not None:
        return _complete_smoke(journal, record, manifest, python, smoke)
    return _receipt(record)


def recover_snapshot_materialization(journal: Path, *, python: Path | None = None,
                                     smoke: Callable[[Path, Path], Mapping] | None = None) -> dict:
    """Resolve one durable journal without deleting or healing foreign trees."""
    journal = _absolute(journal)
    if smoke is not None and not callable(smoke):
        raise ValueError("snapshot_runtime_smoke_required")
    record = _read_journal(journal)
    snapshot = Path(record["snapshot"])
    destination = Path(record["destination"])
    if (journal.is_relative_to(snapshot) or journal.is_relative_to(destination)
            or destination.is_relative_to(snapshot) or snapshot.is_relative_to(destination)):
        raise ValueError("snapshot_transaction_overlap")
    manifest = _manifest_for(record, python)
    exists = destination.exists() or destination.is_symlink()
    if not exists:
        if record["state"] not in {"pending", "publishing"}:
            raise ValueError("snapshot_recovery_destination_mismatch")

        def publishing(_stage: Path, current: dict) -> None:
            nonlocal record
            if current["id"] != manifest["id"]:
                raise ValueError("snapshot_runtime_mutation")
            record = _write_state(journal, record, "publishing")

        materialize_snapshot(destination=destination, snapshot=Path(record["snapshot"]),
                             python=python, _before_publish=publishing)
        _verify_destination(record, manifest, python)
        record = _write_state(journal, record, "applied")
    else:
        _verify_destination(record, manifest, python)
        if record["state"] in {"pending", "publishing"}:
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
