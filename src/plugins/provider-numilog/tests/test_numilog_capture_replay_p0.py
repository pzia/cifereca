"""#7163: replay a known capture ZIP offline, without leaking recorded content."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import gzip
import json

import pytest

from cifereca_numilog_capture_replay import analyse_capture

ROOT = Path(__file__).parent
HTML = (ROOT / "fixtures/observed_search-loup-0.html").read_bytes()
URL = ("https://www.numilog.com/Pages/Recherche/ResultatRecherche.aspx"
       "?mode=brSimple&query=loup")


def _entry(letter, data, *, offset=0, duration=100, coding="identity",
           status=200, cookies=False, producer="provider.numilog.public", url=URL):
    ref = letter * 32
    headers = [["Accept", "text/html"], ["Accept-Language", "fr-FR,fr;q=0.9"]]
    if cookies:
        headers.append(["Cookie", "PRIVATE_SENTINEL"])
    started = datetime(2026, 11, 20, 21, 34, tzinfo=timezone.utc)
    started += timedelta(milliseconds=offset)
    return {
        "exchange_ref": ref, "started_at": started.isoformat(),
        "duration_ms": duration,
        "request": {"method": "GET", "url": url, "producer": producer,
                    "headers": headers},
        "request_body": {"state": "complete", "stored_bytes": 0},
        "response": {"status_code": status, "headers": [
            ["Content-Type", "text/html; charset=utf-8"],
            ["Content-Encoding", coding],
        ]},
        "response_body": {
            "state": "complete", "representation": "transport_bytes",
            "blob": f"http/bodies/{ref}-response.bin",
            "stored_bytes": len(data), "sha256": sha256(data).hexdigest(),
        },
        "_raw": data,
    }


def _archive(path, entries):
    records = []
    with ZipFile(path, "w") as zipfile:
        for entry in entries:
            row = {k: v for k, v in entry.items() if k != "_raw"}
            records.append(row)
            zipfile.writestr(
                row["response_body"]["blob"], entry["_raw"])
        zipfile.writestr("http/index.json", json.dumps({
            "schema": "cifereca.http-trace/1", "exchanges": records,
        }))
    return path


def test_20_november_shape_reports_replay_and_exact_get_overlap_without_secrets(tmp_path):
    entries = [
        _entry("a", HTML, offset=0, duration=100),
        _entry("b", b"<form>PRIVATE_HTML</form>", offset=10, duration=90),
        _entry("c", gzip.compress(HTML), offset=20, duration=80, coding="gzip"),
        _entry("d", b"not found", offset=500, duration=20, status=404),
        _entry("e", HTML, offset=30, duration=90, cookies=True),
    ]
    result = analyse_capture(_archive(tmp_path / "private.zip", entries))
    assert result["status"] == "reviewed"
    assert result["counts"]["exchanges"] == 5
    assert result["counts"]["unqualified"] == 1
    assert result["counts"]["eligible_public_get"] == 4
    assert result["counts"]["distinct_exact_public_get"] == 1
    assert result["counts"]["repeated_exact_public_get_observed"] == 3
    assert result["counts"]["overlapping_exact_public_get_observed"] == 2
    assert result["counts"]["parser_qualified"] == 2
    assert result["reasons"]["http_non_200"] == 1
    assert result["reasons"]["layout:unknown_search_layout"] == 1
    public = json.dumps(result)
    assert "PRIVATE" not in public and "loup" not in public
    assert "numilog.com" not in public and str(tmp_path) not in public


def test_invalid_digest_is_refused_without_body_or_link(tmp_path):
    bad = _entry("a", HTML)
    bad["response_body"]["sha256"] = "0" * 64
    result = analyse_capture(_archive(tmp_path / "wrong.zip", [bad]))
    assert result["reasons"] == {"body_digest_mismatch": 1}
    assert result["counts"].get("parser_qualified", 0) == 0


def test_brotli_transport_bytes_are_replayed_only_with_decoder(tmp_path):
    brotli = pytest.importorskip("brotli")
    data = brotli.compress(HTML)
    entry = _entry("a", data, coding="br")
    result = analyse_capture(_archive(tmp_path / "brotli.zip", [entry]))
    assert result["counts"]["parser_qualified"] == 1
    assert result["reasons"] == {}


def test_bad_archive_has_closed_error(tmp_path):
    path = tmp_path / "unreadable.zip"
    path.write_bytes(b"PRIVATE_ARCHIVE_CONTENT")
    assert analyse_capture(path) == {"status": "invalid_capture"}


def test_advanced_readable_layout_is_replayed_but_never_counted_as_coalescible(tmp_path):
    # An Ra GET is eligible for offline parsing, but our installed shared
    # public transport deliberately accepts brSimple only. The diagnostic
    # must not promise to coalesce an unsupported advanced request.
    advanced = ("https://www.numilog.com/Pages/Recherche/ResultatRecherche.aspx"
                "?mode=Ra&RATitle=loup")
    entries = [
        _entry("a", HTML, url=URL, offset=0),
        _entry("b", HTML, url=advanced, offset=10),
        _entry("c", HTML, url=advanced, offset=20),
    ]
    result = analyse_capture(_archive(tmp_path / "advanced.zip", entries))
    assert result["status"] == "reviewed"
    assert result["counts"]["exchanges"] == 3
    assert result["counts"]["eligible_public_get"] == 1
    assert result["counts"]["advanced_get_not_coalescible"] == 2
    assert result["counts"]["distinct_exact_public_get"] == 1
    assert result["counts"]["repeated_exact_public_get_observed"] == 0
    assert result["counts"]["overlapping_exact_public_get_observed"] == 0
    assert sum(result["reasons"].values()) + result["counts"]["parser_qualified"] == 3
    output = json.dumps(result)
    assert "RATitle" not in output and "numilog.com" not in output


def test_duplicate_capture_index_or_body_is_never_accepted_as_a_receipt(tmp_path):
    import warnings
    for member in ("http/index.json", "http/bodies/" + "a" * 32 + "-response.bin"):
        archive = _archive(tmp_path / ("duplicate-index.zip" if member.endswith(".json")
                                      else "duplicate-body.zip"), [
            _entry("a", HTML),
        ])
        # ZIP permits ambiguous duplicate members; getinfo would otherwise
        # select the last content and emit a superficially valid verdict.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with ZipFile(archive, "a") as zipfile:
                zipfile.writestr(member, b"AMBIGUOUS_PRIVATE_BODY")
        assert analyse_capture(archive) == {"status": "invalid_capture"}


@pytest.mark.parametrize("private_header", [
    "X-API-Key", "X-Access-Key", "X-Session-ID", "X-Auth-Context",
    "X-Secret-Key", "X-Credential", "X-Signature", "X-SSO-Ticket",
    "X-User-Key", "X-OAuth-Assertion", "X-CSRF-Token", "X-XSRF-Token",
    "X-Request-Nonce",
])
def test_private_header_alias_is_not_qualified_as_anonymous_get(tmp_path, private_header):
    entry = _entry("a", HTML)
    entry["request"]["headers"].append([private_header, "PRIVATE_SENTINEL"])
    report = analyse_capture(_archive(tmp_path / "private-header.zip", [entry]))
    assert report["status"] == "reviewed"
    assert report["counts"]["unqualified"] == 1
    assert report["counts"].get("eligible_public_get", 0) == 0
    assert report["counts"].get("parser_qualified", 0) == 0
    output = json.dumps(report)
    assert "PRIVATE_SENTINEL" not in output and "numilog.com" not in output


def test_two_safe_public_gets_with_distinct_headers_are_not_coalescible(tmp_path):
    first = _entry("a", HTML, offset=0)
    second = _entry("b", HTML, offset=1)
    first["request"]["headers"].append(["X-Trace-Id", "probe-a"])
    second["request"]["headers"].append(["X-Trace-Id", "probe-b"])
    report = analyse_capture(_archive(tmp_path / "different-headers.zip", [first, second]))
    assert report["counts"]["eligible_public_get"] == 2
    assert report["counts"]["distinct_exact_public_get"] == 2
    assert report["counts"]["repeated_exact_public_get_observed"] == 0
    assert report["counts"]["overlapping_exact_public_get_observed"] == 0
    assert report["counts"]["parser_qualified"] == 2


def test_decoded_capture_body_is_not_classified_as_a_failed_transport_decode(tmp_path):
    entry = _entry("a", HTML, coding="br")
    entry["response_body"]["representation"] = "decoded_bytes"
    report = analyse_capture(_archive(tmp_path / "decoded-body.zip", [entry]))
    assert report["status"] == "reviewed"
    assert report["counts"]["eligible_public_get"] == 1
    assert report["reasons"] == {"body_representation_unverified": 1}
    assert report["counts"].get("parser_qualified", 0) == 0


def test_oversized_zip_member_inventory_is_rejected_before_replay(tmp_path):
    # One valid trace plus many inert members must not induce an unbounded
    # member-name scan or silently qualify the otherwise valid book.
    path = _archive(tmp_path / "too-many-members.zip", [_entry("a", HTML)])
    with ZipFile(path, "a") as archive:
        for index in range(2001):
            archive.writestr(f"extra/{index:04d}", b"")
    assert analyse_capture(path) == {"status": "invalid_capture"}


@pytest.mark.parametrize("header", ["Content-Encoding", "Content-Type", "X-Trace-Id"])
def test_ambiguous_duplicate_response_headers_cannot_qualify_html(tmp_path, header):
    entry = _entry("a", HTML)
    if header == "X-Trace-Id":
        entry["response"]["headers"].append([header, "first"])
    entry["response"]["headers"].append([header.swapcase(), "private-conflict"])
    report = analyse_capture(_archive(tmp_path / "ambiguous-response.zip", [entry]))
    assert report["status"] == "reviewed"
    assert report["reasons"] == {"invalid_receipt": 1}
    assert report["counts"].get("parser_qualified", 0) == 0


def test_ambiguous_duplicate_request_headers_cannot_count_public_get(tmp_path):
    entry = _entry("a", HTML)
    entry["request"]["headers"].append(["accept", "private-conflict"])
    report = analyse_capture(_archive(tmp_path / "ambiguous-request.zip", [entry]))
    assert report["status"] == "reviewed"
    assert report["counts"]["unqualified"] == 1
    assert report["counts"].get("eligible_public_get", 0) == 0


def test_invalid_brotli_bytes_are_counted_as_transport_refusal(tmp_path):
    pytest.importorskip("brotli")
    entry = _entry("a", b"not-a-brotli-response", coding="br")
    result = analyse_capture(_archive(tmp_path / "invalid-brotli.zip", [entry]))
    assert result["status"] == "reviewed"
    assert result["counts"]["eligible_public_get"] == 1
    assert result["reasons"] == {"encoding_unavailable_or_invalid": 1}
    assert result["counts"].get("parser_qualified", 0) == 0


@pytest.mark.parametrize("place,header", [
    ("request", ["X-User-Identity\u200b", "private"]),
    ("request", ["X-Other Bad", "private"]),
    ("request", ["X-Test", "PRIVATE\r\nAuthorization: bearer"]),
    ("response", ["X-Other\nHeader", "private"]),
    ("response", ["X-Test", "bad\x00byte"]),
])
def test_invalid_http_header_fields_are_not_qualified_as_public_capture(
    tmp_path, place, header,
):
    entry = _entry("a", HTML)
    entry[place]["headers"].append(header)
    result = analyse_capture(_archive(tmp_path / "invalid-headers.zip", [entry]))
    assert result["status"] == "reviewed"
    assert result["counts"].get("parser_qualified", 0) == 0
    if place == "request":
        assert result["counts"]["unqualified"] == 1
        assert result["counts"].get("eligible_public_get", 0) == 0
    else:
        assert result["reasons"] == {"invalid_receipt": 1}


def test_replay_accepts_normal_ascii_header_tokens(tmp_path):
    entry = _entry("a", HTML)
    entry["request"]["headers"].append(["X-Trace_ID", "trace-safe"])
    result = analyse_capture(_archive(tmp_path / "valid-headers.zip", [entry]))
    assert result["counts"]["parser_qualified"] == 1


def test_encrypted_or_unreadable_zip_member_returns_closed_status(tmp_path, monkeypatch):
    # zipfile raises RuntimeError when a member is encrypted and no password
    # is supplied. A private capture must not leak this exception or a path.
    archive = _archive(tmp_path / "private-encrypted.zip", [_entry("a", HTML)])
    original_read = ZipFile.read

    def encrypted_member(self, name, *args, **kwargs):
        if getattr(name, "filename", name) == "http/index.json":
            raise RuntimeError("File is encrypted, password required: PRIVATE_SENTINEL")
        return original_read(self, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "read", encrypted_member)
    assert analyse_capture(archive) == {"status": "invalid_capture"}


@pytest.mark.parametrize("state", ["binary_excluded", "body_type_unknown"])
def test_omitted_request_is_not_proof_of_empty_public_get(tmp_path, state):
    entry = _entry("a", HTML)
    entry["request_body"] = {"state": state, "stored_bytes": 0, "observed_bytes": 42}
    report = analyse_capture(_archive(tmp_path / "omitted.zip", [entry]))
    assert report["status"] == "reviewed"
    assert report["counts"]["unqualified"] == 1
    assert report["counts"].get("eligible_public_get", 0) == 0
    assert report["counts"].get("parser_qualified", 0) == 0


def test_common_vault_targeted_archive_uses_existing_parser(tmp_path, monkeypatch):
    import httpx
    from cifereca import http_trace
    from cifereca.diagnostic_task_context import diagnostic_task_scope, diagnostic_task_reference
    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    trace = http_trace.HTTPTraceCapture()
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        exchange = trace.begin(httpx.Request("GET", URL), "provider.numilog.public")
        exchange.finish_body("request", "complete")
        exchange.response(httpx.Response(200, headers={"content-type": "text/html"}))
        exchange.observe("response", HTML)
        exchange.finish_body("response", "complete")
        exchange.terminal("complete")
    snapshot = trace.snapshot()
    snapshot["session_ref"] = ref
    path = tmp_path / "targeted.zip"
    path.write_bytes(http_trace.build_http_trace_zip(snapshot))
    result = analyse_capture(path)
    assert result["status"] == "reviewed"
    assert result["counts"]["parser_qualified"] == 1
    assert result["reasons"] == {}
    snapshot = trace.snapshot()
    snapshot["session_ref"] = "wrong-operation"
    path.write_bytes(http_trace.build_http_trace_zip(snapshot))
    assert analyse_capture(path) == {"status": "invalid_capture"}


def _combined_capture(tmp_path, count):
    from cifereca.core.capture_session_export import export_capture_session
    entries = []
    for index in range(count):
        raw = HTML if index == 0 else b"<html>synthetic</html>"
        row = _entry("a", raw, producer="provider.numilog.public" if index == 0 else "synthetic")
        row["exchange_ref"] = f"{index:032x}"
        row.pop("_raw")
        row["request_body"] = {"state": "complete", "representation": "transport_bytes",
                               "observed_bytes": 0, "data": b""}
        row["response_body"] = {"state": "complete", "representation": "transport_bytes",
                                "observed_bytes": len(raw), "data": raw}
        row["outcome"] = "complete"
        entries.append(row)
    journal = {
        "format": "cifereca-capture-session-journal", "raw": b"synthetic\n",
        "coverage": "complete", "session_ref": "c" * 32, "process_id": 1,
        "started_at_utc": "2026-11-20T21:34:00+00:00",
        "finished_at_utc": "2026-11-20T21:35:00+00:00",
        "record_count": 1, "omitted_records": 0,
    }
    snapshot = {
        "schema": "cifereca.http-trace/1", "session_ref": "d" * 32,
        "omitted_exchanges": 0, "exchanges": entries,
    }
    return export_capture_session(tmp_path, journal=journal,
                                  http_snapshot=snapshot, app_exit_code=0)


@pytest.mark.parametrize("count", [0, 1, 666, 1000])
def test_gui_producer_archive_replays_with_canonical_member_budget(tmp_path, count):
    from cifereca.core.capture_session_export import validate_capture_session
    path = _combined_capture(tmp_path, count)
    verdict = validate_capture_session(path)
    assert verdict["status"] == "valid"
    assert verdict["members"] == 3 * count + 4
    report = analyse_capture(path)
    assert report["status"] == "reviewed"
    assert report["counts"].get("exchanges", 0) == count
    assert report["counts"].get("parser_qualified", 0) == int(count > 0)


@pytest.mark.parametrize("damage", ["body", "orphan", "traversal", "manifest", "oversize", "ambiguous"])
def test_gui_archive_invalid_does_not_fall_back_to_legacy(tmp_path, damage):
    path = _combined_capture(tmp_path, 1)
    with ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    if damage == "body":
        members["http/bodies/" + "0" * 32 + "-response.bin"] = b"changed"
    elif damage == "orphan":
        members["html/" + "b" * 32 + ".html"] = b"orphan"
    elif damage == "traversal":
        members["../private"] = b""
    elif damage == "manifest":
        del members["manifest.json"]
    elif damage == "oversize":
        for index in range(3000):
            members[f"extra/{index}"] = b""
    else:
        members["index.json"] = members["http/index.json"]
    with ZipFile(path, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    assert analyse_capture(path) == {"status": "invalid_capture"}


def test_older_core_preserves_legacy_member_limit(tmp_path, monkeypatch):
    import builtins
    small = _combined_capture(tmp_path, 1)
    large = _combined_capture(tmp_path, 666)
    original_import = builtins.__import__

    def old_core(name, *args, **kwargs):
        if name == "cifereca.plugin_api.capture_session_zip":
            raise ModuleNotFoundError("optional API absent", name=name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", old_core)
    assert analyse_capture(small)["counts"]["parser_qualified"] == 1
    assert analyse_capture(large) == {"status": "invalid_capture"}


def test_missing_brotli_decoder_is_a_closed_refusal(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "brotli", None)
    report = analyse_capture(_archive(tmp_path / "br-unavailable.zip", [
        _entry("a", b"synthetic", coding="br"),
    ]))
    assert report["status"] == "reviewed"
    assert report["reasons"] == {"encoding_unavailable_or_invalid": 1}
    assert report["counts"].get("parser_qualified", 0) == 0
