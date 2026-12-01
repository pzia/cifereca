"""Private Linux session witness for an independently supervised synthetic corpus.

This primitive is NOT a writer grant and is not connected to the production
admission. The trusted privileged launcher must provision a dedicated UID,
exclude untrusted processes of that UID and establish the synthetic scope.
Neither the socket nor DAC alone proves those external conditions.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import select
import socket
import stat
import struct
import sys


def _coordinates(base, uid):
    """Observe exact coordinates without opening SQLite (POSIX lock lifetime)."""
    if (sys.platform != "linux" or type(uid) is not int or uid <= 0
            or not base.is_absolute() or base.resolve(strict=True) != base):
        raise ValueError("organizer_session_namespace")
    # The worker must not be able to rename its allocation from outside.
    # Root-owned sticky ancestors (e.g. /tmp) are acceptable; the immediate
    # parent itself must not be writable by group or others.
    for index, parent in enumerate(base.parents):
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or (info.st_mode & 0o022 and
                    (index == 0 or not info.st_mode & stat.S_ISVTX))):
            raise ValueError("organizer_session_parent")
    result = []
    for path, directory in ((base, True), (base / "library", True),
                            (base / "state", True), (base / "config.json", False),
                            (base / "state.sqlite", False)):
        if path.resolve(strict=True) != path:
            raise ValueError("organizer_session_symlink")
        info = path.lstat()
        if (info.st_uid != uid
                or not (stat.S_ISDIR(info.st_mode) if directory else
                        stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                or (path == base and stat.S_IMODE(info.st_mode) != 0o700)
                or info.st_mode & 0o022):
            raise ValueError("organizer_session_coordinates")
        result.append([info.st_dev, info.st_ino, info.st_mode, info.st_uid])
    parent = base.parent.lstat()
    result.append([parent.st_dev, parent.st_ino, parent.st_mode, parent.st_uid])
    return result


def _lock_coordinates(base, uid, path):
    path = Path(path)
    if (not path.is_absolute() or not path.is_relative_to(base / "state")
            or path.name != "local-acquisition.lock"
            or path.resolve(strict=True) != path):
        raise ValueError("organizer_session_lock_path")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
            or info.st_nlink != 1 or info.st_mode & 0o022):
        raise ValueError("organizer_session_lock_inode")
    return [str(path), info.st_dev, info.st_ino, info.st_mode, info.st_uid]


def _config_digest(base):
    return sha256((base / "config.json").read_bytes()).hexdigest()


def _supervisor_session_packet(base, uid, *, lock_path=None):
    """Trusted root launcher observes the corpus before spawning its worker."""
    if os.geteuid() != 0:
        raise ValueError("organizer_session_supervisor_uid")
    base = Path(base)
    packet = {"schema": 1, "uid": uid,
              "coordinates": _coordinates(base, uid)}
    if lock_path is not None:
        packet["lock"] = _lock_coordinates(base, uid, lock_path)
        packet["config_digest"] = _config_digest(base)
    return json.dumps(packet, separators=(",", ":"), sort_keys=True).encode("ascii")


class _IndependentSessionWitness:
    """One-shot witness, valid only while its actual root parent is connected.

    A root-created AF_UNIX socketpair inherited by the child authenticates
    its creator via SO_PEERCRED. No caller assertion or path alone suffices.
    A second packet, EOF, credential drift or coordinate drift revokes the
    witness irreversibly. The witness owns its socket; no renewal protocol.
    """
    def __init__(self, base, channel):
        self._channel = channel
        self._base = Path(base)
        self._pid = os.getpid()
        self._parent = os.getppid()
        self._uid = os.geteuid()
        self._revoked = False
        self._claimed = False
        self._lock_stamp = None
        self._config_stamp = None
        try:
            if not self._peer_current():
                raise ValueError("organizer_session_peer")
            channel.settimeout(5)
            raw, ancillary, flags, _ = channel.recvmsg(8192)
            if ancillary or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                raise ValueError("organizer_session_packet")
            self._coordinates = _coordinates(self._base, self._uid)
            expected = {"schema": 1, "uid": self._uid,
                        "coordinates": self._coordinates}
            received = json.loads(raw)
            if type(received) is not dict:
                raise ValueError("organizer_session_packet")
            if "lock" in received:
                self._lock_stamp = _lock_coordinates(
                    self._base, self._uid, received["lock"][0])
                self._config_stamp = _config_digest(self._base)
                expected.update(lock=self._lock_stamp,
                                config_digest=self._config_stamp)
            if received != expected or not self.current():
                raise ValueError("organizer_session_packet")
        except BaseException:
            self.close()
            raise

    def _peer_current(self):
        if (sys.platform != "linux" or self._uid <= 0
                or os.getpid() != self._pid or os.getppid() != self._parent
                or os.geteuid() != self._uid
                or type(self._channel) is not socket.socket
                or self._channel.family != socket.AF_UNIX
                or self._channel.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE)
                    != socket.SOCK_SEQPACKET):
            return False
        peer = self._channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                        struct.calcsize("3i"))
        pid, uid, _ = struct.unpack("3i", peer)
        return pid == self._parent and uid == 0

    def current(self):
        if self._revoked:
            return False
        try:
            valid = (self._peer_current()
                     and not select.select([self._channel], [], [], 0)[0]
                     and _coordinates(self._base, self._uid) == self._coordinates
                     and (self._lock_stamp is None or (
                         _lock_coordinates(self._base, self._uid, self._lock_stamp[0])
                         == self._lock_stamp
                         and _config_digest(self._base) == self._config_stamp))
                     and self._peer_current()
                     and not select.select([self._channel], [], [], 0)[0])
        except Exception:
            valid = False
        if not valid:
            self.close()
        return valid

    def claim(self, lock_path):
        """Consume this witness for precisely one independently opened Core."""
        if self._claimed:
            self.close()
            return False
        self._claimed = True
        if (self._lock_stamp is None or str(lock_path) != self._lock_stamp[0]
                or not self.current()):
            self.close()
            return False
        return True

    def close(self):
        self._revoked = True
        channel, self._channel = self._channel, None
        if channel is not None:
            channel.close()
