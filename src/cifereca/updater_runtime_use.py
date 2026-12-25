"""Managed runtime lifetime lease; fail closed before deleting code in use.

Official app/CLI/python launchers take a shared lease before exec. The
collector takes an exclusive lease and also checks Linux process metadata for
older, pre-lease managed launches. This is not a claim about arbitrary
external programs which import source without using managed entry points.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import sys

LOCK_NAME = ".cifereca-runtime-readers.lock"
# Capture before an updater changes current; never re-resolve through the
# switched current symlink to infer which tree this interpreter is using.
_SELF_PREFIX = Path(sys.prefix).resolve()
_SELF_MODULE = Path(__file__).resolve()


def _open_lock(root: Path) -> int:
    root = Path(root)
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("runtime_reader_lock_unsafe")
    root.mkdir(parents=True, exist_ok=True)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        fd = os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT |
                     getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("runtime_reader_lock_unsafe")
            return fd
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(directory)


def ensure_reader_lock(root: Path) -> None:
    fd = _open_lock(root)
    os.close(fd)


def _legacy_reader_present(root: Path, packages: Path, *, proc: Path = Path("/proc")) -> bool:
    # Pre-lease launchers carry the managed interpreter/entrypoint path in
    # argv. Inspect command line and cwd, never environment or user content.
    # A managed legacy launch has its absolute runtime path in argv.
    # Unreadable argv is ambiguous; cwd is additional positive evidence,
    # not a required observation for an unrelated readable command line.
    if not proc.is_dir() or not sys.platform.startswith("linux"):
        raise ValueError("runtime_reader_observation_unavailable")
    prefixes = tuple(os.fsencode(str(p.absolute()).rstrip("/") + "/")
                     for p in (root, packages))
    unqualified = False
    for process in proc.iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            with (process / "cmdline").open("rb") as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                unqualified = True
                continue
            if not raw:  # no userspace argv (e.g. exited/zombie)
                continue
            if any(prefix in arg for arg in raw.split(b"\0") for prefix in prefixes):
                return True
            try:
                cwd = os.fsencode(os.readlink(process / "cwd")).rstrip(b"/") + b"/"
            except PermissionError:
                # No managed path in the readable argv. Arbitrary external
                # programs using relative imports are outside this contract.
                continue
            if any(cwd.startswith(prefix) for prefix in prefixes):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            # Keep looking for positive evidence of a managed reader. An
            # incomplete observation can never establish their absence.
            unqualified = True
    if unqualified:
        raise ValueError("runtime_reader_observation_unqualified")
    return False


@contextmanager
def collection_lease(root: Path, packages: Path):
    """Hold the exclusive reader lease across one physical collection."""
    import fcntl
    root, packages = Path(root), Path(packages)
    fd = _open_lock(root)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("runtime_reader_busy") from None
        releases = root / "releases"
        current = (root / "current").resolve()
        for path in (_SELF_PREFIX, _SELF_MODULE):
            if path.is_relative_to(releases) and not path.is_relative_to(current):
                raise ValueError("runtime_reader_old_updater")
        if _legacy_reader_present(root, packages):
            raise ValueError("runtime_reader_busy")
        yield
    finally:
        os.close(fd)


@contextmanager
def managed_application_lease():
    """Cover the first launch after upgrading from pre-lease wrappers."""
    import fcntl
    from . import updater
    root = updater.install_root()
    if not _SELF_PREFIX.is_relative_to(root / "releases"):
        yield
        return
    fd = _open_lock(root)
    try:
        inherited = False
        try:
            actual, expected = os.fstat(9), os.fstat(fd)
            inherited = (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino)
        except OSError:
            pass
        if not inherited and len(sys.argv) == 1:
            updater._startup_retention()
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)
