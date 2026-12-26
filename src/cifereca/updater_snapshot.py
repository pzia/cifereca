"""#8771: isolated snapshot envelope, not yet connected to production.

The caller must hold the updater/package/runtime leases and supply a
qualified, quiescent installation. Only standard Core venv aliases and an
explicitly trusted host interpreter may be linked; other links and special
files are refused. With active_packages=True, plugins is a PackageStore root:
only non-null current.json active versions and their exact pointers are copied.
managed_packages also preserves exact pointers for inactive managed packages
and explicit absent markers, never their historical payloads. An optional
technical root contains only an exact plugins-state.json, while explicit
technical_config evidence can instead prove its absence; other user
configuration, legacy layouts and production activation remain outside.
Extraction targets a new, empty staging tree. Original-path Core restoration is
isolated in updater_snapshot_core_restore.py; install_source/rollback cutover,
legacy migration and retention writing remain outside this module.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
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
MAX_PACKAGE_POINTER_BYTES = 64 * 1024
MAX_PLUGIN_MANIFEST_BYTES = 8 * 1024 ** 2
MAX_TECHNICAL_CONFIG_BYTES = 64 * 1024
_CHUNK_BYTES = 1024 * 1024
_PACKAGE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,127}$")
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

    def add_entry(self) -> None:
        self.entries += 1
        if self.entries > MAX_SNAPSHOT_ENTRIES:
            raise ValueError("snapshot_entry_limit")

    def add_bytes(self, size: int) -> None:
        if type(size) is not int or size < 0 or self.bytes + size > MAX_SNAPSHOT_BYTES:
            raise ValueError("snapshot_byte_limit")
        self.bytes += size

    def _consume(self, size: int | None) -> None:
        self.add_entry()
        if size is not None:
            self.add_bytes(size)

    def add(self, info: os.stat_result) -> None:
        self._consume(info.st_size if stat.S_ISREG(info.st_mode) else None)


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
               python: Path | None, changed_error: str,
               _after_create: Callable[[Path, os.stat_result], None] | None = None) -> None:
    source = _absolute(source)
    destination = _absolute(destination)
    with ExitStack() as stack:
        source_root = stack.enter_context(_closing(_open_directory(source)))
        destination_parent = stack.enter_context(_closing(_open_directory(destination.parent)))
        source_before = os.fstat(source_root)
        os.mkdir(destination.name, 0o700, dir_fd=destination_parent)
        destination_root = stack.enter_context(_closing(
            os.open(destination.name, _DIR_FLAGS, dir_fd=destination_parent)))
        if _after_create is not None:
            _after_create(destination, os.fstat(destination_root))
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


def _parse_json(payload: bytes, code: str):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(code)
            result[key] = value
        return result

    try:
        return json.loads(payload.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError(code) from None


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
        manifest = _parse_json(payload, "snapshot_manifest_invalid")
        return manifest, names
    except ValueError:
        raise
    except OSError:
        raise ValueError("snapshot_manifest_invalid") from None
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


def _read_json_entry(root: Path, relative: Path, *, limit: int, code: str):
    root = _absolute(root)
    relative = Path(relative)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ValueError(code)
    root_fd = None
    parent = None
    fd = None
    try:
        root_fd = _open_directory(root)
        parent = _open_relative_directory(root_fd, relative.parent)
        info = os.stat(relative.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not 0 <= info.st_size <= limit:
            raise ValueError(code)
        fd = os.open(relative.name, _FILE_FLAGS, dir_fd=parent)
        before = os.fstat(fd)
        if _fingerprint(before) != _fingerprint(info):
            raise ValueError(code)
        digest = hashlib.sha256()
        chunks = []
        remaining = before.st_size
        while remaining:
            data = os.read(fd, min(_CHUNK_BYTES, remaining))
            if not data:
                raise ValueError(code)
            chunks.append(data)
            digest.update(data)
            remaining -= len(data)
        if os.read(fd, 1):
            raise ValueError(code)
        if (_fingerprint(os.fstat(fd)) != _fingerprint(before)
                or _fingerprint(os.stat(relative.name, dir_fd=parent,
                                       follow_symlinks=False)) != _fingerprint(before)):
            raise ValueError(code)
        value = _parse_json(b"".join(chunks), code)
        row = {"kind": "file", "mode": stat.S_IMODE(before.st_mode),
               "size": before.st_size, "sha256": digest.hexdigest()}
        return value, row
    except ValueError:
        raise
    except (OSError, RuntimeError):
        raise ValueError(code) from None
    finally:
        if fd is not None:
            os.close(fd)
        if parent is not None:
            os.close(parent)
        if root_fd is not None:
            os.close(root_fd)


def _technical_config_row(path: Path, budget: _Budget | None = None) -> dict:
    path = _absolute(path)
    if path.name != "plugins-state.json":
        raise ValueError("snapshot_technical_config_invalid")
    value, row = _read_json_entry(
        path.parent, Path(path.name), limit=MAX_TECHNICAL_CONFIG_BYTES,
        code="snapshot_technical_config_invalid")
    required = {"enabled", "priority", "active_packages", "identity_enabled"}
    if (type(value) is not dict or not set(value) <= required
            or any(type(value[key]) is not dict for key in value)):
        raise ValueError("snapshot_technical_config_invalid")
    if budget is not None:
        budget.add_entry()
        budget.add_bytes(row["size"])
    return row


def _technical_config_state(path: Path, budget: _Budget | None = None) -> dict | None:
    path = _absolute(path)
    if path.name != "plugins-state.json":
        raise ValueError("snapshot_technical_config_invalid")
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        parent = path.parent
        while True:
            try:
                parent_info = os.stat(parent, follow_symlinks=False)
            except FileNotFoundError:
                if parent.parent == parent:
                    raise ValueError("snapshot_technical_config_invalid") from None
                parent = parent.parent
                continue
            except OSError:
                raise ValueError("snapshot_technical_config_invalid") from None
            if not stat.S_ISDIR(parent_info.st_mode):
                raise ValueError("snapshot_technical_config_invalid")
            descriptor = _open_directory(parent)
            os.close(descriptor)
            return None
    except OSError:
        raise ValueError("snapshot_technical_config_invalid") from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("snapshot_technical_config_invalid")
    return _technical_config_row(path, budget)


def _safe_component(value, code: str, *, package: bool = False) -> str:
    if (type(value) is not str or not value or not value.isascii()
            or len(value.encode("utf-8")) > 255 or value.startswith(".")
            or value in {".", ".."} or Path(value).name != value
            or "/" in value or "\\" in value or "\x00" in value
            or (package and _PACKAGE_ID.fullmatch(value) is None)):
        raise ValueError(code)
    return value


def _active_package_projection(root: Path, budget: _Budget):
    root = _absolute(root)
    root_fd = _open_directory(root)
    rows = {}
    metadata = {}
    copies = []
    try:
        with os.scandir(root_fd) as package_entries:
            for package_entry in package_entries:
                package_id = _safe_component(
                    package_entry.name, "snapshot_package_projection_invalid", package=True)
                budget.add_entry()
                package = root / package_id
                pointer, pointer_row = _read_json_entry(
                    package, Path("current.json"), limit=MAX_PACKAGE_POINTER_BYTES,
                    code="snapshot_package_pointer_invalid")
                if (type(pointer) is not dict or "active" not in pointer
                        or not set(pointer).issubset({"active", "previous", "rollback_expired"})):
                    raise ValueError("snapshot_package_pointer_invalid")
                active = pointer["active"]
                previous = pointer.get("previous")
                if active is not None:
                    _safe_component(active, "snapshot_package_pointer_invalid")
                if previous is not None:
                    _safe_component(previous, "snapshot_package_pointer_invalid")
                expired_invalid = (
                    "rollback_expired" in pointer
                    and type(pointer["rollback_expired"]) is not bool
                )
                if expired_invalid or (pointer.get("rollback_expired") is True
                                       and previous is not None):
                    raise ValueError("snapshot_package_pointer_invalid")
                package_fd = _open_directory(package)
                try:
                    package_info = os.fstat(package_fd)
                    version_info = None
                    with os.scandir(package_fd) as entries:
                        for entry in entries:
                            name = _safe_component(
                                entry.name, "snapshot_package_projection_invalid")
                            budget.add_entry()
                            info = entry.stat(follow_symlinks=False)
                            if name == "versions":
                                raise ValueError("snapshot_legacy_packages_unsupported")
                            if name == "current.json":
                                if not stat.S_ISREG(info.st_mode):
                                    raise ValueError("snapshot_package_pointer_invalid")
                                continue
                            if not stat.S_ISDIR(info.st_mode):
                                raise ValueError("snapshot_package_projection_invalid")
                            if name == active:
                                version_info = info
                finally:
                    os.close(package_fd)
                if active is None:
                    continue
                budget.add_bytes(pointer_row["size"])
                if version_info is None:
                    raise ValueError("snapshot_package_projection_invalid")
                version_root = package / active
                version_rows = _inventory(version_root, budget=budget)
                manifest_row = version_rows.get("cifereca-plugin.json")
                if not isinstance(manifest_row, dict) or manifest_row.get("kind") != "file":
                    raise ValueError("snapshot_plugin_manifest_invalid")
                plugin_manifest, read_row = _read_json_entry(
                    version_root, Path("cifereca-plugin.json"), limit=MAX_PLUGIN_MANIFEST_BYTES,
                    code="snapshot_plugin_manifest_invalid")
                if read_row != manifest_row:
                    raise ValueError("snapshot_source_changed")
                identity = (plugin_manifest.get("package")
                            if isinstance(plugin_manifest, dict) else None)
                if (not isinstance(identity, dict) or identity.get("id") != package_id
                        or identity.get("version") != active):
                    raise ValueError("snapshot_plugin_manifest_identity")
                rows[package_id] = {
                    "kind": "directory", "mode": stat.S_IMODE(package_info.st_mode)}
                rows[f"{package_id}/current.json"] = pointer_row
                rows[f"{package_id}/{active}"] = {
                    "kind": "directory", "mode": stat.S_IMODE(version_info.st_mode)}
                for relative, row in version_rows.items():
                    rows[f"{package_id}/{active}/{relative}"] = row
                metadata[package_id] = {
                    "version": active,
                    "pointer_sha256": pointer_row["sha256"],
                    "manifest_sha256": manifest_row["sha256"],
                }
                copies.append({"package_id": package_id, "package": package,
                               "package_info": package_info, "version": active,
                               "source": version_root, "rows": version_rows,
                               "pointer": pointer_row})
    finally:
        os.close(root_fd)
    copies.sort(key=lambda item: item["package_id"])
    return rows, metadata, copies


def _managed_package_projection(root: Path, rows: dict, metadata: dict, copies: list[dict],
                                package_ids: list[str], budget: _Budget) -> dict:
    root = _absolute(root)
    managed = {}
    root_fd = _open_directory(root)
    try:
        for package_id in package_ids:
            package = root / package_id
            try:
                package_info = os.stat(package_id, dir_fd=root_fd, follow_symlinks=False)
            except FileNotFoundError:
                if package_id in metadata or any(
                        key == package_id or key.startswith(package_id + "/") for key in rows):
                    raise ValueError("snapshot_source_changed")
                managed[package_id] = {
                    "present": False, "pointer_sha256": None, "active": None,
                }
                continue
            if not stat.S_ISDIR(package_info.st_mode):
                raise ValueError("snapshot_package_projection_invalid")
            budget.add_entry()
            if package_id in metadata:
                active = metadata[package_id]["version"]
                pointer_sha256 = metadata[package_id]["pointer_sha256"]
            else:
                active = None
                pointer, pointer_row = _read_json_entry(
                    package, Path("current.json"), limit=MAX_PACKAGE_POINTER_BYTES,
                    code="snapshot_package_pointer_invalid")
                if type(pointer) is not dict or pointer.get("active") is not None:
                    raise ValueError("snapshot_package_pointer_invalid")
                pointer_sha256 = pointer_row["sha256"]
                budget.add_bytes(pointer_row["size"])
                rows[package_id] = {
                    "kind": "directory", "mode": stat.S_IMODE(package_info.st_mode),
                }
                rows[f"{package_id}/current.json"] = pointer_row
                copies.append({"package_id": package_id, "package": package,
                               "package_info": package_info, "version": None,
                               "source": None, "rows": {}, "pointer": pointer_row})
            managed[package_id] = {
                "present": True, "pointer_sha256": pointer_sha256, "active": active,
            }
    finally:
        os.close(root_fd)
    copies.sort(key=lambda item: item["package_id"])
    return managed


def _copy_technical_config(source: Path, stage: Path, row: dict) -> None:
    source = _absolute(source)
    stage = _absolute(stage)
    with ExitStack() as stack:
        source_parent = stack.enter_context(_closing(_open_directory(source.parent)))
        stage_parent = stack.enter_context(_closing(_open_directory(stage)))
        os.mkdir("technical", 0o700, dir_fd=stage_parent)
        destination = stack.enter_context(_closing(
            os.open("technical", _DIR_FLAGS, dir_fd=stage_parent)))
        _copy_file(source_parent, destination, source.name, row, "snapshot_source_changed")
        os.fsync(destination)
        os.fsync(stage_parent)


def _copy_active_packages(root: Path, destination: Path, copies: list[dict]) -> None:
    root = _absolute(root)
    destination = _absolute(destination)
    with ExitStack() as stack:
        source_root = stack.enter_context(_closing(_open_directory(root)))
        source_before = os.fstat(source_root)
        parent = stack.enter_context(_closing(_open_directory(destination.parent)))
        os.mkdir(destination.name, 0o700, dir_fd=parent)
        destination_root = stack.enter_context(_closing(
            os.open(destination.name, _DIR_FLAGS, dir_fd=parent)))
        for item in copies:
            os.mkdir(item["package_id"], 0o700, dir_fd=destination_root)
            package_fd = os.open(item["package_id"], _DIR_FLAGS, dir_fd=destination_root)
            try:
                source_package = _open_directory(item["package"])
                try:
                    _copy_file(source_package, package_fd, "current.json", item["pointer"],
                               "snapshot_source_changed")
                finally:
                    os.close(source_package)
                if item["version"] is not None:
                    _copy_tree(item["source"], destination / item["package_id"] / item["version"],
                               item["rows"], core=False, python=None,
                               changed_error="snapshot_source_changed")
                info = item["package_info"]
                os.fchmod(package_fd, stat.S_IMODE(info.st_mode))
                os.utime(package_fd, ns=(info.st_atime_ns, info.st_mtime_ns))
                os.fsync(package_fd)
            finally:
                os.close(package_fd)
        os.fchmod(destination_root, stat.S_IMODE(source_before.st_mode))
        os.utime(destination_root, ns=(source_before.st_atime_ns, source_before.st_mtime_ns))
        os.fsync(destination_root)
        if not _directory_unchanged(root, source_root, source_before):
            raise ValueError("snapshot_source_changed")


def _validate_active_packages(metadata, rows, managed=None) -> None:
    code = "snapshot_manifest_invalid"
    managed = {} if managed is None else managed
    if type(metadata) is not dict or type(rows) is not dict or type(managed) is not dict:
        raise ValueError(code)
    for package_id, row in metadata.items():
        _safe_component(package_id, code, package=True)
        if (not isinstance(row, dict)
                or set(row) != {"version", "pointer_sha256", "manifest_sha256"}):
            raise ValueError(code)
        version = _safe_component(row["version"], code)
        for key in ("pointer_sha256", "manifest_sha256"):
            digest = row[key]
            if (type(digest) is not str or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                raise ValueError(code)
        required = {
            package_id: "directory",
            f"{package_id}/current.json": "file",
            f"{package_id}/{version}": "directory",
            f"{package_id}/{version}/cifereca-plugin.json": "file",
        }
        for relative, kind in required.items():
            candidate = rows.get(relative)
            if not isinstance(candidate, dict) or candidate.get("kind") != kind:
                raise ValueError(code)
        if (rows[f"{package_id}/current.json"].get("sha256") != row["pointer_sha256"]
                or rows[f"{package_id}/{version}/cifereca-plugin.json"].get("sha256")
                != row["manifest_sha256"]):
            raise ValueError(code)
    for relative, row in rows.items():
        if type(relative) is not str or not isinstance(row, dict):
            raise ValueError(code)
        parts = relative.split("/")
        if not parts or any(not part for part in parts):
            raise ValueError(code)
        package_id = parts[0]
        if package_id not in metadata:
            managed_row = managed.get(package_id)
            if (not isinstance(managed_row, dict) or managed_row.get("present") is not True
                    or managed_row.get("active") is not None):
                raise ValueError(code)
            if len(parts) == 1:
                if row.get("kind") != "directory":
                    raise ValueError(code)
            elif len(parts) != 2 or parts[1] != "current.json" or row.get("kind") != "file":
                raise ValueError(code)
            continue
        version = metadata[package_id]["version"]
        if len(parts) == 1:
            if row.get("kind") != "directory":
                raise ValueError(code)
        elif parts[1] == "current.json":
            if len(parts) != 2 or row.get("kind") != "file":
                raise ValueError(code)
        elif parts[1] == version:
            if len(parts) == 2 and row.get("kind") != "directory":
                raise ValueError(code)
            if row.get("kind") not in {"directory", "file"}:
                raise ValueError(code)
        else:
            raise ValueError(code)


def _validate_managed_packages(managed, metadata, rows) -> None:
    code = "snapshot_manifest_invalid"
    if type(managed) is not dict:
        raise ValueError(code)
    for package_id, row in managed.items():
        _safe_component(package_id, code, package=True)
        if (not isinstance(row, dict)
                or set(row) != {"present", "pointer_sha256", "active"}
                or type(row["present"]) is not bool):
            raise ValueError(code)
        active = row["active"]
        if active is not None:
            _safe_component(active, code)
        digest = row["pointer_sha256"]
        if digest is not None and (type(digest) is not str or len(digest) != 64
                                   or any(c not in "0123456789abcdef" for c in digest)):
            raise ValueError(code)
        package_row = rows.get(package_id)
        pointer_row = rows.get(f"{package_id}/current.json")
        if not row["present"]:
            if (active is not None or digest is not None or package_id in metadata
                    or package_row is not None or pointer_row is not None
                    or any(key.startswith(package_id + "/") for key in rows)):
                raise ValueError(code)
            continue
        if not isinstance(package_row, dict) or package_row.get("kind") != "directory":
            raise ValueError(code)
        if active is not None:
            active_row = metadata.get(package_id)
            if (not isinstance(active_row, dict) or active_row.get("version") != active
                    or active_row.get("pointer_sha256") != digest):
                raise ValueError(code)
        else:
            if package_id in metadata:
                raise ValueError(code)
            if digest is None:
                if pointer_row is not None:
                    raise ValueError(code)
            elif (not isinstance(pointer_row, dict) or pointer_row.get("kind") != "file"
                  or pointer_row.get("sha256") != digest):
                raise ValueError(code)


def _rename_noreplace(directory: int, staged: str, target: str, code: str) -> None:
    from .core.device_usb_file_commit import _rename_exclusive
    try:
        _rename_exclusive(directory, staged, target)
    except FileExistsError:
        raise ValueError(code) from None


def create_snapshot(store: Path, core: Path, plugins: Path, *, now: float | None = None,
                    python: Path | None = None, active_packages: bool = False,
                    enabled_plugins: Iterable[str] | None = None,
                    managed_packages: Iterable[str] | None = None,
                    technical_config: Path | None = None) -> Path:
    """Publish a verified standalone envelope under an existing private store."""
    store, core, plugins = (_absolute(p) for p in (store, core, plugins))
    for path in (store, core, plugins):
        fd = _open_directory(path)
        os.close(fd)
    for left, right in ((store, core), (store, plugins), (core, plugins)):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError("snapshot_overlapping_roots")
    if technical_config is not None:
        technical_config = _absolute(technical_config)
        if any(technical_config.is_relative_to(path) or path.is_relative_to(technical_config)
               for path in (store, core, plugins)):
            raise ValueError("snapshot_overlapping_roots")
    stamp = time.time() if now is None else now
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
        raise ValueError("snapshot_invalid_timestamp")
    if type(active_packages) is not bool:
        raise ValueError("snapshot_invalid_projection")
    if enabled_plugins is not None and not active_packages:
        raise ValueError("snapshot_qualification_requires_active_packages")
    managed_ids = None
    if managed_packages is not None:
        if not active_packages:
            raise ValueError("snapshot_managed_requires_active_packages")
        if isinstance(managed_packages, (str, bytes)) or not isinstance(managed_packages, Iterable):
            raise ValueError("snapshot_managed_packages_invalid")
        managed_ids = list(managed_packages)
        if (any(type(package_id) is not str for package_id in managed_ids)
                or len(set(managed_ids)) != len(managed_ids)):
            raise ValueError("snapshot_managed_packages_invalid")
        for package_id in managed_ids:
            _safe_component(package_id, "snapshot_managed_packages_invalid", package=True)
        managed_ids.sort()
    budget = _Budget()
    trees = {"core": _inventory(core, core=True, python=python, budget=budget)}
    technical_row = (_technical_config_state(technical_config, budget)
                     if technical_config is not None else None)
    if technical_row is not None:
        trees["technical"] = {"plugins-state.json": technical_row}
    projection_metadata = None
    managed_metadata = None
    copies = []
    if active_packages:
        trees["plugins"], projection_metadata, copies = _active_package_projection(plugins, budget)
        if managed_ids is not None:
            managed_metadata = _managed_package_projection(
                plugins, trees["plugins"], projection_metadata, copies, managed_ids, budget)
    else:
        trees["plugins"] = _inventory(plugins, python=python, budget=budget)
    identifier = uuid4().hex
    target = store / identifier
    stage_name = ".snapshot-" + uuid4().hex
    stage = store / stage_name
    store_fd = _open_directory(store)
    stage_created = False
    try:
        os.mkdir(stage_name, 0o700, dir_fd=store_fd)
        stage_created = True
        _copy_tree(core, stage / "core", trees["core"], core=True,
                   python=python, changed_error="snapshot_source_changed")
        if active_packages:
            _copy_active_packages(plugins, stage / "plugins", copies)
        else:
            _copy_tree(plugins, stage / "plugins", trees["plugins"], core=False,
                       python=python, changed_error="snapshot_source_changed")
        if technical_row is not None:
            _copy_technical_config(technical_config, stage, technical_row)
        copied_budget = _Budget()
        source_budget = _Budget()
        if _inventory(stage / "core", core=True, python=python,
                      budget=copied_budget) != trees["core"]:
            raise ValueError("snapshot_integrity_failed")
        if active_packages:
            if _inventory(stage / "plugins", budget=copied_budget) != trees["plugins"]:
                raise ValueError("snapshot_integrity_failed")
        elif _inventory(stage / "plugins", python=python,
                        budget=copied_budget) != trees["plugins"]:
            raise ValueError("snapshot_integrity_failed")
        if technical_row is not None and _inventory(
                stage / "technical", budget=copied_budget) != trees["technical"]:
            raise ValueError("snapshot_integrity_failed")
        qualification = None
        if enabled_plugins is not None:
            from .updater_snapshot_qualification import _qualify_with_plan
            qualification = _qualify_with_plan(
                core, plugins, enabled_plugins,
                (trees["plugins"], projection_metadata, copies))
        if _inventory(core, core=True, python=python,
                      budget=source_budget) != trees["core"]:
            raise ValueError("snapshot_source_changed")
        if active_packages:
            current_rows, current_metadata, current_copies = _active_package_projection(
                plugins, source_budget)
            current_managed = None
            if managed_ids is not None:
                current_managed = _managed_package_projection(
                    plugins, current_rows, current_metadata, current_copies,
                    managed_ids, source_budget)
            if (current_rows != trees["plugins"] or current_metadata != projection_metadata
                    or current_managed != managed_metadata):
                raise ValueError("snapshot_source_changed")
            _validate_active_packages(projection_metadata, trees["plugins"], managed_metadata)
            if managed_metadata is not None:
                _validate_managed_packages(managed_metadata, projection_metadata, trees["plugins"])
        elif _inventory(plugins, python=python,
                        budget=source_budget) != trees["plugins"]:
            raise ValueError("snapshot_source_changed")
        if technical_config is not None and _technical_config_state(
                technical_config, source_budget) != technical_row:
            raise ValueError("snapshot_source_changed")
        manifest = {"schema": SCHEMA, "id": identifier, "created_at": stamp,
                    "trees": trees}
        if technical_config is not None:
            manifest["technical_config"] = {"exists": technical_row is not None}
        if active_packages:
            manifest["active_packages"] = projection_metadata
        if managed_metadata is not None:
            manifest["managed_packages"] = managed_metadata
        if qualification is not None:
            manifest["qualification"] = qualification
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
        _rename_noreplace(store_fd, stage_name, identifier, "snapshot_target_exists")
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
    base_keys = {"schema", "id", "created_at", "trees"}
    optional_keys = {"active_packages", "qualification", "managed_packages", "technical_config"}
    tree_names = set(manifest["trees"]) if type(manifest) is dict and type(manifest.get("trees")) is dict else set()
    expected_names = {"manifest.json", "core", "plugins"} | (
        {"technical"} if "technical" in tree_names else set())
    if (type(manifest) is not dict
            or not base_keys <= set(manifest) or not set(manifest) <= base_keys | optional_keys
            or (("qualification" in manifest or "managed_packages" in manifest)
                and "active_packages" not in manifest)
            or type(manifest["schema"]) is not int or manifest["schema"] != SCHEMA
            or manifest["id"] != snapshot.name
            or len(snapshot.name) != 32
            or any(c not in "0123456789abcdef" for c in snapshot.name)
            or type(manifest["created_at"]) not in (int, float)
            or not math.isfinite(manifest["created_at"]) or manifest["created_at"] < 0
            or type(manifest["trees"]) is not dict
            or tree_names not in ({"core", "plugins"}, {"core", "plugins", "technical"})
            or names != expected_names):
        raise ValueError("snapshot_manifest_invalid")
    if "technical_config" in manifest:
        state = manifest["technical_config"]
        if (type(state) is not dict or set(state) != {"exists"}
                or type(state["exists"]) is not bool
                or state["exists"] != ("technical" in tree_names)):
            raise ValueError("snapshot_manifest_invalid")
    budget = _Budget()
    for name in ("core", "plugins", "technical"):
        if name not in manifest["trees"]:
            continue
        if _inventory(snapshot / name, core=name == "core",
                      python=python if name != "technical" else None,
                      budget=budget) != manifest["trees"][name]:
            raise ValueError("snapshot_integrity_failed")
    if "technical" in manifest["trees"]:
        if set(manifest["trees"]["technical"]) != {"plugins-state.json"}:
            raise ValueError("snapshot_manifest_invalid")
        if _technical_config_row(snapshot / "technical/plugins-state.json") != \
                manifest["trees"]["technical"]["plugins-state.json"]:
            raise ValueError("snapshot_technical_config_invalid")
    if "active_packages" in manifest:
        _validate_active_packages(manifest["active_packages"], manifest["trees"]["plugins"],
                                  manifest.get("managed_packages"))
    if "managed_packages" in manifest:
        _validate_managed_packages(manifest["managed_packages"], manifest["active_packages"],
                                   manifest["trees"]["plugins"])
    if "qualification" in manifest:
        evidence = manifest["qualification"]
        if not isinstance(evidence, dict) or type(evidence.get("enabled")) is not list:
            raise ValueError("snapshot_qualification_mismatch")
        from .updater_snapshot_qualification import qualify_active_installation
        fresh = qualify_active_installation(
            snapshot / "core", snapshot / "plugins", enabled=evidence["enabled"])
        if fresh != evidence:
            raise ValueError("snapshot_qualification_mismatch")
    return manifest


def materialize_snapshot(snapshot: Path, destination: Path, *, python: Path | None = None,
                         _before_publish: Callable[[Path, dict], None] | None = None,
                         _stage_name: str | None = None,
                         _after_create: Callable[[Path, os.stat_result], None] | None = None) -> None:
    """Extract to a new staging directory; never replace a live installation."""
    snapshot, destination = _absolute(snapshot), _absolute(destination)
    manifest = validate_snapshot(snapshot, python=python)
    stage_name = ".restore-" + uuid4().hex if _stage_name is None else _stage_name
    if type(stage_name) is not str or re.fullmatch(r"\.restore-[0-9a-f]{32}", stage_name) is None:
        raise ValueError("snapshot_stage_invalid")
    parent = _open_directory(destination.parent)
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
        if _after_create is not None:
            info = os.stat(stage_name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("snapshot_stage_invalid")
            _after_create(stage, info)
        names = [name for name in ("core", "plugins", "technical")
                 if name in manifest["trees"]]
        for name in names:
            _copy_tree(snapshot / name, stage / name, manifest["trees"][name],
                       core=name == "core", python=python if name != "technical" else None,
                       changed_error="snapshot_integrity_failed")
        budget = _Budget()
        for name in names:
            if _inventory(stage / name, core=name == "core",
                          python=python if name != "technical" else None,
                          budget=budget) != manifest["trees"][name]:
                raise ValueError("snapshot_integrity_failed")
        if validate_snapshot(snapshot, python=python) != manifest:
            raise ValueError("snapshot_integrity_failed")
        stage_fd = _open_directory(stage)
        try:
            os.fsync(stage_fd)
        finally:
            os.close(stage_fd)
        if _before_publish is not None:
            _before_publish(stage, manifest)
        try:
            os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("snapshot_destination_exists")
        _rename_noreplace(parent, stage_name, destination.name, "snapshot_destination_exists")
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
