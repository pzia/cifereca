"""Private, lease-bound transport for one large EPUB/KEPUB reader snapshot."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
import os
import re
import stat

from ..locking import InterProcessLock
from ..paths import acquisition_lock_file, data_dir, state_dir
from .device_usb_import_paths import reader_import_operation_for_path, reserved_reader_import_path
from .device_usb_managed_scan import MAX_SELECTED_BYTES, _capture_reader_entry, _file_stamp
from .device_usb_mount import _fd_mount_id, _sysfs_is_usb

_MIB = 1024 * 1024
_MAX_STREAM = 64 * _MIB
_SPACE_MARGIN = 32 * _MIB
_RESIDUE_BYTES = 512 * _MIB
_RESIDUE_ENTRIES = 1024
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _reader_stream_size(size, hint):
    return type(size) is int and MAX_SELECTED_BYTES < size <= _MAX_STREAM and hint in ("epub", "kepub")


def _hash_exact(stream, expected_size):
    if type(expected_size) is not int or not 0 < expected_size <= _MAX_STREAM:
        raise ValueError("reader_stream_size_unavailable")
    digest = sha256()
    remaining = expected_size
    while remaining:
        chunk = stream.read(min(_MIB, remaining))
        if not chunk:
            raise ValueError("reader_stream_short")
        digest.update(chunk)
        remaining -= len(chunk)
    if stream.read(1):
        raise ValueError("reader_stream_grew")
    return digest.hexdigest()


def _direct_disk(fd):
    """Return positively identified, direct SATA or NVMe block lineage."""
    mount_id = _fd_mount_id(fd)
    device = os.fstat(fd).st_dev
    coordinate = f"{os.major(device)}:{os.minor(device)}"
    with open("/proc/self/mountinfo", encoding="utf-8") as mountinfo:
        text = mountinfo.read(1024 * 1024 + 1)
    if len(text) > 1024 * 1024 or mount_id is None:
        raise ValueError("reader_stream_mount_unverified")
    records = []
    for line in text.splitlines():
        left, separator, right = line.partition(" - ")
        fields = left.split()
        if len(fields) >= 3 and fields[2] == coordinate:
            records.append((fields, separator, right.split()))
    if len(records) != 1:
        raise ValueError("reader_stream_mount_unverified")
    fields, separator, filesystem = records[0]
    if (not separator or len(fields) < 6 or not filesystem
            or fields[0] != str(mount_id) or fields[3] != "/"
            or filesystem[0] not in ("ext4", "xfs", "f2fs")):
        raise ValueError("reader_stream_disk_unverified")
    sysfs = Path("/sys/dev/block") / coordinate
    if not sysfs.is_symlink():
        raise ValueError("reader_stream_disk_unverified")
    node = sysfs.resolve(strict=True)
    disk = node.parent if (node / "partition").is_file() else node
    buses = disk.parts
    if (not disk.is_relative_to("/sys/devices") or len(buses) < 4
            or not re.fullmatch(r"pci[0-9a-f]{4}:[0-9a-f]{2}", buses[3])
            or _sysfs_is_usb(str(node)) or "virtual" in buses
            or any(part.startswith("rport-") for part in buses)
            or not (disk / "slaves").is_dir() or any((disk / "slaves").iterdir())):
        raise ValueError("reader_stream_disk_unverified")
    controllers = [parent for parent in disk.parents if re.fullmatch(r"nvme[0-9]+", parent.name)]
    if controllers:
        if len(controllers) != 1 or (controllers[0] / "transport").read_text().strip() != "pcie":
            raise ValueError("reader_stream_disk_unverified")
    elif not any(re.fullmatch(r"ata[0-9]+", part) for part in buses):
        raise ValueError("reader_stream_disk_unverified")
    return device, mount_id, disk


def _count_residue(storage, stage_fd, app_mount, roots, size):
    from .device_usb_import_finalization import reader_import_visible
    from .device_usb_import_staging import _private_dir

    # f_bavail is only a check. Account for files left by interrupted work
    # separately, even when they occupy another qualified library volume.
    total = entries = visited = 0

    def scan(fd):
        nonlocal visited
        with os.scandir(fd) as directory:
            for item in directory:
                visited += 1
                if visited > 8192:
                    raise ValueError("reader_stream_residue_scan_unbounded")
                yield item

    def count(info):
        nonlocal total, entries
        entries += 1
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
        if total + 4 * size > _RESIDUE_BYTES or entries + 6 > _RESIDUE_ENTRIES:
            raise ValueError("reader_stream_residue_budget")

    if stage_fd is not None:
        for folder in scan(stage_fd):
            if not re.fullmatch(r"stage-[0-9a-f]{32}", folder.name):
                raise ValueError("reader_stream_residue_unknown")
            info = folder.stat(follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("reader_stream_residue_unknown")
            child = os.open(folder.name, _DIRECTORY, dir_fd=stage_fd)
            try:
                opened = os.fstat(child)
                if (_file_stamp(opened) != _file_stamp(info) or _fd_mount_id(child) != app_mount
                        or opened.st_uid != os.geteuid() or opened.st_mode & 0o077):
                    raise ValueError("reader_stream_residue_unknown")
                count(info)
                for item in scan(child):
                    info = item.stat(follow_symlinks=False)
                    if (item.name not in ("source.part", "source.epub", "source.kepub.epub", "source.pdf")
                            or not stat.S_ISREG(info.st_mode) or info.st_dev != opened.st_dev
                            or info.st_uid != os.geteuid() or info.st_mode & 0o077
                            or info.st_nlink not in (1, 2)):
                        raise ValueError("reader_stream_residue_unknown")
                    count(info)
            finally:
                os.close(child)
    for root in roots:
        try:
            fd = _private_dir(root / "manual", private=False)
        except FileNotFoundError:
            continue
        try:
            for item in scan(fd):
                path = root / "manual" / item.name
                if not reserved_reader_import_path(path):
                    if item.name.lstrip(".").startswith("reader-import-v1-"):
                        raise ValueError("reader_stream_residue_unknown")
                    continue
                info = item.stat(follow_symlinks=False)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink not in (1, 2)
                        or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                    raise ValueError("reader_stream_residue_unknown")
                operation = reader_import_operation_for_path(Path(root.name) / "manual" / item.name)
                if operation is None or not reader_import_visible(storage, path, operation):
                    count(info)
        finally:
            os.close(fd)


def _check_space(app_fd, profile_fd, size, app_copies, library_copies):
    counts = ((app_fd, app_copies), (profile_fd, library_copies))
    if os.fstat(app_fd).st_dev == os.fstat(profile_fd).st_dev:
        counts = ((app_fd, app_copies + library_copies),)
    for fd, copies in counts:
        space = os.fstatvfs(fd)
        unit = space.f_frsize
        if unit <= 0 or space.f_favail < 16:
            raise OSError("reader_stream_space_unavailable")
        payload_blocks = ((size + unit - 1) // unit) * copies
        margin_blocks = (_SPACE_MARGIN + unit - 1) // unit
        if space.f_bavail < payload_blocks + margin_blocks:
            raise OSError("reader_stream_space_unavailable")


class _ReaderStream:
    def __init__(self, stream, entry, operation_id, lease, app_fd, profile_fd, app_disk, library_disk, live):
        self.stream = stream
        self.entry = entry
        self.operation_id = operation_id
        self.lease = lease
        self.app_fd = app_fd
        self.profile_fd = profile_fd
        self.app_disk = app_disk
        self.library_disk = library_disk
        self.live = live
        self.pin = None

    def append(self, chunk):
        if not self.live() or self.stream.write(chunk) != len(chunk):
            raise OSError("reader_stream_capture_interrupted")

    def current(self):
        if self.stream.closed or not self.live() or self.pin is None:
            return False
        info = os.fstat(self.stream.fileno())
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and info.st_mode & 0o077 == 0 and info.st_nlink == 0
                and _file_stamp(info) == self.pin)

    def verify(self):
        self.stream.seek(0)
        if (not self.current() or _hash_exact(self.stream, self.entry.size) != self.entry.sha256
                or not self.current()):
            raise ValueError("reader_stream_bytes_unverified")
        self.stream.seek(0)

    def check_space(self, app_copies, library_copies):
        if _direct_disk(self.app_fd) != self.app_disk or _direct_disk(self.profile_fd) != self.library_disk:
            raise OSError("reader_stream_disk_changed")
        _check_space(self.app_fd, self.profile_fd, self.entry.size, app_copies, library_copies)

    def check_destination(self, fd, *, library):
        expected = self.profile_fd if library else self.app_fd
        if not self.current() or (os.fstat(fd).st_dev, _fd_mount_id(fd)) != (
            os.fstat(expected).st_dev, _fd_mount_id(expected)
        ):
            raise ValueError("reader_stream_destination_changed")

    def copy(self, destination, current):
        self.verify()
        remaining = self.entry.size
        while remaining:
            if not self.current() or not current():
                raise OSError("reader_stream_copy_interrupted")
            block = self.stream.read(min(_MIB, remaining))
            if not block or destination.write(block) != len(block):
                raise OSError("reader_stream_copy_incomplete")
            remaining -= len(block)
        if self.stream.read(1) or not self.current():
            raise OSError("reader_stream_copy_changed")


@contextmanager
def _open_reader_stream(broker, scope, mountpoint, inventory, entry, *, lease=None, current=None):
    """Qualify before creating an anonymous spool; the borrowed lease is worker-only."""
    from .device_usb_import_staging import _overlaps, _private_dir, _stable
    from .library_audit_roots import configured_identity_roots

    if not _reader_stream_size(entry.size, entry.format_hint):
        raise ValueError("reader_stream_size_unavailable")
    service = broker.service
    storage, config = service.storage, service.config
    data = config.data
    root = scope.identity_root
    app, state = data_dir(create=False), state_dir(create=False)
    roots = tuple(dict.fromkeys(
        path for owner in config.identities()
        for path in configured_identity_roots(config, owner["id"])[owner["id"]]
    ))
    if root not in roots or any(path.resolve() != path for path in (*roots, app, state)):
        raise ValueError("reader_stream_roots_unverified")
    bindings = storage.device_bindings()
    if len(bindings) > 4096:
        raise ValueError("reader_stream_bindings_unbounded")
    readers = {mountpoint} | {
        Path(row["metadata"]["local_root"]) for row in bindings
        if row["metadata"].get("reader_transport") == "local"
    }
    if (any(not path.is_absolute() or path.resolve() != path for path in readers)
            or any(_overlaps(place, reader) for place in (app, state, root) for reader in readers)
            or any(_overlaps(place, library) for place in (app, state) for library in roots)):
        raise ValueError("reader_stream_roots_overlap")
    with ExitStack() as stack:
        def open_dir(path, private=False):
            fd = _private_dir(path, private=private)
            stack.callback(os.close, fd)
            return fd
        app_fd = open_dir(app)
        profile_fd = open_dir(root)
        state_fd = open_dir(state)
        app_disk, library_disk = _direct_disk(app_fd), _direct_disk(profile_fd)
        pins = [(path, os.fstat(fd), _fd_mount_id(fd))
                for path, fd in ((app, app_fd), (root, profile_fd), (state, state_fd))]
        stage_fd = None
        for path, disk, private in (
            (app / "acquisition-work", app_disk, False),
            (app / "acquisition-work" / "reader-import", app_disk, True),
            (root / "manual", library_disk, False),
        ):
            try:
                fd = open_dir(path, private=private)
            except FileNotFoundError:
                continue
            if _direct_disk(fd) != disk:
                raise ValueError("reader_stream_nested_mount")
            pins.append((path, os.fstat(fd), _fd_mount_id(fd)))
            if path.name == "reader-import":
                stage_fd = fd

        lock_path = acquisition_lock_file(create=False)
        if lock_path.parent != state or _direct_disk(state_fd)[1] != pins[2][2]:
            raise ValueError("reader_stream_lease_unverified")
        if lease is None:
            owner = stack.enter_context(InterProcessLock(lock_path, existing_nofollow=True))
            lease_live = owner.strict_current
        else:
            if type(lease) is not InterProcessLock or lease.path != lock_path:
                raise ValueError("reader_stream_lease_unverified")
            owner, lease_live = lease, lease.consumer_current

        def live():
            try:
                if (not lease_live() or broker.service is not service
                        or service.storage is not storage or service.config is not config
                        or config.data is not data or service.current_identity is not scope.identity
                        or service._account_context_epoch != scope.epoch):
                    return False
                for path, original, mount in pins:
                    fd = _private_dir(path, private=False)
                    try:
                        actual = os.fstat(fd)
                        if (actual.st_dev, actual.st_ino, _fd_mount_id(fd)) != (
                            original.st_dev, original.st_ino, mount
                        ):
                            return False
                    finally:
                        os.close(fd)
                return True
            except (OSError, ValueError):
                return False

        if (not live() or not broker._mount_attested(scope, mountpoint, mount_key=inventory.mount_key[2:])
                or storage.device_bindings() != bindings):
            raise ValueError("reader_stream_scope_changed")
        _count_residue(storage, stage_fd, app_disk[1], roots, entry.size)
        if not live() or storage.device_bindings() != bindings:
            raise ValueError("reader_stream_scope_changed")
        _check_space(app_fd, profile_fd, entry.size, 2, 1)
        fd = os.open(".", os.O_RDWR | os.O_TMPFILE | os.O_CLOEXEC, 0o600, dir_fd=app_fd)
        try:
            stream = os.fdopen(fd, "w+b", buffering=0)
        except BaseException:
            os.close(fd)
            raise
        stack.enter_context(stream)
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink or info.st_size
                or (info.st_dev, _fd_mount_id(stream.fileno())) != app_disk[:2]):
            raise ValueError("reader_stream_spool_unverified")
        class Capture:
            def append(self, chunk):
                if current is not None and not current():
                    raise OSError("reader_stream_capture_interrupted")
                content.append(chunk)

        content = _ReaderStream(stream, entry, _stable(inventory, entry), owner,
                                app_fd, profile_fd, app_disk, library_disk, live)
        if (not _capture_reader_entry(identity_id=scope.identity_id, binding=scope.binding,
                                     mountpoint=mountpoint, inventory=inventory, entry=entry,
                                     max_bytes=_MAX_STREAM, capture=Capture())
                or storage.device_bindings() != bindings):
            raise ValueError("reader_stream_source_changed")
        content.pin = _file_stamp(os.fstat(stream.fileno()))
        content.verify()
        yield content
