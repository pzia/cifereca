"""Linux kernel lease characterization, synthetic files only; not admission."""
import errno
import os
import signal
import subprocess
import sys

import pytest

fcntl = pytest.importorskip("fcntl")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(fcntl, "F_SETLEASE"),
    reason="Linux file leases required",
)


@pytest.fixture
def lease_file(tmp_path):
    path = tmp_path / "synthetic.epub"
    path.write_bytes(b"synthetic")
    fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
    notifications = []
    previous = signal.signal(signal.SIGIO, lambda *_: notifications.append(True))
    try:
        try:
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP, errno.EACCES):
                pytest.skip("filesystem or environment does not support leases")
            raise
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
        yield path, fd, notifications
    finally:
        os.close(fd)
        signal.signal(signal.SIGIO, previous)


def test_preexisting_reader_refuses_write_lease(lease_file):
    path, fd, _ = lease_file
    with subprocess.Popen(
        [sys.executable, "-c",
         "import sys; f=open(sys.argv[1],'rb'); print('ready',flush=True); sys.stdin.read()",
         str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as reader:
        try:
            assert reader.stdout.readline() == "ready\n"
            with pytest.raises(OSError) as exc:
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            assert exc.value.errno == errno.EAGAIN
        finally:
            reader.kill()
            reader.wait(timeout=5)
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK


@pytest.mark.parametrize("alias", [False, True])
def test_new_reader_breaks_lease_even_through_alias(lease_file, alias):
    path, fd, notifications = lease_file
    target = path
    if alias:
        target = path.with_name("alias.epub")
        os.link(path, target)
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    probe = (
        "import os,sys,errno\n"
        "try: fd=os.open(sys.argv[1],os.O_RDONLY|os.O_NONBLOCK)\n"
        "except OSError as e: sys.exit(0 if e.errno==errno.EAGAIN else 2)\n"
        "else: os.close(fd); sys.exit(3)\n"
    )
    result = subprocess.run([sys.executable, "-c", probe, str(target)], timeout=5)
    assert result.returncode == 0
    assert notifications
    # F_GETLEASE reports the target of the pending downgrade, not a
    # continuing exclusive grant. Never treat a break as authorization.
    assert fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_WRLCK
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
    assert subprocess.run(
        [sys.executable, "-c", "import sys; assert open(sys.argv[1],'rb').read()==b'synthetic'",
         str(target)], timeout=5,
    ).returncode == 0
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK


def test_lease_is_not_a_namespace_fence(lease_file):
    path, fd, _ = lease_file
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    moved = path.with_name("moved.epub")
    path.rename(moved)
    path.write_bytes(b"replacement")
    # A lease protects an inode, not the pathname or a future destination.
    assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK
    assert subprocess.run(
        [sys.executable, "-c",
         "import sys; assert open(sys.argv[1],'rb').read()==b'replacement'",
         str(path)], timeout=5,
    ).returncode == 0


def test_blocking_reader_resumes_after_kernel_deadline(lease_file):
    path, fd, notifications = lease_file
    # Observe the actual host deadline; never modify a global sysctl.
    with open("/proc/sys/fs/lease-break-time", encoding="ascii") as setting:
        seconds = int(setting.read())
    assert 0 <= seconds <= 120, "unexpected kernel lease deadline"
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    with subprocess.Popen(
        [sys.executable, "-c",
         "import sys; assert open(sys.argv[1],'rb').read()==b'synthetic'",
         str(path)],
    ) as reader:
        try:
            assert reader.wait(timeout=seconds + 15) == 0
            assert notifications
            assert fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_WRLCK
        finally:
            if reader.poll() is None:
                reader.kill()
                reader.wait(timeout=5)
