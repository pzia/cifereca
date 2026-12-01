"""Privileged synthetic-only launcher; no caller-provided library path."""
from contextlib import contextmanager
import os
from pathlib import Path
import pwd
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

from cifereca.core.library_organizer_session_witness import _supervisor_session_packet

_issued_uids = set()


def _uid_processes(uid):
    """All real/effective/saved/fs UID matches visible to the root runner."""
    found = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            status = (entry / "status").read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue
        fields = [line.split()[1:] for line in status.splitlines()
                  if line.startswith("Uid:")]
        if len(fields) != 1 or len(fields[0]) != 4:
            raise RuntimeError("independent_uid_visibility")
        if uid in map(int, fields[0]):
            found.add(int(entry.name))
    return found


def _fresh_uid():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise RuntimeError("independent_root_runner_required")
    for _ in range(32):
        uid = 200000 + secrets.randbelow(800000000)
        if uid in _issued_uids:
            continue
        try:
            pwd.getpwuid(uid)
        except KeyError:
            if not _uid_processes(uid):
                _issued_uids.add(uid)
                return uid
    raise RuntimeError("independent_uid_unavailable")


def _isolated_environment(base):
    return {
        "PATH": os.defpath, "LANG": "C.UTF-8", "HOME": str(base),
        **{"XDG_" + name + "_HOME": str(base / name.lower())
           for name in ("CONFIG", "DATA", "CACHE", "STATE")},
    }


@contextmanager
def _fresh_synthetic_allocation():
    uid = _fresh_uid()
    with TemporaryDirectory(prefix="cifereca-independent-", dir="/tmp") as name:
        parent = Path(name)
        # Strict lock opens every ancestor O_RDONLY | O_DIRECTORY.
        # Root owns this non-writable parent; the corpus stays private 0700.
        parent.chmod(0o755)
        base = parent / "synthetic"
        base.mkdir(mode=0o700)
        os.chown(base, uid, uid)
        try:
            yield base, uid
        finally:
            # Do not signal arbitrary PIDs selected by numeric UID. The
            # launched children are reaped explicitly; unexpected survivors
            # invalidate the qualification on the disposable hosted runner.
            if _uid_processes(uid):
                raise RuntimeError("independent_uid_not_quiescent")


def _spawn(base, uid, argv, *, pass_fds=(), **kwargs):
    if _uid_processes(uid):
        raise RuntimeError("independent_uid_busy")
    return subprocess.Popen(
        argv, user=uid, group=uid, extra_groups=[], umask=0o077,
        cwd=base, env=_isolated_environment(base), pass_fds=pass_fds,
        **kwargs,
    )


def _reap(child):
    if child.poll() is None:
        child.kill()
    child.wait(timeout=10)


@contextmanager
def _supervised_synthetic_worker(seed_argv, worker_argv, *, lock_relative):
    """The trusted hosted runner owns the namespace and exclusively grants UID.

    The seed process must exit before the second process receives the witness.
    Root and privileged actors able to assign this UID remain trusted.
    """
    with _fresh_synthetic_allocation() as (base, uid):
        seed = _spawn(base, uid, [*seed_argv, str(base)])
        try:
            if seed.wait(timeout=60) != 0:
                raise RuntimeError("independent_seed_failed")
        finally:
            _reap(seed)
        if _uid_processes(uid):
            raise RuntimeError("independent_seed_not_quiescent")
        packet = _supervisor_session_packet(
            base, uid, lock_path=base / lock_relative)
        supervisor, child_socket = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with supervisor, child_socket:
            worker = _spawn(
                base, uid, [*worker_argv, str(base), str(child_socket.fileno())],
                pass_fds=(child_socket.fileno(),), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            child_socket.close()
            try:
                if _uid_processes(uid) != {worker.pid}:
                    raise RuntimeError("independent_worker_uid_not_exclusive")
                supervisor.send(packet)
                yield worker, supervisor, base, uid
            finally:
                supervisor.close()
                _reap(worker)
                for stream in (worker.stdin, worker.stdout, worker.stderr):
                    stream.close()
