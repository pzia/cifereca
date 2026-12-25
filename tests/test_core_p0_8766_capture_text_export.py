"""P0 #8766: synthetic single-file TXT capture, CLI and closed validator."""
from __future__ import annotations

import copy
from contextlib import redirect_stderr, redirect_stdout
import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from cifereca import app
from cifereca.core import capture_session_export as session
from cifereca.core import capture_text_export as text
from cifereca.http_trace import HTTP_TRACE


def _journal(raw=b"synthetic startup\nsynthetic shutdown\n", coverage="complete"):
    return {
        "schema_version": 1,
        "format": "cifereca-capture-session-journal",
        "session_ref": "c" * 32, "process_id": 1234,
        "started_at_utc": "2026-11-01T10:00:00+00:00",
        "finished_at_utc": "2026-11-01T10:01:00+00:00",
        "coverage": coverage, "omitted_records": int(coverage == "partial"),
        "record_count": 2, "raw": raw,
    }


def _body(raw, state="complete", representation="transport_bytes",
          classification=None, observed=None):
    result = {
        "state": state,
        "observed_bytes": len(raw) if observed is None else observed,
        "representation": representation,
        "data": bytearray(raw),
    }
    if classification is not None:
        result["classification"] = classification
    return result


def _entry(ref, response_raw=b"", response_headers=(), *, request_raw=b"",
           request_headers=(), state="complete", representation="transport_bytes",
           classification=None, observed=None):
    return {
        "exchange_ref": ref,
        "started_at": "2026-11-01T10:00:10+00:00",
        "request": {
            "method": "POST", "url": "https://invalid.example/private?key=SYNTHETIC",
            "headers": list(request_headers), "producer": "synthetic",
        },
        "response": {"status_code": 200, "headers": list(response_headers)},
        "outcome": "complete", "duration_ms": 12,
        "request_body": _body(request_raw),
        "response_body": _body(
            response_raw, state=state, representation=representation,
            classification=classification, observed=observed,
        ),
    }


def _http(exchanges, omitted=0):
    return {
        "schema": "cifereca.http-trace/1", "session_ref": "h" * 32,
        "representation": "transport_bytes_before_response_decompression",
        "omitted_exchanges": omitted, "used_bytes": 0,
        "limits": {"body_bytes": 2097152, "session_bytes": 33554432,
                   "exchanges": 1000, "metadata_bytes": 65536},
        "exchanges": exchanges,
    }


def _read_text_independently(path):
    """Test-only reader: exact byte lengths, never marker searches."""
    stream = io.BytesIO(path.read_bytes())

    def line():
        value = stream.readline(129)
        assert value.endswith(b"\n") and len(value) <= 128
        return value

    assert line() == b"CIFERECA-CAPTURE-TEXT/1\n"
    header_size = int(line().removeprefix(b"HEADER-BYTES: ").strip())
    expected_header_hash = line().removeprefix(b"HEADER-SHA256: ").strip().decode()
    header_raw = stream.read(header_size)
    assert len(header_raw) == header_size
    assert hashlib.sha256(header_raw).hexdigest() == expected_header_hash
    assert stream.read(1) == b"\n"
    header = json.loads(header_raw.decode("utf-8", errors="strict"))
    sections = []
    for row in header["sections"]:
        section_id = row["id"]
        begin = f"-- CIFERECA SECTION BEGIN {section_id} --\n".encode()
        end = f"\n-- CIFERECA SECTION END {section_id} --\n".encode()
        assert stream.read(len(begin)) == begin
        payload = stream.read(row["bytes"])
        assert len(payload) == row["bytes"]
        assert hashlib.sha256(payload).hexdigest() == row["sha256"]
        assert stream.read(len(end)) == end
        sections.append((row, payload))
    assert stream.read(1) == b""
    return header, sections


def _rewrite_header(source, destination, mutate, payload_replacements=None):
    header, sections = _read_text_independently(source)
    replacements = payload_replacements or {}
    original = [
        (row["id"], replacements.get(index, payload))
        for index, (row, payload) in enumerate(sections)
    ]
    changed = copy.deepcopy(header)
    mutate(changed)
    raw = json.dumps(
        changed, ensure_ascii=False, sort_keys=True, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    output = (
        b"CIFERECA-CAPTURE-TEXT/1\n"
        + f"HEADER-BYTES: {len(raw)}\n".encode()
        + f"HEADER-SHA256: {hashlib.sha256(raw).hexdigest()}\n".encode()
        + raw + b"\n"
    )
    for section_id, payload in original:
        output += f"-- CIFERECA SECTION BEGIN {section_id} --\n".encode()
        output += payload
        output += f"\n-- CIFERECA SECTION END {section_id} --\n".encode()
    destination.write_bytes(output)
    return destination


class CaptureTextExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="cifereca-text-test-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def folder(self, name):
        path = self.root / name
        path.mkdir()
        return path

    def test_text_export_preserves_order_frames_and_source_correspondence(self):
        journal_raw = (
            "première\r\n-- CIFERECA SECTION BEGIN journal --\n"
            "-- CIFERECA SECTION END journal --\nfin\n"
        ).encode("utf-8")
        html = "<html><h1>Réussi PRIVATE_HTML</h1></html>"
        html_latin1 = html.encode("latin-1")
        xml_latin1 = b'<?xml version="1.0" encoding="ISO-8859-1"?><x>caf\xe9</x>'
        exchanges = [
            _entry(
                "a" * 32, b'{"private":true}\r\n',
                [["content-type", "application/json"]],
                request_raw="requête\r\n-- CIFERECA SECTION END fake --\n".encode(),
                request_headers=[["content-type", "text/plain; charset=utf-8"]],
            ),
            _entry(
                "b" * 32, gzip.compress(html_latin1),
                [["content-type", "text/html; charset=ISO-8859-1"],
                 ["content-encoding", "gzip"]],
            ),
            _entry(
                "c" * 32, xml_latin1,
                [["content-type", "application/xml; charset=ISO-8859-1"]],
            ),
            _entry(
                "d" * 32, "neige ❄\r\n".encode("utf-16"),
                [["content-type", "text/plain"]],
            ),
            _entry(
                "e" * 32, b"\x89PNG\r\n\x1a\nSYNTHETIC",
                [["content-type", "image/png"]], classification="binary",
            ),
            _entry(
                "f" * 32, b"partial", [["content-type", "text/plain"]],
                state="quota",
            ),
            _entry(
                "0" * 32, b"\xff\xfe",
                [["content-type", "text/plain; charset=utf-8"]],
            ),
            _entry(
                "1" * 32, b"unknown-br", [
                    ["content-type", "text/plain"], ["content-encoding", "br"],
                ],
            ),
            _entry(
                "2" * 32, b"", [["content-type", "image/png"]],
                state="binary_excluded", classification="binary", observed=99,
            ),
            _entry("3" * 32),
        ]
        trace = _http(exchanges, omitted=2)
        original_compressed = bytes(trace["exchanges"][1]["response_body"]["data"])
        folder = self.folder("complex")
        result = text.export_capture_session_text(
            folder, journal=_journal(journal_raw), http_snapshot=trace,
            app_exit_code=0, build_identity={"status": "unavailable"},
        )
        self.assertEqual(result.suffix, ".txt")
        self.assertEqual(list(folder.glob("*.zip")), [])
        self.assertEqual(list(folder.glob("*.txt")), [result])
        self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o600)
        self.assertEqual(text.validate_capture_text(result)["status"], "valid")
        self.assertEqual(bytes(trace["exchanges"][1]["response_body"]["data"]), original_compressed)

        header, sections = _read_text_independently(result)
        self.assertEqual(header["format"], "cifereca-capture-text/1")
        self.assertEqual(header["source_format"], "cifereca-capture-session/1")
        self.assertEqual(header["capture_coverage"], "partial")
        self.assertEqual(header["text_coverage"], "partial")
        self.assertEqual(header["counts"]["source_http_exchanges"], len(exchanges))
        self.assertEqual(header["counts"]["http_omitted_exchanges"], 2)
        self.assertGreater(header["counts"]["empty_bodies"], 0)
        reasons = {row["reason"] for row in header["omissions"]}
        self.assertEqual(reasons, {
            "binary_content", "body_incomplete", "charset_decode_failed",
            "encoding_unavailable", "binary_excluded",
        })
        ids = [row["id"] for row, _payload in sections]
        self.assertEqual(ids[:3], ["readme", "journal", "http-index"])
        self.assertEqual(len(ids), len(set(ids)))
        kinds = [row["kind"] for row, _payload in sections]
        self.assertEqual(kinds[-1], "html_projection")
        self.assertNotIn("html_projection", kinds[3:-1])
        payloads = {row["id"]: payload for row, payload in sections}
        self.assertEqual(payloads["journal"], journal_raw)
        self.assertIn(b"-- CIFERECA SECTION BEGIN journal --", payloads["journal"])
        self.assertEqual(payloads[f"http-{'a' * 32}-response"], b'{"private":true}\r\n')
        self.assertIn(b"\r\n-- CIFERECA SECTION END fake --\n", payloads[f"http-{'a' * 32}-request"])
        expected_html = html_latin1.decode("latin-1").encode("utf-8")
        self.assertEqual(payloads[f"http-{'b' * 32}-response"], expected_html)
        self.assertEqual(payloads[f"html-{'b' * 32}"], expected_html)
        body_row = next(row for row, _ in sections if row["id"] == f"http-{'b' * 32}-response")
        self.assertEqual(body_row["representation"], "content_and_charset_decoded")
        self.assertEqual(body_row["source_charset"], "iso8859-1")
        self.assertEqual(body_row["exported_charset"], "utf-8")
        self.assertEqual(body_row["source_sha256"], hashlib.sha256(original_compressed).hexdigest())
        html_row = next(row for row, _ in sections if row["id"] == f"html-{'b' * 32}")
        self.assertEqual(html_row["transport_sha256"], body_row["source_sha256"])
        self.assertEqual(
            payloads[f"http-{'c' * 32}-response"],
            xml_latin1.decode("latin-1").encode("utf-8"),
        )
        self.assertIn("neige ❄\r\n", payloads[f"http-{'d' * 32}-response"].decode("utf-8"))
        utf16_row = next(row for row, _ in sections if row["id"] == f"http-{'d' * 32}-response")
        self.assertEqual(utf16_row["charset_source"], "bom")

    def test_capture_coverage_and_text_coverage_are_distinct(self):
        json_folder = self.folder("source-partial")
        result = text.export_capture_session_text(
            json_folder, journal=_journal(),
            http_snapshot=_http([_entry(
                "a" * 32, b'{"ok":true}', [["content-type", "application/json"]],
            )]), app_exit_code=0, trace_active_at_finish=False,
        )
        header, _sections = _read_text_independently(result)
        self.assertEqual(header["capture_coverage"], "partial")
        self.assertEqual(header["http_coverage"], "partial")
        self.assertEqual(header["text_coverage"], "complete")
        self.assertEqual(header["omissions"], [])

        binary_folder = self.folder("text-partial")
        result = text.export_capture_session_text(
            binary_folder, journal=_journal(),
            http_snapshot=_http([_entry(
                "b" * 32, b"\x89PNG\r\n\x1a\n", [["content-type", "image/png"]],
                classification="binary",
            )]), app_exit_code=0,
        )
        header, _sections = _read_text_independently(result)
        self.assertEqual(header["capture_coverage"], "instrumented_only")
        self.assertEqual(header["text_coverage"], "partial")
        self.assertEqual(header["omissions"][0]["reason"], "binary_content")

    def test_unread_empty_request_without_declared_body_is_text_complete(self):
        for index, headers in enumerate(([], [["content-length", "0"]])):
            with self.subTest(headers=headers):
                entry = _entry(
                    "a" * 32, b'{"ok":true}',
                    [["content-type", "application/json"]],
                    request_headers=headers,
                )
                entry["request"]["method"] = "GET"
                entry["request_body"]["state"] = "not_read"
                result = text.export_capture_session_text(
                    self.folder(f"unread-empty-{index}"), journal=_journal(),
                    http_snapshot=_http([entry]), app_exit_code=0,
                )
                header, _sections = _read_text_independently(result)
                self.assertEqual(header["capture_coverage"], "partial")
                self.assertEqual(header["http_coverage"], "partial")
                self.assertEqual(header["text_coverage"], "complete")
                self.assertEqual(header["omissions"], [])
                self.assertEqual(header["counts"]["empty_bodies"], 1)
                self.assertEqual(text.validate_capture_text(result)["status"], "valid")

    def test_unread_empty_body_remains_omitted_when_ambiguous(self):
        cases = (
            ("length", "request", [["content-length", "1"]]),
            ("transfer", "request", [["transfer-encoding", "chunked"]]),
            ("invalid-length", "request", [["content-length", "unknown"]]),
            ("huge-length", "request", [["content-length", "9" * 5000]]),
            ("response", "response", []),
        )
        for name, side, headers in cases:
            with self.subTest(case=name):
                entry = _entry(
                    "a" * 32,
                    b"" if side == "response" else b'{"ok":true}',
                    [["content-type", "application/json"]],
                    request_headers=headers,
                )
                entry[side + "_body"]["state"] = "not_read"
                result = text.export_capture_session_text(
                    self.folder("unread-ambiguous-" + name), journal=_journal(),
                    http_snapshot=_http([entry]), app_exit_code=0,
                )
                header, _sections = _read_text_independently(result)
                self.assertEqual(header["text_coverage"], "partial")
                self.assertEqual(len(header["omissions"]), 1)
                self.assertEqual(header["omissions"][0]["reason"], "body_incomplete")
                self.assertEqual(header["omissions"][0]["side"], side)
                self.assertEqual(text.validate_capture_text(result)["status"], "valid")

    def test_gzip_trailing_bytes_and_decoded_budget_are_closed_omissions(self):
        trailing_folder = self.folder("trailing")
        result = text.export_capture_session_text(
            trailing_folder, journal=_journal(),
            http_snapshot=_http([_entry(
                "a" * 32, gzip.compress(b"complete") + b"trailing", [
                    ["content-type", "text/plain"], ["content-encoding", "gzip"],
                ],
            )]), app_exit_code=0,
        )
        header, sections = _read_text_independently(result)
        self.assertEqual(header["omissions"][0]["reason"], "encoding_invalid")
        self.assertFalse(any(row["kind"] == "http_body" for row, _ in sections))
        self.assertEqual(text.validate_capture_text(result)["status"], "valid")

        bomb_folder = self.folder("bomb")
        with mock.patch.object(text, "_MAX_DECODED_BODY_BYTES", 16):
            result = text.export_capture_session_text(
                bomb_folder, journal=_journal(),
                http_snapshot=_http([_entry(
                    "b" * 32, gzip.compress(b"x" * 100), [
                        ["content-type", "text/plain"], ["content-encoding", "gzip"],
                    ],
                )]), app_exit_code=0,
            )
            header, _sections = _read_text_independently(result)
            self.assertEqual(header["omissions"][0]["reason"], "decoded_body_too_large")
            self.assertEqual(text.validate_capture_text(result)["status"], "valid")

    def test_identity_body_over_decoded_budget_is_omitted_before_projection(self):
        folder = self.folder("identity-budget")
        with mock.patch.object(text, "_MAX_DECODED_BODY_BYTES", 16):
            result = text.export_capture_session_text(
                folder, journal=_journal(),
                http_snapshot=_http([_entry(
                    "a" * 32, b"x" * 100, [["content-type", "text/plain"]],
                )]), app_exit_code=0,
            )
        header, sections = _read_text_independently(result)
        self.assertEqual(header["omissions"][0]["reason"], "decoded_body_too_large")
        self.assertFalse(any(row["kind"] == "http_body" for row, _ in sections))
        self.assertEqual(text.validate_capture_text(result)["status"], "valid")

    def test_total_budget_stops_planning_before_later_exchanges(self):
        folder = self.folder("early-total-budget")
        trace = _http([
            _entry(f"{index:032x}", b"x" * 3000, [["content-type", "text/plain"]])
            for index in range(3)
        ])
        with mock.patch.object(text, "_MAX_TEXT_BYTES", 8192), \
                mock.patch.object(text, "_plan_body", wraps=text._plan_body) as plan_body:
            with self.assertRaises(ValueError) as caught:
                text.export_capture_session_text(
                    folder, journal=_journal(), http_snapshot=trace, app_exit_code=0,
                )
        self.assertEqual(str(caught.exception), "capture_text_size_limit")
        self.assertLess(plan_body.call_count, 6)
        self.assertEqual(list(folder.iterdir()), [])

    def test_invalid_required_utf8_and_budgets_leave_no_file(self):
        cases = ("invalid-journal", "total-budget", "header-budget")
        for case in cases:
            with self.subTest(case=case):
                folder = self.folder(case)
                journal = _journal(b"\xff" if case == "invalid-journal" else b"synthetic\n")
                with mock.patch.object(text, "_MAX_TEXT_BYTES", 64 if case == "total-budget" else text._MAX_TEXT_BYTES), \
                        mock.patch.object(text, "_MAX_HEADER_BYTES", 32 if case == "header-budget" else text._MAX_HEADER_BYTES):
                    with self.assertRaises(ValueError) as caught:
                        text.export_capture_session_text(
                            folder, journal=journal, http_snapshot=_http([]), app_exit_code=0,
                        )
                expected = {
                    "invalid-journal": "capture_text_required_member_invalid",
                    "total-budget": "capture_text_size_limit",
                    "header-budget": "capture_text_header_limit",
                }[case]
                self.assertEqual(str(caught.exception), expected)
                self.assertEqual(list(folder.iterdir()), [])

    def test_write_failure_existing_destination_and_symlink_are_safe(self):
        failure_folder = self.folder("write-failure")
        def fail_after_write(stream, *args):
            stream.write(b"partial synthetic")
            raise OSError("synthetic write failure")
        with mock.patch.object(text, "_write_text", side_effect=fail_after_write):
            with self.assertRaises(OSError):
                text.export_capture_session_text(
                    failure_folder, journal=_journal(), http_snapshot=_http([]), app_exit_code=0,
                )
        self.assertEqual(list(failure_folder.iterdir()), [])

        existing_folder = self.folder("existing")
        destination = existing_folder / "existing.txt"
        destination.write_bytes(b"keep")
        with mock.patch.object(text, "_text_destination", return_value=destination):
            with self.assertRaises(FileExistsError) as caught:
                text.export_capture_session_text(
                    existing_folder, journal=_journal(), http_snapshot=_http([]), app_exit_code=0,
                )
        self.assertEqual(str(caught.exception), "capture_destination_exists")
        self.assertEqual(destination.read_bytes(), b"keep")
        self.assertEqual(list(existing_folder.iterdir()), [destination])

        actual = self.folder("actual")
        alias = self.root / "alias"
        alias.symlink_to(actual, target_is_directory=True)
        with self.assertRaises(ValueError) as caught:
            text.export_capture_session_text(
                alias, journal=_journal(), http_snapshot=_http([]), app_exit_code=0,
            )
        self.assertEqual(str(caught.exception), "capture_directory_unavailable")
        self.assertEqual(list(actual.iterdir()), [])

    def test_validator_rejects_tampering_with_closed_errors(self):
        folder = self.folder("validator")
        result = text.export_capture_session_text(
            folder, journal=_journal(b"PRIVATE_SENTINEL\n"),
            http_snapshot=_http([_entry(
                "a" * 32, b"\x89PNG\r\n\x1a\n", [["content-type", "image/png"]],
                classification="binary",
            )]), app_exit_code=0,
        )
        mutations = (
            lambda header: header.update(format="unknown"),
            lambda header: header["sections"][1].update(id="readme"),
            lambda header: header["sections"][0].update(bytes=header["sections"][0]["bytes"] + 1),
            lambda header: header["sections"][0].update(sha256="0" * 64),
            lambda header: header.update(text_coverage="complete"),
            lambda header: header["omissions"].append(copy.deepcopy(header["omissions"][0])),
            lambda header: header["omissions"][0].update(reason="unknown"),
            lambda header: (
                header["omissions"][0].update(coverage_impact=False),
                header.update(text_coverage="complete"),
            ),
            lambda header: header["counts"].update(sections=99),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(mutation=index):
                changed = _rewrite_header(result, folder / f"changed-{index}.txt", mutate)
                with self.assertRaises(ValueError) as caught:
                    text.validate_capture_text(changed)
                self.assertIn(str(caught.exception), ("capture_text_invalid", "capture_text_size_limit"))
                self.assertNotIn("PRIVATE_SENTINEL", str(caught.exception))

        payload = result.read_bytes().replace(b"PRIVATE_SENTINEL", b"PRIVATE_TAMPERED")
        changed = folder / "payload.txt"
        changed.write_bytes(payload)
        with self.assertRaises(ValueError) as caught:
            text.validate_capture_text(changed)
        self.assertEqual(str(caught.exception), "capture_text_invalid")

        invalid_utf8 = b"\xff"
        def invalidate_utf8(header):
            header["sections"][1].update(
                bytes=len(invalid_utf8),
                sha256=hashlib.sha256(invalid_utf8).hexdigest(),
            )
        changed = _rewrite_header(
            result, folder / "invalid-utf8.txt", invalidate_utf8,
            payload_replacements={1: invalid_utf8},
        )
        with self.assertRaises(ValueError) as caught:
            text.validate_capture_text(changed)
        self.assertEqual(str(caught.exception), "capture_text_invalid")

        trailing = folder / "trailing.txt"
        trailing.write_bytes(result.read_bytes() + b"extra")
        with self.assertRaises(ValueError) as caught:
            text.validate_capture_text(trailing)
        self.assertEqual(str(caught.exception), "capture_text_invalid")
        alias = folder / "alias.txt"
        alias.symlink_to(result)
        with self.assertRaises(ValueError) as caught:
            text.validate_capture_text(alias)
        self.assertEqual(str(caught.exception), "capture_text_invalid")
        with mock.patch.object(Path, "open", side_effect=OSError("PRIVATE-PATH")):
            with self.assertRaises(ValueError) as caught:
                text.validate_capture_text(result)
        self.assertEqual(str(caught.exception), "capture_text_invalid")
        self.assertNotIn("PRIVATE-PATH", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)
        with mock.patch.object(text, "_MAX_TEXT_BYTES", 10):
            with self.assertRaises(ValueError) as caught:
                text.validate_capture_text(result)
        self.assertEqual(str(caught.exception), "capture_text_size_limit")

    def test_zip_wrapper_and_default_remain_valid(self):
        folder = self.folder("zip")
        result = session.export_capture_session(
            folder, journal=_journal(), http_snapshot=_http([]), app_exit_code=0,
        )
        self.assertEqual(result.suffix, ".zip")
        self.assertEqual(list(folder.glob("*.txt")), [])
        self.assertEqual(session.validate_capture_session(result)["status"], "valid")
        with zipfile.ZipFile(result) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["format"], "cifereca-capture-session/1")
            self.assertEqual(archive.read("logs/journal.jsonl"), _journal()["raw"])


class CaptureTextCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="cifereca-text-cli-")
        self.root = Path(self.temporary.name)
        self.logger = logging.getLogger("cifereca")
        self.legacy = logging.getLogger("cifereca_numilog")
        self.saved = (
            self.logger.handlers[:], self.logger.level, self.logger.propagate,
            self.legacy.handlers[:], self.legacy.level, self.legacy.propagate,
        )
        for logger in (self.logger, self.legacy):
            for handler in logger.handlers[:]:
                logger.removeHandler(handler)
        self.logger.addHandler(logging.NullHandler())
        self.logger.propagate = False
        self.legacy.propagate = False

    def tearDown(self):
        for logger in (self.logger, self.legacy):
            for handler in logger.handlers[:]:
                logger.removeHandler(handler)
                handler.close()
        (self.logger.handlers, self.logger.level, self.logger.propagate,
         self.legacy.handlers, self.legacy.level, self.legacy.propagate) = self.saved
        self.temporary.cleanup()

    def run_capture(self, arguments):
        calls = []
        def fake_app(*, capture_mode=False):
            calls.append((capture_mode, sys.argv[:]))
            self.logger.error("PRIVATE_SYNTHETIC_STARTUP")
            self.logger.error("PRIVATE_SYNTHETIC_SHUTDOWN")
            return 0
        def fake_configure(*, verbose=False):
            self.logger.setLevel(logging.DEBUG)
            return self.logger
        snapshot = _http([])
        status = {
            "session_ref": "h" * 32, "exchanges": 0,
            "used_bytes": 0, "omitted_exchanges": 0,
        }
        stderr = io.StringIO()
        with mock.patch.object(sys, "argv", ["cifereca", *arguments]), \
                mock.patch.object(app, "_run_application", side_effect=fake_app), \
                mock.patch.object(app, "build_identity", return_value={"status": "unavailable"}), \
                mock.patch.object(app, "configure_logging", side_effect=fake_configure), \
                mock.patch.object(HTTP_TRACE, "snapshot", return_value=snapshot), \
                mock.patch.object(HTTP_TRACE, "status", return_value=status), \
                redirect_stderr(stderr):
            rc = app.main()
        return rc, calls, stderr.getvalue()

    def test_txt_cli_separate_and_equals_forms(self):
        for name, format_args in (
            ("separate", ["--capture-format", "txt"]),
            ("equals", ["--capture-format=txt"]),
        ):
            with self.subTest(form=name):
                folder = self.root / name
                folder.mkdir()
                rc, calls, errors = self.run_capture([
                    "--capture", *format_args, "--capture-dir", str(folder), "--no-plugins",
                ])
                self.assertEqual(rc, 0, errors)
                self.assertEqual(calls, [(True, ["cifereca", "--no-plugins"])])
                files = list(folder.glob("*.txt"))
                self.assertEqual(len(files), 1)
                self.assertEqual(list(folder.glob("*.zip")), [])
                self.assertEqual(text.validate_capture_text(files[0])["status"], "valid")
                self.assertIn("capture_txt:", errors)
                self.assertNotIn("PRIVATE_SYNTHETIC", errors)

    def test_default_cli_still_creates_zip(self):
        folder = self.root / "default"
        folder.mkdir()
        rc, calls, errors = self.run_capture([
            "--capture", "--capture-dir", str(folder), "--no-plugins",
        ])
        self.assertEqual(rc, 0, errors)
        self.assertEqual(calls, [(True, ["cifereca", "--no-plugins"])])
        archives = list(folder.glob("*.zip"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(list(folder.glob("*.txt")), [])
        self.assertEqual(session.validate_capture_session(archives[0])["status"], "valid")
        self.assertIn("capture_zip:", errors)

    def test_txt_budget_error_is_closed_and_recommends_zip(self):
        folder = self.root / "budget"
        folder.mkdir()
        with mock.patch.object(text, "_MAX_TEXT_BYTES", 64):
            rc, calls, errors = self.run_capture([
                "--capture", "--capture-format", "txt",
                "--capture-dir", str(folder), "--no-plugins",
            ])
        self.assertEqual(rc, 2)
        self.assertEqual(calls, [(True, ["cifereca", "--no-plugins"])])
        self.assertIn("capture_text_size_limit", errors)
        self.assertIn("capture_text_zip_recommended", errors)
        self.assertNotIn("PRIVATE_SYNTHETIC", errors)
        self.assertEqual(list(folder.iterdir()), [])

    def test_invalid_format_options_are_closed_and_do_not_open_gui(self):
        cases = (
            (["--capture", "--capture-format"], "capture_format_required"),
            (["--capture", "--capture-format="], "capture_format_invalid"),
            (["--capture", "--capture-format", "log"], "capture_format_invalid"),
            (["--capture", "--capture-format", "txt", "--capture-format=zip"],
             "capture_format_duplicate"),
            (["--capture-format", "txt"], "capture_format_requires_capture"),
        )
        for arguments, code in cases:
            with self.subTest(code=code, arguments=arguments):
                errors = io.StringIO()
                with mock.patch.object(sys, "argv", ["cifereca", *arguments]), \
                        mock.patch.object(app, "_run_application") as gui, \
                        redirect_stderr(errors):
                    self.assertEqual(app.main(), 2)
                gui.assert_not_called()
                self.assertIn(code, errors.getvalue())

    def test_help_exposes_format_without_gtk(self):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["cifereca", "--help"]), redirect_stdout(output):
            self.assertEqual(app.main(), 0)
        self.assertIn("--capture-format", output.getvalue())
        self.assertIn("zip ou txt", output.getvalue())


if __name__ == "__main__":
    unittest.main()
