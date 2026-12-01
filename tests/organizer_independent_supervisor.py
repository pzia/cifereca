"""Privileged synthetic-only launcher; never accept an existing library.

The trusted isolated runner is the security boundary against root and other
processes that could acquire the selected numeric UID. No UID is reused by
this launcher, and the worker cannot change the root-owned allocation parent.
This module is private test infrastructure, not an installed user command.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import pwd
import secrets
import signal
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
        parent.chmod(0o711)
        base = parent / "synthetic"
        base.mkdir(mode=0o700)
        os.chown(base, uid, uid)
        try:
            yield base, uid
        finally:
            # Only processes of this freshly selected, private test UID.
            # Refuse reuse; no host library or caller path can be targeted.
            for pid in _uid_processes(uid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def _spawn(base, uid, argv, *, pass_fds=(), **kwargs):
    if _uid_processes(uid):
        raise RuntimeError("independent_uid_busy")
    return subprocess.Popen(
        argv, user=uid, group=uid, extra_groups=[], umask=0o077,
        cwd=base, env=_isolated_environment(base), pass_fds=pass_fds,
        **kwargs,
    )


@contextmanager
def _supervised_synthetic_worker(seed_argv, worker_argv, *, lock_relative):
    """Seed in a separate held Core process, then supervise a fresh worker.

    argv is trusted test code, never a request from a plugin or user.
    The worker receives only the inherited socket FD and the synthetic base.
    """
    with _fresh_synthetic_allocation() as (base, uid):
        with _spawn(base, uid, [*seed_argv, str(base)]) as seed:
            if seed.wait(timeout=60) != 0:
                raise RuntimeError("independent_seed_failed")
        if _uid_processes(uid):
            raise RuntimeError("independent_seed_not_quiescent")
        packet = _supervisor_session_packet(
            base, uid, lock_path=base / lock_relative)
        supervisor, child_socket = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with supervisor, child_socket:
            with _spawn(
                base, uid, [*worker_argv, str(base), str(child_socket.fileno())],
                pass_fds=(child_socket.fileno(),), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as worker:
                child_socket.close()
                try:
                    if _uid_processes(uid) != {worker.pid}:
                        raise RuntimeError("independent_worker_uid_not_exclusive")
                    supervisor.send(packet)
                    yield worker, supervisor
                finally:
                    supervisor.close()
                    if worker.poll() is None:
                        worker.kill()
                    worker.wait(timeout=10)
