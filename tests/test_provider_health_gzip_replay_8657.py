"""Gzip replay accepts one bounded, attested wire stream in the offline worker."""
from base64 import b64encode
import gzip

import httpx
import pytest

from cifereca import http_trace
from cifereca.core.provider_health_replay import (
    CapturedReadTransport, ReplayUnavailable, _run_isolated_replay, projection_digest,
)
from cifereca.diagnostic_task_context import diagnostic_task_scope, diagnostic_task_reference


URL = "https://fixture.invalid/read"
MODULE = ("fixture_replay_gzip", '''
def parse_projection(capability, read):
    response = read("GET", "https://fixture.invalid/read")
    assert response.content == b"fixture"
    assert response.headers == {"content-type": "text/plain"}
    return (("loan", "notice", "Title", ""),)
''')
BOUND_MODULE = ("fixture_replay_bound", '''
def parse_projection(capability, read):
    read("GET", "https://fixture.invalid/read")
    return ()
''')
FIXTURE = gzip.compress(b"fixture", mtime=0)
LIMIT = 4 * 1024 * 1024


def _wire_row(body):
    return ("GET", URL, 200, "text/plain", b64encode(body).decode("ascii"), "gzip")


@pytest.mark.parametrize("representation", ["transport_bytes", "httpx_buffered_content", "unknown"])
def test_gzip_archive_requires_attested_wire_representation(monkeypatch, representation):
    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    capture = http_trace.HTTPTraceCapture()
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        request = httpx.Request("GET", URL, headers={"cookie": "synthetic-private"})
        entry = capture.begin(request, "fixture")
        entry.finish_body("request", "complete")
        entry.response(httpx.Response(200, headers={
            "content-type": "text/plain", "content-encoding": "gzip",
            "set-cookie": "synthetic-private",
        }, stream=httpx.ByteStream(b"")))
        entry.entry["response_body"]["representation"] = representation
        entry.observe("response", FIXTURE)
        entry.finish_body("response", "complete")
        entry.terminal("complete")
    snapshot = capture.snapshot()
    snapshot["session_ref"] = ref
    payload = http_trace.build_http_trace_zip(snapshot)
    if representation != "transport_bytes":
        with pytest.raises(ReplayUnavailable, match="replay_encoding"):
            CapturedReadTransport(payload, evidence_ref=ref, producer="fixture")
        return

    tape = CapturedReadTransport(payload, evidence_ref=ref, producer="fixture")
    rows = tape.isolated_entries()
    assert rows == [_wire_row(FIXTURE)]
    result = _run_isolated_replay((MODULE,), rows, "loans")
    assert result == {"digest": projection_digest((("loan", "notice", "Title", ""),)), "rows": 1}
    with pytest.raises(ReplayUnavailable, match="replay_encoding"):
        tape.read_recorded("GET", URL)


@pytest.mark.parametrize("body", [
    b"fixture", FIXTURE[:-1], FIXTURE + b"suffix", FIXTURE + FIXTURE,
    FIXTURE[:-8] + bytes([FIXTURE[-8] ^ 1]) + FIXTURE[-7:],
])
def test_gzip_worker_rejects_nonterminal_or_invalid_streams(body):
    with pytest.raises(ReplayUnavailable):
        _run_isolated_replay((MODULE,), [_wire_row(body)], "loans")


@pytest.mark.parametrize("length", [0, LIMIT, LIMIT + 1])
def test_gzip_worker_enforces_decoded_limits(length):
    row = _wire_row(gzip.compress(b"z" * length, mtime=0))
    if length <= LIMIT:
        assert _run_isolated_replay((BOUND_MODULE,), [row], "loans")["rows"] == 0
    else:
        with pytest.raises(ReplayUnavailable):
            _run_isolated_replay((BOUND_MODULE,), [row], "loans")


def test_gzip_worker_applies_a_single_decoded_budget_to_the_tape():
    large = _wire_row(gzip.compress(b"z" * LIMIT, mtime=0))
    source = ("fixture_replay_aggregate", '''
def parse_projection(capability, read):
    read("GET", "https://fixture.invalid/read")
    read("GET", "https://fixture.invalid/read")
    return ()
''')
    assert _run_isolated_replay((source,), [large, _wire_row(gzip.compress(b""))], "loans")["rows"] == 0
    with pytest.raises(ReplayUnavailable):
        _run_isolated_replay((source,), [large, _wire_row(FIXTURE)], "loans")
