"""#8771: isolated snapshot envelope, not yet connected to production.

The caller must hold the updater/package/runtime leases and supply a
qualified, quiescent installation. The prototype deliberately refuses
links and special files. Real venv relocation and activation are separate
cutover requirements; extraction here targets a new, empty staging tree.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from uuid import uuid4

WINDOW_SECONDS = 86400
SCHEMA = 1


def _directory(path: Path) -> None:
    if not path.is_dir() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("snapshot_unsafe_directory")


def _inventory(root: Path) -> dict:
    _directory(root)
    rows = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        name = path.relative_to(root).as_posix()
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISDIR(info.st_mode):
            rows[name] = {"kind": "directory", "mode": mode}
        elif stat.S_ISREG(info.st_mode):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            rows[name] = {"kind": "file", "mode": mode, "size": info.st_size,
                          "sha256": digest}
        else:
            raise ValueError("snapshot_unsupported_entry")
    return rows


def _sync_tree(root: Path) -> None:
    for folder, _, files in os.walk(root, topdown=False):
        for name in files:
            with open(Path(folder) / name, "rb") as stream:
                os.fsync(stream.fileno())
        _sync_directory(Path(folder))


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create_snapshot(store: Path, core: Path, plugins: Path, *, now: float | None = None) -> Path:
    """Publish a verified standalone envelope under an existing private store."""
    store, core, plugins = (Path(p).absolute() for p in (store, core, plugins))
    for path in (store, core, plugins):
        _directory(path)
    for left, right in ((store, core), (store, plugins), (core, plugins)):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError("snapshot_overlapping_roots")
    stamp = time.time() if now is None else now
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
        raise ValueError("snapshot_invalid_timestamp")
    identifier = uuid4().hex
    target = store / identifier
    stage = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=store))
    try:
        trees = {}
        for name, source in (("core", core), ("plugins", plugins)):
            expected = _inventory(source)
            shutil.copytree(source, stage / name, symlinks=True)
            if _inventory(stage / name) != expected or _inventory(source) != expected:
                raise ValueError("snapshot_source_changed")
            trees[name] = expected
        manifest = {"schema": SCHEMA, "id": identifier, "created_at": stamp,
                    "trees": trees}
        (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True),
                                              encoding="utf-8")
        _sync_tree(stage)
        if target.exists() or target.is_symlink():
            raise ValueError("snapshot_target_exists")
        os.rename(stage, target)
        _sync_directory(store)
        return target
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def validate_snapshot(snapshot: Path) -> dict:
    snapshot = Path(snapshot).absolute()
    _directory(snapshot)
    manifest_path = snapshot / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("snapshot_manifest_invalid")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (type(manifest) is not dict
            or set(manifest) != {"schema", "id", "created_at", "trees"}
            or type(manifest["schema"]) is not int or manifest["schema"] != SCHEMA
            or manifest["id"] != snapshot.name
            or len(snapshot.name) != 32
            or any(c not in "0123456789abcdef" for c in snapshot.name)
            or type(manifest["created_at"]) not in (int, float)
            or not math.isfinite(manifest["created_at"]) or manifest["created_at"] < 0
            or type(manifest["trees"]) is not dict
            or set(manifest["trees"]) != {"core", "plugins"}
            or {p.name for p in snapshot.iterdir()} != {"manifest.json", "core", "plugins"}):
        raise ValueError("snapshot_manifest_invalid")
    for name in ("core", "plugins"):
        if _inventory(snapshot / name) != manifest["trees"][name]:
            raise ValueError("snapshot_integrity_failed")
    return manifest


def materialize_snapshot(snapshot: Path, destination: Path) -> None:
    """Extract to a new staging directory; never replace a live installation."""
    snapshot, destination = Path(snapshot).absolute(), Path(destination).absolute()
    manifest = validate_snapshot(snapshot)
    _directory(destination.parent)
    if destination.is_relative_to(snapshot) or snapshot.is_relative_to(destination):
        raise ValueError("snapshot_overlapping_roots")
    if destination.exists() or destination.is_symlink():
        raise ValueError("snapshot_destination_exists")
    stage = Path(tempfile.mkdtemp(prefix=".restore-", dir=destination.parent))
    try:
        for name in ("core", "plugins"):
            shutil.copytree(snapshot / name, stage / name, symlinks=True)
            if _inventory(stage / name) != manifest["trees"][name]:
                raise ValueError("snapshot_integrity_failed")
        _sync_tree(stage)
        if destination.exists() or destination.is_symlink():
            raise ValueError("snapshot_destination_exists")
        os.rename(stage, destination)
        _sync_directory(destination.parent)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def snapshot_expired(snapshot: Path, *, now: float, protected: bool) -> bool:
    """Pure eligibility decision; no writer and no generation floor."""
    if type(protected) is not bool or type(now) not in (int, float) or not math.isfinite(now):
        raise ValueError("snapshot_invalid_expiration_input")
    manifest = validate_snapshot(snapshot)
    return not protected and now - manifest["created_at"] >= WINDOW_SECONDS
