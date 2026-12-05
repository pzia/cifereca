"""Brotli archive transport: existing worker, bounded decode, no raw fallback."""
from base64 import b64encode
import ctypes.util

import pytest

from cifereca.core.provider_health_replay import (
    _run_isolated_replay, projection_digest, ReplayUnavailable,
)

# Static Brotli fixtures are generated with Brotli 1.2, not a runtime dependency.
# Empty stream, ASCII hello and exact/over-limit compressed expansions.
from binascii import unhexlify

pytestmark = pytest.mark.skipif(ctypes.util.find_library("brotlidec") is None,
                                reason="optional system Brotli decoder unavailable")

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


@pytest.mark.parametrize("body,expected", (
    ("3b", True),
    ("9bffff3ff825f0e2b14020f7fe07", True),
    ("9b000040f825f0e2b14040f7fe07", False),
))
def test_decoded_bound(body, expected):
    source = ("fixture_replay_br_bound", '''
def parse_projection(capability, read):
    read("GET", "https://fixture.invalid/read")
    return ()
''')
    tape = [row(unhexlify(body), "br")]
    if expected:
        assert _run_isolated_replay((source,), tape, "loans")["rows"] == 0
    else:
        with pytest.raises(ReplayUnavailable):
            _run_isolated_replay((source,), tape, "loans")


def test_aggregate_decoded_bound():
    source = ("fixture_replay_br_bound", '''
def parse_projection(capability, read):
    read("GET", "https://fixture.invalid/read")
    read("GET", "https://fixture.invalid/read")
    return ()
''')
    tape = [row(unhexlify("9bffff3ff825f0e2b14020f7fe07"), "br"),
            row(unhexlify("0b028068656c6c6f03"), "br")]
    with pytest.raises(ReplayUnavailable):
        _run_isolated_replay((source,), tape, "loans")


@pytest.mark.parametrize("representation,encoding,body,expected", (
    ("transport_bytes", "br", "0b028068656c6c6f03", True),
    ("httpx_buffered_content", "br", "68656c6c6f", True),
    ("transport_bytes", "identity", "68656c6c6f", True),
    ("unknown", "br", "68656c6c6f", False),
    ("transport_bytes", "deflate", "68656c6c6f", False),
    ("transport_bytes", "br, br", "0b028068656c6c6f03", False),
))
def test_archive_representation_not_guessed(monkeypatch, representation, encoding, body, expected):
    import httpx
    from cifereca import http_trace
    from cifereca.diagnostic_task_context import diagnostic_task_scope, diagnostic_task_reference
    from cifereca.core.provider_health_replay import CapturedReadTransport
    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    capture = http_trace.HTTPTraceCapture()
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        exchange = capture.begin(httpx.Request("GET", URL), "fixture")
        exchange.finish_body("request", "complete")
        exchange.response(httpx.Response(200, headers={"content-type":"text/plain", "content-encoding":encoding},
                                         stream=httpx.ByteStream(b"")))
        exchange.entry["response_body"]["representation"] = representation
        exchange.observe("response", unhexlify(body))
        exchange.finish_body("response", "complete")
        exchange.terminal("complete")
    snapshot = capture.snapshot()
    snapshot["session_ref"] = ref
    payload = http_trace.build_http_trace_zip(snapshot)
    if not expected:
        with pytest.raises(ReplayUnavailable):
            CapturedReadTransport(payload, evidence_ref=ref, producer="fixture")
        return
    transport = CapturedReadTransport(payload, evidence_ref=ref, producer="fixture")
    try:
        tape = transport.isolated_entries()
        assert len(tape[0]) == (6 if encoding == "br" and representation == "transport_bytes" else 5)
        assert _run_isolated_replay((MODULE,), tape, "loans")["rows"] == 1
        if encoding == "br":
            with pytest.raises(ReplayUnavailable):
                transport.read_recorded("GET", URL)
    finally:
        transport.close()
