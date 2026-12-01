"""Private Linux per-inode lease for a freshly confined organizer runtime.

The allocation owner is trusted; DAC excludes distinct unprivileged UIDs,
not root or another process with the owner's UID. Never enroll a real library.
"""
import os
import stat
import sys


class _RelocationFileLease:
    def __init__(self, base, source, destination, *, recovery_signature=None):
        if sys.platform != "linux":
            raise RuntimeError("organizer_file_lease_unsupported")
        import fcntl
        import signal

        self._fd = None
        self._revoked = False
        self._pid = os.getpid()
        self._uid = os.geteuid()
        self._base = base
        self._paths = (source, destination)
        try:
            self._base_inode = self._private_base()
            if (source == destination or not all(
                    p.is_absolute() and p.is_relative_to(base) and p != base
                    and p.resolve(strict=False) == p for p in self._paths)
                    or (recovery_signature is None and (destination.exists() or destination.is_symlink()))):
                raise ValueError("organizer_file_lease_coordinates")
            self._fd = os.open(source, os.O_RDWR | os.O_NOFOLLOW |
                               os.O_NONBLOCK | os.O_CLOEXEC)
            before = os.fstat(self._fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != self._uid
                    or before.st_nlink != (1 if recovery_signature is None else 2)
                    or before.st_size <= 0):
                raise ValueError("organizer_file_lease_source")
            self._signature = self._identity(before)
            # A lease break must not kill the worker or require installing a
            # process-global SIGIO handler. Kernel state, not signal delivery,
            # is the authority; the ignored SIGURG is only its notification.
            if signal.getsignal(signal.SIGURG) not in (signal.SIG_DFL, signal.SIG_IGN):
                raise ValueError("organizer_file_lease_signal")
            fcntl.fcntl(self._fd, fcntl.F_SETOWN, self._pid)
            fcntl.fcntl(self._fd, fcntl.F_SETSIG, signal.SIGURG)
            fcntl.fcntl(self._fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            self.require_named(source)
            if recovery_signature is not None:
                from .derived_variant_publication import _file_signature
                if tuple(recovery_signature) != _file_signature(before)[:-1]:
                    raise ValueError("organizer_recovery_inode_changed")
                self.require_named(destination)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid,
                info.st_size, info.st_mtime_ns)

    def _private_base(self):
        info = self._base.lstat()
        if (self._base.resolve(strict=True) != self._base
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != self._uid
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("organizer_file_lease_namespace")
        return info.st_dev, info.st_ino

    def current(self):
        import fcntl
        import signal

        if self._revoked or self._fd is None:
            return False
        try:
            info = os.fstat(self._fd)
            valid = (os.getpid() == self._pid and os.geteuid() == self._uid
                     and self._private_base() == self._base_inode
                     and signal.getsignal(signal.SIGURG) in (signal.SIG_DFL, signal.SIG_IGN)
                     and self._identity(info) == self._signature
                     and info.st_nlink in (1, 2)
                     and fcntl.fcntl(self._fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK)
        except Exception:
            valid = False
        if not valid:
            self._revoked = True
        return valid

    def require_named(self, path):
        try:
            if (not self.current() or path not in self._paths
                    or path.resolve(strict=True) != path
                    or self._identity(path.lstat()) != self._signature
                    or not self.current()):
                raise ValueError("organizer_file_lease_revoked")
        except Exception:
            self._revoked = True
            raise

    def duplicate(self, path):
        self.require_named(path)
        fd = os.dup(self._fd)
        try:
            self.require_named(path)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def close(self):
        self._revoked = True
        if self._fd is not None:
            import fcntl

            fd, self._fd = self._fd, None
            try:
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
            except OSError:
                pass
            finally:
                os.close(fd)
