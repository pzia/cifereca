"""#8771: isolated snapshot envelope, not yet connected to production.

The caller must hold the updater/package/runtime leases and supply a
qualified, quiescent installation. Only standard Core venv aliases and an
explicitly trusted host interpreter may be linked; other links and special
files are refused. Extraction targets a new, empty staging tree. Activation
and restoration at the original path remain cutover requirements.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import time
from uuid import uuid4

WINDOW_SECONDS = 86400
SCHEMA = 1
MAX_SNAPSHOT_ENTRIES = 30000
MAX_SNAPSHOT_BYTES = 2 * 1024 ** 3
MAX_SNAPSHOT_DEPTH = 64
MAX_MANIFEST_BYTES = 16 * 1024 ** 2
_CHUNK_BYTES = 1024 * 1024
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_FILE_FLAGS = (os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
               | getattr(os, "O_CLOEXEC", 0))


@contextmanager
def _closing(fd: int):
    try:
        yield fd
    finally:
        os.close(fd)


def _absolute(path: Path) -> Path:
    try:
        result = Path(path).absolute()
    except (OSError, RuntimeError):
        raise ValueError("snapshot_unsafe_directory") from None
    if ".." in result.parts:
        raise ValueError("snapshot_unsafe_directory")
    return result


def _fingerprint(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _open_directory(path: Path) -> int:
    path = _absolute(path)
    fd = None
    try:
        fd = os.open(path.anchor, _DIR_FLAGS)
        for part in path.parts[1:]:
            next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except OSError:
        if fd is not None:
            os.close(fd)
        raise ValueError("snapshot_unsafe_directory") from None


def _open_relative_directory(directory: int, relative: Path) -> int:
    fd = os.dup(directory)
    try:
        for part in relative.parts:
            next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except OSError:
        os.close(fd)
        raise


def _open_file(path: Path) -> int:
    path = _absolute(path)
    parent = _open_directory(path.parent)
    try:
        return os.open(path.name, _FILE_FLAGS, dir_fd=parent)
    finally:
        os.close(parent)


def _directory_unchanged(path: Path, fd: int, expected: os.stat_result) -> bool:
    try:
        current = _open_directory(path)
        try:
            return (_fingerprint(os.fstat(fd)) == _fingerprint(expected)
                    and _fingerprint(os.fstat(current)) == _fingerprint(expected))
        finally:
            os.close(current)
    except ValueError:
        return False


def _executable_identity(path: Path) -> tuple[int, int]:
    try:
        if not os.access(path, os.X_OK):
            raise ValueError("snapshot_untrusted_python")
        fd = _open_file(path)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111:
                raise ValueError("snapshot_untrusted_python")
            return info.st_dev, info.st_ino
        finally:
            os.close(fd)
    except OSError:
        raise ValueError("snapshot_untrusted_python") from None


def _venv_link(root: Path, relative: Path, target: str, python: Path | None) -> str:
    name = relative.as_posix()
    if name == ".venv/lib64" and target == "lib":
        library = _open_directory(root / ".venv/lib")
        os.close(library)
        return target
    if (relative.parent.as_posix() != ".venv/bin"
            or re.fullmatch(r"python(?:3(?:\.\d+)?)?", relative.name) is None):
        raise ValueError("snapshot_unsupported_entry")
    trusted = None
    trusted_identity = None
    if python is not None:
        python = Path(python)
        if not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK):
            raise ValueError("snapshot_untrusted_python")
        try:
            trusted = python.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ValueError("snapshot_untrusted_python") from None
        trusted_identity = _executable_identity(trusted)
    if os.path.isabs(target):
        if trusted is None or Path(target) not in (python, trusted):
            raise ValueError("snapshot_untrusted_python")
    elif re.fullmatch(r"python(?:3(?:\.\d+)?)?", target) is None:
        raise ValueError("snapshot_unsupported_entry")
    try:
        resolved = (root / relative).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("snapshot_untrusted_python") from None
    resolved_identity = _executable_identity(resolved)
    if os.path.isabs(target):
        if resolved != trusted or resolved_identity != trusted_identity:
            raise ValueError("snapshot_untrusted_python")
    elif resolved != trusted:
        if resolved.parent != root / ".venv/bin":
            raise ValueError("snapshot_untrusted_python")
    elif resolved_identity != trusted_identity:
        raise ValueError("snapshot_untrusted_python")
    return target


class _Budget:
    def __init__(self) -> None:
        self.entries = 0
        self.bytes = 0

    def add(self, info: os.stat_result) -> None:
        self.entries += 1
        if self.entries > MAX_SNAPSHOT_ENTRIES:
            raise ValueError("snapshot_entry_limit")
        if stat.S_ISREG(info.st_mode):
            if info.st_size < 0 or self.bytes + info.st_size > MAX_SNAPSHOT_BYTES:
                raise ValueError("snapshot_byte_limit")
            self.bytes += info.st_size


def _hash_file(directory: int, name: str, expected: os.stat_result) -> str:
    fd = os.open(name, _FILE_FLAGS, dir_fd=directory)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or _fingerprint(before) != _fingerprint(expected):
            raise ValueError("snapshot_source_changed")
        digest = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            data = os.read(fd, min(_CHUNK_BYTES, remaining))
            if not data:
                raise ValueError("snapshot_source_changed")
            digest.update(data)
            remaining -= len(data)
        if os.read(fd, 1):
            raise ValueError("snapshot_source_changed")
        if (_fingerprint(os.fstat(fd)) != _fingerprint(before)
                or _fingerprint(os.stat(name, dir_fd=directory, follow_symlinks=False))
                != _fingerprint(before)):
            raise ValueError("snapshot_source_changed")
        return digest.hexdigest()
    finally:
        os.close(fd)


def _inventory(root: Path, *, core: bool = False, python: Path | None = None,
               budget: _Budget | None = None) -> dict:
    root = _absolute(root)
    budget = _Budget() if budget is None else budget
    root_fd = _open_directory(root)
    rows = {}
    try:
        root_before = os.fstat(root_fd)

        def scan(directory: int, prefix: str, depth: int) -> None:
            for name in sorted(os.listdir(directory)):
                if not name or name in (".", "..") or "/" in name:
                    raise ValueError("snapshot_unsupported_entry")
                try:
                    name.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError("snapshot_unsupported_entry") from None
                entry_depth = depth + 1
                if entry_depth > MAX_SNAPSHOT_DEPTH:
                    raise ValueError("snapshot_depth_limit")
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                budget.add(info)
                relative = prefix + name
                mode = stat.S_IMODE(info.st_mode)
                if stat.S_ISDIR(info.st_mode):
                    rows[relative] = {"kind": "directory", "mode": mode}
                    child = os.open(name, _DIR_FLAGS, dir_fd=directory)
                    try:
                        if _fingerprint(os.fstat(child)) != _fingerprint(info):
                            raise ValueError("snapshot_source_changed")
                        scan(child, relative + "/", entry_depth)
                        if (_fingerprint(os.stat(name, dir_fd=directory, follow_symlinks=False))
                                != _fingerprint(info)):
                            raise ValueError("snapshot_source_changed")
                    finally:
                        os.close(child)
                elif stat.S_ISLNK(info.st_mode) and core:
                    target = os.readlink(name, dir_fd=directory)
                    _venv_link(root, Path(relative), target, python)
                    if os.readlink(name, dir_fd=directory) != target:
                        raise ValueError("snapshot_source_changed")
                    rows[relative] = {"kind": "symlink", "target": target}
                elif stat.S_ISREG(info.st_mode):
                    digest = _hash_file(directory, name, info)
                    rows[relative] = {"kind": "file", "mode": mode, "size": info.st_size,
                                      "sha256": digest}
                else:
                    raise ValueError("snapshot_unsupported_entry")

        scan(root_fd, "", 0)
        if not _directory_unchanged(root, root_fd, root_before):
            raise ValueError("snapshot_source_changed")
        return rows
    except ValueError:
        raise
    except (OSError, RuntimeError):
        raise ValueError("snapshot_source_changed") from None
    finally:
        os.close(root_fd)


def _write_all(fd: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(fd, remaining)
        if written <= 0:
            raise OSError("snapshot_write_failed")
        remaining = remaining[written:]


def _copy_file(source: int, destination: int, name: str, row: dict,
               changed_error: str) -> None:
    source_fd = os.open(name, _FILE_FLAGS, dir_fd=source)
    destination_fd = None
    try:
        before = os.fstat(source_fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_size != row["size"]
                or stat.S_IMODE(before.st_mode) != row["mode"]):
            raise ValueError(changed_error)
        destination_fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=destination)
        digest = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            data = os.read(source_fd, min(_CHUNK_BYTES, remaining))
            if not data:
                raise ValueError(changed_error)
            digest.update(data)
            _write_all(destination_fd, data)
            remaining -= len(data)
        if os.read(source_fd, 1) or digest.hexdigest() != row["sha256"]:
            raise ValueError(changed_error)
        if (_fingerprint(os.fstat(source_fd)) != _fingerprint(before)
                or _fingerprint(os.stat(name, dir_fd=source, follow_symlinks=False))
                != _fingerprint(before)):
            raise ValueError(changed_error)
        os.fchmod(destination_fd, row["mode"])
        os.utime(destination_fd, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.fsync(destination_fd)
    finally:
        if destination_fd is not None:
            os.close(destination_fd)
        os.close(source_fd)


def _copy_tree(source: Path, destination: Path, rows: dict, *, core: bool,
               python: Path | None, changed_error: str) -> None:
    source = _absolute(source)
    destination = _absolute(destination)
    with ExitStack() as stack:
        source_root = stack.enter_context(_closing(_open_directory(source)))
        destination_parent = stack.enter_context(_closing(_open_directory(destination.parent)))
        source_before = os.fstat(source_root)
        os.mkdir(destination.name, 0o700, dir_fd=destination_parent)
        destination_root = stack.enter_context(_closing(
            os.open(destination.name, _DIR_FLAGS, dir_fd=destination_parent)))
        ordered = sorted(rows, key=lambda name: (len(Path(name).parts), name))
        for relative in ordered:
            row = rows[relative]
            path = Path(relative)
            with ExitStack() as parents:
                source_parent = parents.enter_context(_closing(
                    _open_relative_directory(source_root, path.parent)))
                destination_parent_fd = parents.enter_context(_closing(
                    _open_relative_directory(destination_root, path.parent)))
                if row["kind"] == "directory":
                    os.mkdir(path.name, 0o700, dir_fd=destination_parent_fd)
                elif row["kind"] == "file":
                    _copy_file(source_parent, destination_parent_fd, path.name, row, changed_error)
                elif row["kind"] == "symlink" and core:
                    target = row["target"]
                    _venv_link(source, path, target, python)
                    if os.readlink(path.name, dir_fd=source_parent) != target:
                        raise ValueError(changed_error)
                    os.symlink(target, path.name, dir_fd=destination_parent_fd)
                else:
                    raise ValueError("snapshot_unsupported_entry")
        for relative in sorted((name for name, row in rows.items()
                                if row["kind"] == "directory"),
                               key=lambda name: (len(Path(name).parts), name), reverse=True):
            path = Path(relative)
            row = rows[relative]
            with ExitStack() as parents:
                source_parent = parents.enter_context(_closing(
                    _open_relative_directory(source_root, path.parent)))
                destination_parent_fd = parents.enter_context(_closing(
                    _open_relative_directory(destination_root, path.parent)))
                info = os.stat(path.name, dir_fd=source_parent, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != row["mode"]:
                    raise ValueError(changed_error)
                child = parents.enter_context(_closing(
                    os.open(path.name, _DIR_FLAGS, dir_fd=destination_parent_fd)))
                os.fchmod(child, row["mode"])
                os.utime(child, ns=(info.st_atime_ns, info.st_mtime_ns))
                os.fsync(child)
        os.fchmod(destination_root, stat.S_IMODE(source_before.st_mode))
        os.utime(destination_root, ns=(source_before.st_atime_ns, source_before.st_mtime_ns))
        os.fsync(destination_root)
        if not _directory_unchanged(source, source_root, source_before):
            raise ValueError(changed_error)


def _write_manifest(stage: Path, payload: bytes) -> None:
    if len(payload) > MAX_MANIFEST_BYTES:
        raise ValueError("snapshot_manifest_limit")
    directory = _open_directory(stage)
    fd = None
    try:
        fd = os.open("manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=directory)
        _write_all(fd, payload)
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.fsync(directory)
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


def _read_manifest(snapshot: Path) -> tuple[dict, set[str]]:
    directory = _open_directory(snapshot)
    fd = None
    try:
        names = set(os.listdir(directory))
        info = os.stat("manifest.json", dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("snapshot_manifest_invalid")
        if info.st_size > MAX_MANIFEST_BYTES:
            raise ValueError("snapshot_manifest_limit")
        fd = os.open("manifest.json", _FILE_FLAGS, dir_fd=directory)
        before = os.fstat(fd)
        if _fingerprint(before) != _fingerprint(info):
            raise ValueError("snapshot_manifest_invalid")
        chunks = []
        remaining = before.st_size
        while remaining:
            data = os.read(fd, min(_CHUNK_BYTES, remaining))
            if not data:
                raise ValueError("snapshot_manifest_invalid")
            chunks.append(data)
            remaining -= len(data)
        if os.read(fd, 1):
            raise ValueError("snapshot_manifest_limit")
        if (_fingerprint(os.fstat(fd)) != _fingerprint(before)
                or _fingerprint(os.stat("manifest.json", dir_fd=directory,
                                       follow_symlinks=False)) != _fingerprint(before)):
            raise ValueError("snapshot_manifest_invalid")
        payload = b"".join(chunks)
        if len(payload) > MAX_MANIFEST_BYTES:
            raise ValueError("snapshot_manifest_limit")
        try:
            manifest = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError):
            raise ValueError("snapshot_manifest_invalid") from None
        return manifest, names
    except ValueError:
        raise
    except OSError:
        raise ValueError("snapshot_manifest_invalid") from None
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


def create_snapshot(store: Path, core: Path, plugins: Path, *, now: float | None = None,
                    python: Path | None = None) -> Path:
    """Publish a verified standalone envelope under an existing private store."""
    store, core, plugins = (_absolute(p) for p in (store, core, plugins))
    for path in (store, core, plugins):
        fd = _open_directory(path)
        os.close(fd)
    for left, right in ((store, core), (store, plugins), (core, plugins)):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError("snapshot_overlapping_roots")
    stamp = time.time() if now is None else now
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
        raise ValueError("snapshot_invalid_timestamp")
    budget = _Budget()
    trees = {}
    for name, source in (("core", core), ("plugins", plugins)):
        trees[name] = _inventory(source, core=name == "core", python=python, budget=budget)
    identifier = uuid4().hex
    target = store / identifier
    stage_name = ".snapshot-" + uuid4().hex
    stage = store / stage_name
    store_fd = _open_directory(store)
    stage_created = False
    try:
        os.mkdir(stage_name, 0o700, dir_fd=store_fd)
        stage_created = True
        for name, source in (("core", core), ("plugins", plugins)):
            _copy_tree(source, stage / name, trees[name], core=name == "core",
                       python=python, changed_error="snapshot_source_changed")
        copied_budget = _Budget()
        source_budget = _Budget()
        for name, source in (("core", core), ("plugins", plugins)):
            policy = {"core": name == "core", "python": python}
            if _inventory(stage / name, budget=copied_budget, **policy) != trees[name]:
                raise ValueError("snapshot_integrity_failed")
            if _inventory(source, budget=source_budget, **policy) != trees[name]:
                raise ValueError("snapshot_source_changed")
        manifest = {"schema": SCHEMA, "id": identifier, "created_at": stamp,
                    "trees": trees}
        payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")
        _write_manifest(stage, payload)
        stage_fd = _open_directory(stage)
        try:
            os.fsync(stage_fd)
        finally:
            os.close(stage_fd)
        try:
            os.stat(identifier, dir_fd=store_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("snapshot_target_exists")
        os.rename(stage_name, identifier, src_dir_fd=store_fd, dst_dir_fd=store_fd)
        stage_created = False
        os.fsync(store_fd)
        return target
    finally:
        try:
            if stage_created:
                shutil.rmtree(stage)
        finally:
            os.close(store_fd)


def validate_snapshot(snapshot: Path, *, python: Path | None = None) -> dict:
    snapshot = _absolute(snapshot)
    manifest, names = _read_manifest(snapshot)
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
            or names != {"manifest.json", "core", "plugins"}):
        raise ValueError("snapshot_manifest_invalid")
    budget = _Budget()
    for name in ("core", "plugins"):
        if _inventory(snapshot / name, core=name == "core", python=python,
                      budget=budget) != manifest["trees"][name]:
            raise ValueError("snapshot_integrity_failed")
    return manifest


def materialize_snapshot(snapshot: Path, destination: Path, *, python: Path | None = None) -> None:
    """Extract to a new staging directory; never replace a live installation."""
    snapshot, destination = _absolute(snapshot), _absolute(destination)
    manifest = validate_snapshot(snapshot, python=python)
    parent = _open_directory(destination.parent)
    stage_name = ".restore-" + uuid4().hex
    stage = destination.parent / stage_name
    stage_created = False
    try:
        if destination.is_relative_to(snapshot) or snapshot.is_relative_to(destination):
            raise ValueError("snapshot_overlapping_roots")
        if not destination.name:
            raise ValueError("snapshot_destination_exists")
        try:
            os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("snapshot_destination_exists")
        os.mkdir(stage_name, 0o700, dir_fd=parent)
        stage_created = True
        for name in ("core", "plugins"):
            _copy_tree(snapshot / name, stage / name, manifest["trees"][name],
                       core=name == "core", python=python,
                       changed_error="snapshot_integrity_failed")
        budget = _Budget()
        for name in ("core", "plugins"):
            if _inventory(stage / name, core=name == "core", python=python,
                          budget=budget) != manifest["trees"][name]:
                raise ValueError("snapshot_integrity_failed")
        if validate_snapshot(snapshot, python=python) != manifest:
            raise ValueError("snapshot_integrity_failed")
        stage_fd = _open_directory(stage)
        try:
            os.fsync(stage_fd)
        finally:
            os.close(stage_fd)
        try:
            os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("snapshot_destination_exists")
        os.rename(stage_name, destination.name, src_dir_fd=parent, dst_dir_fd=parent)
        stage_created = False
        os.fsync(parent)
    finally:
        try:
            if stage_created:
                shutil.rmtree(stage)
        finally:
            os.close(parent)


def snapshot_expired(snapshot: Path, *, now: float, protected: bool,
                     python: Path | None = None) -> bool:
    """Pure eligibility decision; no writer and no generation floor."""
    if (type(protected) is not bool or type(now) not in (int, float)
            or not math.isfinite(now) or now < 0):
        raise ValueError("snapshot_invalid_expiration_input")
    manifest = validate_snapshot(snapshot, python=python)
    return not protected and now - manifest["created_at"] >= WINDOW_SECONDS
