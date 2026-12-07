"""Secure bounded reads of explicitly admitted installed source files.

No package discovery, source selection, traversal policy or publication.
Callers retain their own allowlist, provenance and coverage.
"""
import os
import stat
from pathlib import Path


def open_source_directory(root):
    """Return a caller-owned descriptor; refuse symlinks in every component."""
    root = Path(os.path.abspath(root))
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in root.parts[1:]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_source_file(directory, name, entry, max_bytes):
    """Read an unchanged regular, single-link file from a trusted directory."""
    if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
            or not 0 <= entry.st_size <= max_bytes):
        raise ValueError("invalid_source")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or (before.st_dev, before.st_ino) != (entry.st_dev, entry.st_ino)
                or not 0 <= before.st_size <= max_bytes):
            raise ValueError("invalid_source")
        data = stream.read(max_bytes + 1)
        after = os.fstat(stream.fileno())
        if (len(data) != before.st_size or b"\x00" in data
                or (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_nlink)
                != (before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_nlink)):
            raise ValueError("invalid_source")
    return data
