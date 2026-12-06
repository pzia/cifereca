"""Read-only inventory of a Linux USB/local reader (managed sync or advisory).

No transfer, deletion, placement updates, rights or mount operations.
Only observe_linux_usb_mount may attest the current block device. Failure to
enumerate or hash *any* managed entry returns None, never a partial scan
marked complete. An executor must repeat mount/source/target checks under lock.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
import os
from pathlib import Path
import stat
import time
from typing import Protocol, Mapping, Sequence

from . import device_usb_mount as linux_mount
from .device_usb_mount import observe_linux_usb_mount
from .device_usb_preview import UsbDeviceScan, UsbObservedFile, _relative


_CHUNK = 1024 * 1024
_MAX_DEPTH = 12
_MAX_FILES = 100000
_MAX_DIRS = 10000
_MAX_FILE_SIZE = 4 * 1024**3
_MAX_TOTAL_BYTES = 16 * 1024**3


# Suffixes are discovery hints only, never a format/DRM classification.
_BOOK_SUFFIXES = (".epub", ".kepub", ".pdf", ".acsm")


@dataclass(frozen=True, slots=True, repr=False)
class UsbInventoryEntry:
    relative_path: str
    sha256: str
    size: int
    format_hint: str
    in_managed_directory: bool
    file_stamp: tuple[int, int, int, int, int]


@dataclass(frozen=True, slots=True, repr=False)
class UsbReaderInventory:
    """Consultative only; deliberately not a UsbDeviceScan or receipt."""

    identity_id: str
    device_id: str
    fingerprint: str
    observed_at: int
    entries: tuple[UsbInventoryEntry, ...]
    mount_key: tuple[object, ...]


def _book_hint(name: str) -> str | None:
    folded = name.casefold()
    if folded.endswith((".kepub.epub", ".kepub")):
        return "kepub"
    return next((suffix[1:] for suffix in _BOOK_SUFFIXES
                 if folded.endswith(suffix)), None)


def _managed_target_map(
    *, identity_id: str, device_id: str, managed: str,
    placements: Sequence[Mapping[str, object]],
) -> dict[str, str] | None:
    if type(placements) not in (list, tuple) or len(placements) > _MAX_FILES:
        return None
    result: dict[str, str] = {}
    used_ids: set[str] = set()
    for row in placements:
        if (not isinstance(row, Mapping)
                or row.get("device_id") != device_id
                or type(row.get("artifact_id")) is not str
                or not row["artifact_id"]
                or row["artifact_id"] in used_ids
                or type(row.get("metadata")) is not dict
                or row["metadata"].get("intent_identity_id") != identity_id):
            # Do not reveal another profile's historic placement via USB.
            return None
        artifact = row["artifact_id"]
        used_ids.add(artifact)
        target = row.get("target_relative_path")
        if target is None:
            continue
        if (not _relative(target)
                or not target.startswith(managed + "/")):
            return None
        key = target.casefold()
        if key in result:
            return None
        result[key] = artifact
    return result


def _file_stamp(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class _ChunkCapture(Protocol):
    def append(self, data: bytes, /) -> None: ...


def _regular_hash(
    directory_fd: int, name: str, original: os.stat_result,
    *, budget: int, mount_id: int, single_link: bool = False, capture: _ChunkCapture | None = None,
) -> tuple[str, int] | None:
    if (not stat.S_ISREG(original.st_mode)
            or (single_link and original.st_nlink != 1)
            or original.st_size < 0
            or original.st_size > _MAX_FILE_SIZE
            or original.st_size > budget):
        return None
    if not hasattr(os, "O_NOFOLLOW"):
        return None
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            | getattr(os, "O_CLOEXEC", 0),
            dir_fd=directory_fd,
        )
    except OSError:
        return None
    try:
        current = os.fstat(fd)
        if (not stat.S_ISREG(current.st_mode)
                or (single_link and (current.st_nlink != 1
                                     or _file_stamp(current) != _file_stamp(original)))
                or linux_mount._fd_mount_id(fd) != mount_id
                or (current.st_dev, current.st_ino, current.st_size)
                != (original.st_dev, original.st_ino, original.st_size)):
            return None
        digest = sha256()
        consumed = 0
        while consumed < original.st_size:
            data = os.read(fd, min(_CHUNK, original.st_size - consumed))
            if not data:
                return None
            consumed += len(data)
            digest.update(data)
            if capture is not None:
                capture.append(data)
        # Do not trust a file that grew while being read.
        if os.read(fd, 1):
            return None
        after = os.fstat(fd)
        if (consumed != original.st_size
                or (single_link and after.st_nlink != 1)
                or (current.st_dev, current.st_ino, current.st_size,
                    current.st_mtime_ns, current.st_ctime_ns)
                != (after.st_dev, after.st_ino, after.st_size,
                    after.st_mtime_ns, after.st_ctime_ns)):
            return None
        return digest.hexdigest(), consumed
    except OSError:
        return None
    finally:
        os.close(fd)


def scan_managed_usb(
    *, identity_id: str, binding: Mapping[str, object],
    mountpoint: Path, placements: Sequence[Mapping[str, object]],
) -> UsbDeviceScan | None:
    """Read and hash the *whole managed subtree* of an attested USB mount.

    Every physically observed file appears either under the unique managed
    artifact ID from an exact stored path, or under an opaque `untracked:`
    key. Thus a file at a planned target cannot be hidden as 'missing'.
    The result is a preview snapshot, not a capability for transfer/remove.

    The mounted volume must be re-attested before and after the walk.
    Missing managed directory, unusual inode, collision, symlink, mount
    replacement, read failure and bounds exhaustion all fail closed.
    """
    result = _scan_usb(identity_id=identity_id, binding=binding,
                       mountpoint=mountpoint, placements=placements,
                       whole_reader=False)
    return result if type(result) is UsbDeviceScan else None


def scan_reader_inventory(
    *, identity_id: str, binding: Mapping[str, object], mountpoint: Path,
) -> UsbReaderInventory | None:
    """Explicit, bounded read-only scan of book candidates on the reader root.

    No placement lookup, write receipt, entitlement or permission to import.
    The caller must pass the live Core binding for the selected profile.
    Filename hints are not content validation. Never use as a sync scan.
    """
    result = _scan_usb(identity_id=identity_id, binding=binding,
                       mountpoint=mountpoint, placements=(), whole_reader=True)
    return result if type(result) is UsbReaderInventory else None


def _scan_usb(
    *, identity_id: str, binding: Mapping[str, object], mountpoint: Path,
    placements: Sequence[Mapping[str, object]], whole_reader: bool,
) -> UsbDeviceScan | UsbReaderInventory | None:
    if (type(identity_id) is not str or not identity_id
            or not isinstance(binding, Mapping)
            or type(binding.get("device_id")) is not str
            or binding.get("identity_id") != identity_id
            or binding.get("enabled") is not True
            or not isinstance(mountpoint, Path)):
        return None
    managed = binding.get("target_directory")
    if type(managed) is not str or not _relative(managed):
        return None
    target_map = {} if whole_reader else _managed_target_map(
        identity_id=identity_id, device_id=binding["device_id"],
        managed=managed, placements=placements,
    )
    scan_prefix = "" if whole_reader else managed
    if target_map is None or not hasattr(os, "O_NOFOLLOW"):
        return None
    before = observe_linux_usb_mount(
        identity_id=identity_id, binding=dict(binding),
        mountpoint=mountpoint,
    )
    if before is None or before.mountpoint != mountpoint:
        return None
    expected_dev = os.makedev(before.major, before.minor)
    directory_flag = (
        os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
    )
    descriptors: list[int] = []
    try:
        root_fd = os.open(mountpoint, directory_flag)
        descriptors.append(root_fd)
        root_stat = os.fstat(root_fd)
        if (not stat.S_ISDIR(root_stat.st_mode)
                or root_stat.st_dev != expected_dev
                or linux_mount._fd_mount_id(root_fd) != before.mount_id):
            return None
        current_fd = root_fd
        for component in scan_prefix.split("/") if scan_prefix else ():
            next_fd = os.open(component, directory_flag, dir_fd=current_fd)
            descriptors.append(next_fd)
            opened = os.fstat(next_fd)
            if (not stat.S_ISDIR(opened.st_mode) or opened.st_dev != expected_dev
                    or linux_mount._fd_mount_id(next_fd) != before.mount_id):
                return None
            current_fd = next_fd
        found: dict[str, UsbObservedFile] = {}
        inventory: list[UsbInventoryEntry] = []
        unique_paths: set[str] = set()
        counters = {"files": 0, "dirs": 0, "bytes": 0}

        def walk(fd: int, prefix: str, depth: int) -> bool:
            if depth > _MAX_DEPTH or counters["dirs"] >= _MAX_DIRS:
                return False
            counters["dirs"] += 1
            start = os.fstat(fd)
            if not stat.S_ISDIR(start.st_mode) or start.st_dev != expected_dev:
                return False
            # A single adversarial/full USB directory may have millions of
            # entries. Never materialize its entire iterator before enforcing
            # a bound. Even directories and filenames without valid book
            # extensions count towards the cap.
            limit = _MAX_FILES + _MAX_DIRS
            with os.scandir(fd) as listing:
                entries = list(islice(listing, limit + 1))
            if len(entries) > limit:
                return False
            for entry in entries:
                name = entry.name
                if (not _relative(name) or "/" in name
                        or not isinstance(name, str)):
                    return False
                rel = prefix + "/" + name if prefix else name
                if not _relative(rel):
                    return False
                path_key = rel.casefold()
                if path_key in unique_paths:
                    return False
                unique_paths.add(path_key)
                original = entry.stat(follow_symlinks=False)
                if original.st_dev != expected_dev:
                    return False
                if stat.S_ISDIR(original.st_mode):
                    childfd = os.open(name, directory_flag, dir_fd=fd)
                    try:
                        current = os.fstat(childfd)
                        if ((current.st_dev, current.st_ino)
                                != (original.st_dev, original.st_ino)
                                or linux_mount._fd_mount_id(childfd) != before.mount_id
                                or not walk(childfd, rel, depth + 1)):
                            return False
                    finally:
                        os.close(childfd)
                elif stat.S_ISREG(original.st_mode):
                    if counters["files"] >= _MAX_FILES:
                        return False
                    counters["files"] += 1
                    hint = _book_hint(name) if whole_reader else None
                    if whole_reader and hint is None:
                        # System files still count towards the traversal bound;
                        # do not read their contents or vendor databases.
                        continue
                    actual = _regular_hash(
                        fd, name, original,
                        budget=_MAX_TOTAL_BYTES - counters["bytes"],
                        mount_id=before.mount_id,
                        **({"single_link": True} if whole_reader else {}),
                    )
                    if actual is None:
                        return False
                    digest, size = actual
                    counters["bytes"] += size
                    if whole_reader:
                        inventory.append(UsbInventoryEntry(
                            relative_path=rel, sha256=digest, size=size,
                            format_hint=hint,
                            in_managed_directory=path_key.startswith(managed.casefold() + "/"),
                            file_stamp=_file_stamp(original),
                        ))
                        continue
                    artifact = target_map.get(path_key)
                    key = artifact or "untracked:" + sha256(rel.encode("utf-8")).hexdigest()
                    if key in found:
                        return False
                    found[key] = UsbObservedFile(
                        relative_path=rel, sha256=digest, regular_file=True,
                    )
                else:
                    # Never follow symlinks or treat special files as books.
                    return False
            end = os.fstat(fd)
            return (
                start.st_dev == end.st_dev
                and start.st_ino == end.st_ino
                and start.st_mtime_ns == end.st_mtime_ns
                and start.st_ctime_ns == end.st_ctime_ns
            )

        if not walk(current_fd, scan_prefix, 0):
            return None
        after = observe_linux_usb_mount(
            identity_id=identity_id, binding=dict(binding),
            mountpoint=mountpoint,
        )
        if (after is None or after.scope_key() != before.scope_key()
                or not linux_mount._directory_chain_current(
                    mountpoint, None if whole_reader else managed, descriptors, before.mount_id,
                )):
            return None
        if whole_reader:
            return UsbReaderInventory(
                identity_id=identity_id, device_id=binding["device_id"],
                fingerprint=before.usb_fingerprint, observed_at=int(time.time()),
                entries=tuple(sorted(inventory, key=lambda row: row.relative_path)),
                mount_key=before.scope_key(),
            )
        return UsbDeviceScan(
            identity_id=identity_id, device_id=binding["device_id"],
            fingerprint=before.usb_fingerprint, observed_at=int(time.time()),
            complete=True, files=found,
        )
    except (OSError, ValueError, UnicodeError, OverflowError):
        return None
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


MAX_SELECTED_BYTES = 16 * 1024 * 1024


def snapshot_reader_entry(
    *, identity_id: str, binding: Mapping[str, object], mountpoint: Path,
    inventory: UsbReaderInventory, entry: UsbInventoryEntry,
    max_bytes: int = MAX_SELECTED_BYTES,
) -> bytes | None:
    """Reopen one selected entry with mount, path, inode and SHA revalidation.

    This is only a bounded byte snapshot for review, not consent, import,
    a staging receipt or a claim that the source remains current afterward.
    Core must supply the live binding and independently guard the profile epoch.
    """
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_SELECTED_BYTES:
        return None
    chunks: list[bytes] = []
    if not _capture_reader_entry(
        identity_id=identity_id, binding=binding, mountpoint=mountpoint,
        inventory=inventory, entry=entry, max_bytes=max_bytes, capture=chunks,
    ):
        return None
    return b"".join(chunks)


def _capture_reader_entry(
    *, identity_id: str, binding: Mapping[str, object], mountpoint: Path,
    inventory: UsbReaderInventory, entry: UsbInventoryEntry,
    max_bytes: int, capture: _ChunkCapture,
) -> bool:
    if (type(inventory) is not UsbReaderInventory
            or type(entry) is not UsbInventoryEntry
            or type(identity_id) is not str or not identity_id
            or not isinstance(binding, Mapping)
            or inventory.identity_id != identity_id
            or inventory.device_id != binding.get("device_id")
            or not isinstance(mountpoint, Path)
            or not _relative(entry.relative_path)
            or type(entry.size) is not int or not 0 < entry.size <= max_bytes
            or type(inventory.entries) is not tuple or len(inventory.entries) > _MAX_FILES
            or not any(row is entry for row in inventory.entries)
            or _book_hint(entry.relative_path) != entry.format_hint):
        return False
    components = entry.relative_path.split("/")
    if len(components) > _MAX_DEPTH + 1:
        return False
    before = observe_linux_usb_mount(identity_id=identity_id, binding=dict(binding),
                                     mountpoint=mountpoint)
    if (before is None or before.scope_key() != inventory.mount_key
            or before.usb_fingerprint != inventory.fingerprint):
        return False
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptors: list[int] = []
    try:
        for name in (mountpoint, *components[:-1]):
            fd = os.open(name, flags, dir_fd=descriptors[-1] if descriptors else None)
            descriptors.append(fd)
            if (linux_mount._fd_mount_id(fd) != before.mount_id
                    or os.fstat(fd).st_dev != os.makedev(before.major, before.minor)):
                return False
        parent = descriptors[-1]
        name = components[-1]
        original = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (_file_stamp(original) != entry.file_stamp or original.st_size != entry.size
                or original.st_dev != os.makedev(before.major, before.minor)):
            return False
        result = _regular_hash(parent, name, original, budget=max_bytes,
                               mount_id=before.mount_id, single_link=True, capture=capture)
        if result != (entry.sha256, entry.size):
            return False
        after = observe_linux_usb_mount(identity_id=identity_id, binding=dict(binding),
                                        mountpoint=mountpoint)
        if (after is None or after.scope_key() != before.scope_key()
                or not linux_mount._directory_chain_current(
                    mountpoint, "/".join(components[:-1]) or None, descriptors, before.mount_id)):
            return False
        final = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (not stat.S_ISREG(final.st_mode) or final.st_nlink != 1
                or _file_stamp(final) != entry.file_stamp):
            return False
        return True
    except (OSError, ValueError, UnicodeError, OverflowError):
        return False
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


__all__ = ["scan_managed_usb", "scan_reader_inventory", "UsbReaderInventory",
           "UsbInventoryEntry", "snapshot_reader_entry"]
