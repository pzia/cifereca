"""Characterize DAC isolation and inherited descriptors; no production grant."""
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux DAC probe")


def test_distinct_uid_namespace_and_preopened_descriptor():
    if os.geteuid() != 0:
        pytest.skip("requires dedicated privileged synthetic test runner")
    from tempfile import TemporaryDirectory
    # Fresh root-owned allocation; never chmod or chown an existing library.
    with TemporaryDirectory(prefix="cifereca-dac-") as directory:
        from pathlib import Path
        root = Path(directory)
        source = root / "source.epub"
        destination = root / "destination.epub"
        source.write_bytes(b"synthetic")
        source.chmod(0o600)
        uid = gid = 65534
        def reader(code, *args, pass_fds=()):
            return subprocess.run(
                [sys.executable, "-c", code, *map(str, args)],
                user=uid, group=gid, extra_groups=[], pass_fds=pass_fds,
                timeout=5, capture_output=True, text=True,
            )
        denied = (
            "import sys,os,errno\n"
            "try: fd=os.open(sys.argv[1],int(sys.argv[2]))\n"
            "except OSError as e: sys.exit(0 if e.errno==errno.EACCES else 2)\n"
            "else: os.close(fd); sys.exit(3)\n"
        )
        assert reader(denied, source, os.O_RDONLY).returncode == 0
        assert reader(denied, destination, os.O_CREAT | os.O_WRONLY).returncode == 0
        fd = os.open(source, os.O_RDONLY)
        try:
            # DAC does not revoke a descriptor already held by a reader.
            assert reader(
                "import os,sys; assert os.read(int(sys.argv[1]),9)==b'synthetic'",
                fd, pass_fds=(fd,),
            ).returncode == 0
            source.rename(destination)
            assert reader(denied, destination, os.O_RDONLY).returncode == 0
            assert reader(
                "import os,sys; assert os.pread(int(sys.argv[1]),9,0)==b'synthetic'",
                fd, pass_fds=(fd,),
            ).returncode == 0
        finally:
            os.close(fd)
        # Releasing the namespace permits the distinct identity to read.
        root.chmod(0o755)
        destination.chmod(0o644)
        assert reader(
            "import sys; assert open(sys.argv[1],'rb').read()==b'synthetic'",
            destination,
        ).returncode == 0


def test_dac_and_lease_composition():
    import errno
    import fcntl
    import signal
    from pathlib import Path
    from tempfile import TemporaryDirectory

    if os.geteuid() != 0:
        pytest.skip("requires dedicated privileged synthetic test runner")
    with TemporaryDirectory(prefix="cifereca-combined-") as directory:
        root = Path(directory)
        source = root / "source.epub"
        destination = root / "destination.epub"
        source.write_bytes(b"synthetic")
        source.chmod(0o600)
        def reader(code, *args, pass_fds=()):
            return subprocess.run(
                [sys.executable, "-c", code, *map(str, args)],
                user=65534, group=65534, extra_groups=[],
                pass_fds=pass_fds, timeout=5, capture_output=True,
            )
        denied = (
            "import os,sys,errno\n"
            "try: fd=os.open(sys.argv[1],int(sys.argv[2]))\n"
            "except OSError as e: sys.exit(0 if e.errno==errno.EACCES else 2)\n"
            "else: os.close(fd); sys.exit(3)\n"
        )
        fd = os.open(source, os.O_RDWR | os.O_CLOEXEC)
        previous = signal.signal(signal.SIGIO, lambda *_: None)
        try:
            inherited = os.open(source, os.O_RDONLY)
            try:
                with subprocess.Popen(
                    [sys.executable, "-c",
                     "import os,sys; assert os.read(int(sys.argv[1]),9)==b'synthetic'; print('ready',flush=True); sys.stdin.read()",
                     str(inherited)], user=65534, group=65534, extra_groups=[],
                    pass_fds=(inherited,), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, text=True,
                ) as child:
                    os.close(inherited)
                    inherited = None
                    try:
                        assert child.stdout.readline() == "ready\n"
                        with pytest.raises(OSError) as exc:
                            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
                        assert exc.value.errno == errno.EAGAIN
                    finally:
                        child.kill()
                        child.wait(timeout=5)
            finally:
                if inherited is not None:
                    os.close(inherited)
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            assert reader(denied, source, os.O_RDONLY).returncode == 0
            assert reader(denied, destination, os.O_CREAT | os.O_WRONLY).returncode == 0
            source.rename(destination)
            assert reader(denied, destination, os.O_RDONLY).returncode == 0
            assert reader(denied, source, os.O_CREAT | os.O_WRONLY).returncode == 0
            assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK
            # Revoke the grant before opening the namespace.
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
            assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_UNLCK
        finally:
            os.close(fd)
            signal.signal(signal.SIGIO, previous)
        root.chmod(0o755)
        destination.chmod(0o644)
        assert reader(
            "import sys; assert open(sys.argv[1],'rb').read()==b'synthetic'",
            destination,
        ).returncode == 0


def test_writer_must_reuse_leased_descriptor():
    import errno
    import fcntl
    import signal
    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix="cifereca-writer-lease-") as directory:
        source = Path(directory) / "source.epub"
        target = source.with_name("destination.epub")
        source.write_bytes(b"synthetic")
        fd = os.open(source, os.O_RDWR | os.O_CLOEXEC)
        previous = signal.signal(signal.SIGIO, lambda *_: None)
        try:
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            # The existing writer's hardlink/unlink protocol can preserve
            # the leased inode; its independent open for hashing cannot.
            assert os.pread(fd, 9, 0) == b"synthetic"
            os.link(source, target)
            source.unlink()
            assert os.stat(target).st_ino == os.fstat(fd).st_ino
            assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK
            with pytest.raises(OSError) as exc:
                os.open(target, os.O_RDONLY | os.O_NONBLOCK)
            assert exc.value.errno == errno.EAGAIN
            assert fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_WRLCK
        finally:
            os.close(fd)
            signal.signal(signal.SIGIO, previous)
