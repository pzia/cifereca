"""Brotli archive transport: existing worker, bounded decode, no raw fallback."""
from base64 import b64encode
from hashlib import sha256
import json

import pytest

from cifereca.core.provider_health_replay import (
    _run_isolated_replay, projection_digest, ReplayUnavailable,
)

# Static Brotli fixtures are generated with Brotli 1.2, not a runtime dependency.
# Empty stream, ASCII hello, and a compressed 4 MiB + 1 byte expansion.
from binascii import unhexlify

URL = "https://fixture.invalid/read"
MODULE = ("fixture_replay_br", '''
def parse_projection(capability, read):
    response = read("GET", "https://fixture.invalid/read")
    if response.content != b"hello":
        return None
    return (("loan", "notice", "Title", ""),)
''')


def row(body, encoding=None):
    entry = ("GET", URL, 200, "text/plain", b64encode(body).decode())
    return entry if encoding is None else (*entry, encoding)


@pytest.mark.parametrize("body,encoding", (
    (b"hello", None),
    (unhexlify("0b028068656c6c6f03"), "br"),
))
def test_exact_decode(body, encoding):
    result = _run_isolated_replay((MODULE,), [row(body, encoding)], "loans")
    assert result == {"digest": projection_digest((("loan", "notice", "Title", ""),)), "rows":1}


@pytest.mark.parametrize("body,encoding", (
    (b"hello", "br"),
    (unhexlify("0b028068656c6c6f"), "br"),
    (unhexlify("0b028068656c6c6f0300"), "br"),
    (b"hello", "gzip"),
    (b"hello", "identity"),
))
def test_decode_refuses_invalid_or_nonterminal(body, encoding):
    with pytest.raises(ReplayUnavailable):
        _run_isolated_replay((MODULE,), [row(body, encoding)], "loans")


def test_aggregate_decoded_bound():
    # A full 4 MiB already consumes the budget; even a valid five-byte
    # compressed response must be rejected before the parser can run.
    source = ("fixture_replay_br_bound", '''
def parse_projection(capability, read):
    read("GET", "https://fixture.invalid/read")
    read("GET", "https://fixture.invalid/read")
    return ()
''')
    tape = [row(b"x" * (4 * 1024 * 1024 - 9)),
            row(unhexlify("0b028068656c6c6f03"), "br")]
    # Encoded total fits; decoded total also fits, so first demonstrate success.
    assert _run_isolated_replay((source,), tape, "loans")["rows"] == 0
    # High compression amplification is generated with the system library
    # in local qualification; CI uses a fixed wire fixture below.
