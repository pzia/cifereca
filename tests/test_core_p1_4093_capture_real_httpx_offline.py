"""P1 #4093: GUI --capture + actual HTTPX Trace wrapper, fully offline.

Real transport code runs against a deterministic httpx.MockTransport, not a
provider or external internet. These tests verify that session ZIP and TXT
exports contain the observed redirects, gzip responses, decoded HTML and logs.
"""
from __future__ import annotations

import gzip
import json
import logging
import sys
import zipfile

import httpx

from cifereca import app, http_trace
from cifereca.core.capture_session_export import validate_capture_session
from cifereca.http_trace import HTTPTraceCapture, TraceHTTPTransport
from cifereca.logging_utils import diagnostics_level, set_diagnostics_level


def test_capture_gui_session_observes_only_real_mock_httpx_requests_and_html(
    monkeypatch, tmp_path, capsys,
):
    previous_level = diagnostics_level()
    set_diagnostics_level("normal")
    before_mirrors = {
        handler for handler in logging.getLogger("cifereca").handlers
        if getattr(handler, "_cifereca_trace_console", False)
    }
    input_argv = ["cifereca", "--capture", "--capture-dir", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", input_argv)
    monkeypatch.setattr(app, "build_identity", lambda: {"status": "unavailable"})
    # This process-local buffer represents exactly the newly started GUI.
    fresh = HTTPTraceCapture()
    monkeypatch.setattr(http_trace, "HTTP_TRACE", fresh)
    requests: list[tuple[str, str]] = []
    html = "<html><body>PRIVATE_SYNTHETIC_LIVRE é</body></html>"
    compressed = gzip.compress(html.encode("utf-8"))

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/catalog":
            return httpx.Response(302, headers={"Location": "/book"})
        assert request.url.path == "/book"
        return httpx.Response(
            200,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Content-Encoding": "gzip",
            },
            stream=httpx.ByteStream(compressed),
        )

    def simulate_gui(*, capture_mode=False):
        assert capture_mode is True
        logging.getLogger("cifereca").error("PRIVATE_SYNTHETIC_STARTUP")
        with httpx.Client(
            transport=TraceHTTPTransport(
                transport=httpx.MockTransport(respond), producer="synthetic-offline",
            ),
            base_url="https://example.invalid", follow_redirects=True,
        ) as client:
            response = client.get("/catalog", headers={"X-Private": "PRIVATE_KEY"})
            assert response.status_code == 200
            assert response.text == html
        logging.getLogger("cifereca").error("PRIVATE_SYNTHETIC_SHUTDOWN")
        return 0

    monkeypatch.setattr(app, "_run_application", simulate_gui)
    assert app.main() == 0
    # Exporting must not replay any GET and redirects are independent entries.
    assert requests == [("GET", "/catalog"), ("GET", "/book")]
    archive_path, = list(tmp_path.glob("cifereca-capture-*.zip"))
    assert validate_capture_session(archive_path)["status"] == "valid"
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        index = json.loads(archive.read("http/index.json"))
        log = archive.read("logs/journal.jsonl")
        assert b"PRIVATE_SYNTHETIC_STARTUP" in log
        assert b"PRIVATE_SYNTHETIC_SHUTDOWN" in log
        assert len(index["exchanges"]) == 2
        assert manifest["http_exchanges"] == 2
        first, second = index["exchanges"]
        assert first["response"]["status_code"] == 302
        assert second["response"]["status_code"] == 200
        assert second["request"]["headers"]
        assert b"PRIVATE_KEY" in archive.read("http/index.json")
        ref = second["exchange_ref"]
        assert archive.read(f"http/bodies/{ref}-response.bin") == compressed
        assert archive.read(f"html/{ref}.html") == html.encode("utf-8")
        assert index["html_projections"] == [{
            "exchange_ref": ref, "member": f"html/{ref}.html",
        }]
        assert manifest["html_projected"] == 1
    errors = capsys.readouterr().err
    assert "capture_zip:" in errors
    assert "PRIVATE_KEY" not in errors
    assert "PRIVATE_SYNTHETIC_LIVRE" not in errors
    assert requests == [("GET", "/catalog"), ("GET", "/book")]
    assert diagnostics_level() == "normal"
    assert sys.argv is input_argv
    after_mirrors = {
        handler for handler in logging.getLogger("cifereca").handlers
        if getattr(handler, "_cifereca_trace_console", False)
    }
    assert after_mirrors == before_mirrors
    set_diagnostics_level(previous_level)


def test_capture_txt_session_observes_real_mock_httpx_without_replay(
    monkeypatch, tmp_path, capsys,
):
    """P0 #8766: actual Trace wrapper feeds the TXT without network replay."""
    from cifereca.core.capture_text_export import validate_capture_text
    from tests.test_core_p0_8766_capture_text_export import _read_text_independently

    previous_level = diagnostics_level()
    set_diagnostics_level("normal")
    before_mirrors = {
        handler for handler in logging.getLogger("cifereca").handlers
        if getattr(handler, "_cifereca_trace_console", False)
    }
    input_argv = [
        "cifereca", "--capture", "--capture-format", "txt",
        "--capture-dir", str(tmp_path),
    ]
    monkeypatch.setattr(sys, "argv", input_argv)
    monkeypatch.setattr(app, "build_identity", lambda: {"status": "unavailable"})
    fresh = HTTPTraceCapture()
    monkeypatch.setattr(http_trace, "HTTP_TRACE", fresh)
    requests = []
    html = "<html><body>PRIVATE_SYNTHETIC_TXT é</body></html>"
    compressed = gzip.compress(html.encode("utf-8"))

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        assert request.url.path == "/book"
        return httpx.Response(
            200,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Content-Encoding": "gzip",
            },
            stream=httpx.ByteStream(compressed),
        )

    def simulate_gui(*, capture_mode=False):
        assert capture_mode is True
        logging.getLogger("cifereca").error("PRIVATE_SYNTHETIC_TXT_STARTUP")
        with httpx.Client(
            transport=TraceHTTPTransport(
                transport=httpx.MockTransport(respond), producer="synthetic-offline-txt",
            ),
            base_url="https://example.invalid",
        ) as client:
            response = client.get("/book", headers={"X-Private": "PRIVATE_TXT_KEY"})
            assert response.status_code == 200
            assert response.text == html
        logging.getLogger("cifereca").error("PRIVATE_SYNTHETIC_TXT_SHUTDOWN")
        return 0

    monkeypatch.setattr(app, "_run_application", simulate_gui)
    assert app.main() == 0
    assert requests == [("GET", "/book")]
    archive_path, = list(tmp_path.glob("cifereca-capture-*.txt"))
    assert list(tmp_path.glob("*.zip")) == []
    assert validate_capture_text(archive_path)["status"] == "valid"
    header, sections = _read_text_independently(archive_path)
    payloads = {row["id"]: payload for row, payload in sections}
    body_row = next(row for row, _payload in sections if row["kind"] == "http_body")
    ref = body_row["exchange_ref"]
    assert body_row["side"] == "response"
    assert body_row["source_representation"] in (
        "transport_bytes", "httpx_buffered_content",
    )
    assert body_row["exported_charset"] == "utf-8"
    assert payloads[f"http-{ref}-response"] == html.encode("utf-8")
    assert payloads[f"html-{ref}"] == html.encode("utf-8")
    assert header["text_coverage"] == "complete"
    assert b"PRIVATE_TXT_KEY" in archive_path.read_bytes()
    errors = capsys.readouterr().err
    assert "capture_txt:" in errors
    assert "PRIVATE_TXT_KEY" not in errors
    assert "PRIVATE_SYNTHETIC_TXT" not in errors
    assert requests == [("GET", "/book")]
    assert diagnostics_level() == "normal"
    assert sys.argv is input_argv
    after_mirrors = {
        handler for handler in logging.getLogger("cifereca").handlers
        if getattr(handler, "_cifereca_trace_console", False)
    }
    assert after_mirrors == before_mirrors
    set_diagnostics_level(previous_level)
