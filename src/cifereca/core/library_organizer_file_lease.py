"""Private Linux per-inode lease for a freshly confined organizer runtime.

The allocation owner is trusted; DAC excludes distinct unprivileged UIDs,
not root or another process with the owner's UID. Never enroll a real library.
"""
import os
import array
import json
import socket
import subprocess
import stat
import sys


class _KernelRelocationFileLease:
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


def _supervise_relocation_lease(channel_fd, parent_pid, base, source, destination,
                                recovery_signature):
    """The independent process owns the kernel lease; it never relocates a file."""
    from pathlib import Path
    import ctypes
    import signal
    with socket.socket(fileno=channel_fd) as channel:
        lease = None
        try:
            # Linux parent-death signal closes the lease even on abrupt exit.
            # Recheck the parent after setting it to cover the startup race.
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "organizer_supervisor_pdeathsig")
            if os.getppid() != parent_pid:
                raise ValueError("organizer_supervisor_parent_changed")
            lease = _KernelRelocationFileLease(
                Path(base), Path(source), Path(destination),
                recovery_signature=recovery_signature)
            if not lease.current() or os.getppid() != parent_pid:
                raise ValueError("organizer_supervisor_revoked")
            fd = lease.duplicate(Path(source))
            try:
                channel.sendmsg([b"OK"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                           array.array("i", [fd]))])
            finally:
                os.close(fd)
            channel.settimeout(0.25)
            while os.getppid() == parent_pid and lease.current():
                try:
                    # No command can acquire, extend or replace the grant.
                    channel.recv(1)
                    break
                except socket.timeout:
                    continue
        except OSError as exc:
            try:
                channel.send(("E:" + str(exc.errno or 5)).encode("ascii"))
            except OSError:
                pass
        except Exception:
            try:
                channel.send(b"REFUSED")
            except OSError:
                pass
        finally:
            if lease is not None:
                lease.close()


class _RelocationFileLease(_KernelRelocationFileLease):
    """Writer-side descriptor capability, never acquires or unlocks a lease.

    The supervisor PID owns the Linux lease and its signal destination.
    The private allocation owner remains trusted (same UID/root is not an
    adversarial boundary). The writer cannot renew a revoked capability.
    """
    def __init__(self, base, source, destination, *, recovery_signature=None):
        if sys.platform != "linux":
            raise RuntimeError("organizer_file_lease_unsupported")
        self._fd = None
        self._channel = None
        self._supervisor = None
        self._revoked = False
        self._pid = os.getpid()
        self._uid = os.geteuid()
        self._base = base
        self._paths = (source, destination)
        self._base_inode = self._private_base()
        try:
            parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self._channel = parent
            with child:
                self._supervisor = subprocess.Popen(
                    [sys.executable, "-c",
                     "import json,sys; from cifereca.core.library_organizer_file_lease "
                     "import _supervise_relocation_lease as supervise; "
                     "supervise(int(sys.argv[1]), int(sys.argv[2]), "
                     "*sys.argv[3:6], json.loads(sys.argv[6]))",
                     str(child.fileno()), str(self._pid), str(base), str(source),
                     str(destination), json.dumps(recovery_signature)],
                    pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            parent.settimeout(10)
            integers = array.array("i")
            reply, ancillary, flags, _ = parent.recvmsg(
                128, socket.CMSG_SPACE(integers.itemsize * 4),
                socket.MSG_CMSG_CLOEXEC)
            for level, kind, payload in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    integers.frombytes(payload[:len(payload) - len(payload) % integers.itemsize])
            try:
                if (reply != b"OK" or len(integers) != 1
                        or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC)):
                    if reply.startswith(b"E:") and not integers:
                        error = int(reply[2:])
                        raise OSError(error, os.strerror(error))
                    raise ValueError("organizer_supervisor_refused")
                self._fd = integers.pop()
            finally:
                for fd in integers:
                    os.close(fd)
            self._signature = self._identity(os.fstat(self._fd))
            self.require_named(source)
            if recovery_signature is not None:
                self.require_named(destination)
        except BaseException:
            self.close()
            raise

    def current(self):
        import fcntl
        if self._revoked or self._fd is None or self._supervisor is None:
            return False
        try:
            info = os.fstat(self._fd)
            valid = (os.getpid() == self._pid and os.geteuid() == self._uid
                     and self._supervisor.poll() is None
                     and self._private_base() == self._base_inode
                     and self._identity(info) == self._signature
                     and info.st_nlink in (1, 2)
                     and fcntl.fcntl(self._fd, fcntl.F_GETOWN) == self._supervisor.pid
                     and fcntl.fcntl(self._fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK
                     and self._supervisor.poll() is None)
        except Exception:
            valid = False
        if not valid:
            self._revoked = True
        return valid

    def close(self):
        self._revoked = True
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)
        if self._channel is not None:
            channel, self._channel = self._channel, None
            channel.close()
        if self._supervisor is not None and os.getpid() == self._pid:
            process, self._supervisor = self._supervisor, None
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
