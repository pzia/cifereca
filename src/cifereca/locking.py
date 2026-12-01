from __future__ import annotations

from contextlib import contextmanager
import os
import stat
import sys
from pathlib import Path
from threading import get_ident, local
from typing import IO


class LockBusyError(RuntimeError):
    pass


class _HeldLock:
    """One real OS lock, reference-counted within its acquiring thread."""

    def __init__(self, handle: IO[str], *, path: str, strict: bool) -> None:
        self.handle = handle
        self.path = path
        self.pid = os.getpid()
        self.thread_id = get_ident()
        current = os.fstat(handle.fileno())
        self.device = current.st_dev
        self.inode = current.st_ino
        self.references = 1
        self.strict = strict


def _open_existing_regular_lock(path: Path):
    """POSIX no-follow read-only open, all ancestors, no mkdir or truncate."""
    if os.name != "posix" or path.anchor != "/" or not path.name or ".." in path.parts:
        raise LockBusyError("strict_lock_path_unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    directory = os.open("/", flags)
    fd = None
    try:
        for name in path.parent.parts[1:]:
            child = os.open(name, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW |
                     os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise LockBusyError("strict_lock_file_unavailable")
        handle = os.fdopen(fd, "r", encoding="utf-8")
        fd = None
        return handle
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


class InterProcessLock:
    """Small non-blocking process lock backed by an application state file.

    The file itself is intentionally persistent; the operating-system lock is
    what owns exclusivity, so a crash cannot leave a stale logical lock behind.
    Linux/macOS use ``flock``. Windows uses ``msvcrt.locking`` on one byte.
    """

    # Process-local tracking is scoped to the actually acquiring thread.
    # A default nested acquire remains busy, exactly as before.
    _thread = local()

    def __init__(self, path: Path, *, reentrant: bool = False,
                 existing_nofollow: bool = False, consumer: bool = False):
        self.path = Path(path)
        self._handle: IO[str] | None = None
        self._lease: _HeldLock | None = None
        self._reentrant = reentrant
        self._existing_nofollow = existing_nofollow
        self._consumer = consumer
        if existing_nofollow and consumer:
            raise ValueError("strict_lock_not_consumer")
        if existing_nofollow and reentrant:
            raise ValueError("strict_lock_not_reentrant")

    @classmethod
    def _registry(cls) -> dict[str, _HeldLock]:
        value = getattr(cls._thread, "locks", None)
        if value is None:
            value = {}
            cls._thread.locks = value
        return value

    def acquire(self) -> None:
        if self._lease is not None:
            raise RuntimeError("InterProcessLock already acquired")
        # Keep the caller's absolute lexical pathname stable even if a
        # malicious writer replaces its target with a symlink mid-lock.
        # The inode check below must reject that replacement, not silently
        # treat the new target as an unrelated freely acquirable lock.
        key = os.path.normcase(
            os.path.abspath(os.path.expanduser(str(self.path)))
        )
        registry = self._registry()
        if self._reentrant and key in registry:
            held = registry[key]
            try:
                current = os.stat(self.path)
                valid = (
                    (not self._consumer or not held.strict)
                    and held.pid == os.getpid()
                    and held.thread_id == get_ident()
                    and not held.handle.closed
                    and current.st_dev == held.device
                    and current.st_ino == held.inode
                )
            except OSError:
                valid = False
            if not valid:
                raise LockBusyError(str(self.path))
            held.references += 1
            self._lease = held
            self._handle = held.handle
            return
        if self._existing_nofollow:
            handle = _open_existing_regular_lock(self.path)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.open("a+", encoding="utf-8")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise LockBusyError(str(self.path)) from exc
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise LockBusyError(str(self.path)) from exc
            if self._existing_nofollow:
                with _open_existing_regular_lock(self.path) as named:
                    before, current = os.fstat(handle.fileno()), os.fstat(named.fileno())
                    if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino):
                        raise LockBusyError("strict_lock_name_changed")
            else:
                handle.seek(0)
                handle.truncate(0)
                handle.write(f"pid={os.getpid()}\n")
                handle.flush()
                try:
                    os.fchmod(handle.fileno(), 0o600)
                except OSError:
                    pass
            self._lease = _HeldLock(handle, path=key, strict=self._existing_nofollow)
            registry[key] = self._lease
            self._handle = handle
        except Exception:
            handle.close()
            raise

    def consumer_current(self) -> bool:
        """Ordinary acquisition lineage, never a borrowed native strict lease.

        Validate the actual owner and named inode rather than treating a live
        Python handle (including one passed across threads) as permission.
        """
        held = self._lease
        if (held is None or held.strict or held.handle.closed
                or held.pid != os.getpid() or held.thread_id != get_ident()
                or self._registry().get(held.path) is not held
                or self._handle is not held.handle):
            return False
        try:
            actual = os.fstat(held.handle.fileno())
            named = os.stat(self.path)
            return (stat.S_ISREG(actual.st_mode)
                    and (actual.st_dev, actual.st_ino) == (named.st_dev, named.st_ino)
                    == (held.device, held.inode))
        except (OSError, RuntimeError, ValueError):
            return False

    def strict_current(self) -> bool:
        """Recheck the current strict lease without touching lock-file bytes."""
        held = self._lease
        if (not self._existing_nofollow or held is None or held.handle.closed
                or held.pid != os.getpid() or held.thread_id != get_ident()):
            return False
        try:
            with _open_existing_regular_lock(self.path) as named:
                actual, observed = os.fstat(held.handle.fileno()), os.fstat(named.fileno())
                return ((actual.st_dev, actual.st_ino) == (observed.st_dev, observed.st_ino)
                        == (held.device, held.inode))
        except (OSError, RuntimeError, AttributeError, ValueError):
            return False

    def release(self) -> None:
        held = self._lease
        if held is None:
            return
        if held.pid != os.getpid() or held.thread_id != get_ident():
            # Forked or cross-thread Python state is NOT an OS lease grant.
            raise RuntimeError("InterProcessLock released outside owning thread")
        self._lease = None
        self._handle = None
        held.references -= 1
        if held.references:
            return
        registry = self._registry()
        if registry.get(held.path) is held:
            del registry[held.path]
        handle = held.handle
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            handle.close()

    def __enter__(self) -> "InterProcessLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def _bootstrap_reader_lock(path: Path):
    """Create an absent persistent lock without following or truncating names."""
    if path.anchor != "/" or not path.name or ".." in path.parts:
        raise LockBusyError("reader_lock_path_unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    directory = os.open("/", flags)
    try:
        for name in path.parent.parts[1:]:
            child = os.open(name, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        try:
            fd = os.open(path.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                         os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=directory)
        except FileExistsError:
            return
        try:
            os.fsync(fd)
            os.fsync(directory)
        finally:
            os.close(fd)
    finally:
        os.close(directory)


@contextmanager
def shared_physical_reader(path: Path):
    """Synchronous physical read lifetime, not a path-returning capability.

    POSIX shared locks allow independent readers to coexist and exclude all
    exclusive acquisition/writer locks. A same-thread ordinary writer may
    nest a read under its own lineage, but a strict native writer may not
    lend its authority. Windows retains the ordinary exclusive fallback.
    """
    path = Path(path)
    key = os.path.normcase(os.path.abspath(os.path.expanduser(str(path))))
    if os.name != "posix" or key in InterProcessLock._registry():
        with InterProcessLock(path, reentrant=True, consumer=True) as lease:
            if not lease.consumer_current():
                raise LockBusyError("reader_lock_revoked")
            yield lease.consumer_current
        return
    try:
        handle = _open_existing_regular_lock(path)
    except FileNotFoundError:
        _bootstrap_reader_lock(path)
        handle = _open_existing_regular_lock(path)
    with handle:
        import fcntl
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusyError("reader_lock_busy") from exc
        original = os.fstat(handle.fileno())
        pid, thread = os.getpid(), get_ident()

        def current():
            try:
                if handle.closed or (os.getpid(), get_ident()) != (pid, thread):
                    return False
                with _open_existing_regular_lock(path) as named:
                    live = os.fstat(named.fileno())
                    return (live.st_dev, live.st_ino) == (original.st_dev, original.st_ino)
            except (OSError, RuntimeError, ValueError):
                return False

        if not current():
            raise LockBusyError("reader_lock_revoked")
        # Closing the descriptor releases the kernel's shared lock. No lock
        # bytes are changed on the read path.
        yield current
