"""Native Organizer must not infer external-reader completion from Gio.

One conservative, state-directory-local marker is durable before dispatch.
It contains no path, title, profile or supplier evidence. No automatic
expiry or deletion exists: an external application can reopen a pathname
after the launcher returns or after Cifereca exits. This is a veto, not
an admission and not evidence that pre-existing external readers are absent.
"""
import os
import stat

from ..locking import InterProcessLock
from .. import paths
from .library_inventory import _open_root

_MARKER = "organizer-external-reader-held"
_BODY = b"external-reader-lifetime-unverified-v1\n"


def record_external_reader_handoff(lock):
    """Call under the ordinary consumer lease immediately before local launch."""
    if (type(lock) is not InterProcessLock
            or lock.path != paths.acquisition_lock_file(create=False)
            or not lock.consumer_current()):
        raise ValueError("external_reader_lease_unavailable")
    if os.name != "posix":
        # Strict native admission is POSIX-only; don't regress ordinary
        # reader launches on systems where the writer cannot be admitted.
        return
    directory = _open_root(lock.path.parent)
    try:
        try:
            fd = os.open(_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory)
        except FileExistsError:
            fd = os.open(_MARKER, os.O_RDONLY | os.O_NOFOLLOW |
                         os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.geteuid() or info.st_mode & 0o077
                        or stream.read(len(_BODY) + 1) != _BODY):
                    raise ValueError("external_reader_hold_invalid")
                os.fsync(stream.fileno())
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(_BODY)
                stream.flush()
                os.fsync(stream.fileno())
        os.fsync(directory)
        again = _open_root(lock.path.parent)
        try:
            first, second = os.fstat(directory), os.fstat(again)
            if ((first.st_dev, first.st_ino) != (second.st_dev, second.st_ino)
                    or not lock.consumer_current()):
                raise ValueError("external_reader_scope_changed")
        finally:
            os.close(again)
    finally:
        os.close(directory)


def external_reader_handoff_clear(lock):
    """False on marker, unknown state, wrong lock or non-POSIX.

    Absence means only no recorded Cifereca handoff in this state directory.
    It cannot by itself authorize an existing or production library.
    """
    try:
        if (type(lock) is not InterProcessLock or os.name != "posix"
                or lock.path != paths.acquisition_lock_file(create=False)
                or not lock.strict_current()):
            return False
        fd = _open_root(lock.path.parent)
        try:
            try:
                os.stat(_MARKER, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                # Do not accept absence in a detached or substituted state
                # directory, nor a strict lease on another acquisition lock.
                again = _open_root(lock.path.parent)
                try:
                    first, second = os.fstat(fd), os.fstat(again)
                    if (first.st_dev, first.st_ino) != (second.st_dev, second.st_ino):
                        return False
                    try:
                        os.stat(_MARKER, dir_fd=again, follow_symlinks=False)
                    except FileNotFoundError:
                        return (lock.path == paths.acquisition_lock_file(create=False)
                                and lock.strict_current())
                    return False
                finally:
                    os.close(again)
            return False
        finally:
            os.close(fd)
    except Exception:
        return False
