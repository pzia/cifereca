"""Synthetic session-witness qualification; no relocation or real corpus."""
import importlib.util
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux peer credentials")

MODULE = Path(__file__).resolve().with_name("library_organizer_session_witness.py")
if not MODULE.is_file():
    MODULE = (Path(__file__).resolve().parents[1] / "src/cifereca/core"
              / "library_organizer_session_witness.py")


def _module():
    spec = importlib.util.spec_from_file_location("session_witness", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_session_witness_refuses_unprivileged_or_same_process_peer():
    parent, channel = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with parent, channel:
        with pytest.raises(ValueError, match="organizer_session_peer"):
            _module()._IndependentSessionWitness(Path("/nonexistent"), channel)


@pytest.mark.parametrize("event", ["close", "second_packet", "config_replaced", "bad_packet"])
def test_root_parent_session_witness(event):
    if os.geteuid() != 0:
        pytest.skip("requires dedicated privileged synthetic test runner")
    uid = gid = 65534
    module = _module()
    # The corpus exists before the witness or worker. The launcher owns its
    # parent; the worker owns only the synthetic private allocation.
    with TemporaryDirectory(prefix="cifereca-session-", dir="/tmp") as directory:
        parent = Path(directory)
        parent.chmod(0o711)
        code = parent / "witness.py"
        shutil.copyfile(MODULE, code)
        code.chmod(0o644)
        base = parent / "synthetic"
        base.mkdir(mode=0o700)
        for name in ("library", "state"):
            (base / name).mkdir(mode=0o700)
        for name in ("config.json", "state.sqlite"):
            (base / name).write_bytes(b"synthetic-coordinate")
            (base / name).chmod(0o600)
        for path in (base, *base.iterdir()):
            os.chown(path, uid, gid)
        packet = module._supervisor_session_packet(base, uid)
        source = """
import importlib.util, socket, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("witness", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
channel = socket.socket(fileno=int(sys.argv[2]))
if sys.argv[4] == "bad_packet":
    try:
        m._IndependentSessionWitness(Path(sys.argv[3]), channel)
    except ValueError:
        sys.exit(0)
    sys.exit(2)
with_channel = m._IndependentSessionWitness(Path(sys.argv[3]), channel)
assert with_channel.current()
print("ready", flush=True)
sys.stdin.readline()
assert not with_channel.current()
assert not with_channel.current()
"""
        supervisor, worker = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with supervisor, worker:
            with subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", source, str(code),
                 str(worker.fileno()), str(base), event],
                user=uid, group=gid, extra_groups=[], pass_fds=(worker.fileno(),),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
            ) as child:
                worker.close()
                try:
                    supervisor.send(b"{}" if event == "bad_packet" else packet)
                    if event != "bad_packet":
                        assert select.select([child.stdout], [], [], 5)[0]
                        assert child.stdout.readline() == "ready\n"
                        if event == "close":
                            supervisor.close()
                        elif event == "second_packet":
                            supervisor.send(packet)
                        else:
                            config = base / "config.json"
                            config.rename(base / "original-config.json")
                            config.write_bytes(b"synthetic-coordinate")
                            config.chmod(0o600)
                            os.chown(config, uid, gid)
                    stdout, stderr = child.communicate(input="check\n", timeout=5)
                    assert child.returncode == 0, (stdout, stderr)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)
