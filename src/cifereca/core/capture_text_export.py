"""P0 #8766: bounded, private, single-file UTF-8 session capture.

The TXT projection never replaces the ZIP for binary fidelity. It consumes the
same prepared session members, writes no intermediate ZIP and never uploads or
redacts raw local evidence. This module intentionally has no installed CLI.
"""
from __future__ import annotations

from dataclasses import dataclass
import codecs
from hashlib import sha256
import hmac
import json
from pathlib import Path
import re
import secrets
import zlib

from ..http_trace import _EXCLUDED_STATES
from .capture_export import _publish_private_zip
from .capture_session_export import (
    PreparedCaptureSession, _headers, prepare_capture_session,
)

_FORMAT = "cifereca-capture-text/1"
_SOURCE_FORMAT = "cifereca-capture-session/1"
_MAX_TEXT_BYTES = 128 * 1024 * 1024
_MAX_HEADER_BYTES = 8 * 1024 * 1024
_MAX_DECODED_BODY_BYTES = 8 * 1024 * 1024
_MAX_SOURCE_MANIFEST_BYTES = 512 * 1024
_MAX_EXCHANGES = 1_000
_MAX_SECTIONS = 3 * _MAX_EXCHANGES + 3
_MAX_OMISSIONS = 3 * _MAX_EXCHANGES
_PREFIX = b"CIFERECA-CAPTURE-TEXT/1\n"
_REF = re.compile(r"[0-9a-f]{32}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SECTION_ID = re.compile(r"[a-z0-9-]{1,80}\Z")
_HEADER_BYTES = re.compile(br"HEADER-BYTES: ([0-9]{1,8})\n\Z")
_HEADER_SHA256 = re.compile(br"HEADER-SHA256: ([0-9a-f]{64})\n\Z")
_TEXT_APPLICATIONS = frozenset((
    "application/json", "application/xml", "application/javascript",
    "application/x-javascript", "application/x-www-form-urlencoded",
    "application/graphql", "application/yaml", "application/x-yaml",
    "application/toml", "application/sql",
))
_BINARY_APPLICATIONS = frozenset((
    "application/pdf", "application/epub+zip", "application/zip",
    "application/gzip", "application/x-gzip", "application/x-7z-compressed",
    "application/x-rar-compressed", "application/vnd.rar",
    "application/x-tar", "application/x-bzip2", "application/x-xz",
    "application/wasm", "application/vnd.amazon.ebook",
))
_OMISSION_REASONS = frozenset((
    "binary_excluded", "body_type_unknown", "body_incomplete",
    "binary_content", "text_type_undetermined", "representation_unknown",
    "encoding_unavailable", "encoding_invalid", "decoded_body_too_large",
    "charset_unknown", "charset_decode_failed", "text_body_too_large",
    "projection_decode_failed",
))
_CONFIDENTIALITY = (
    "RAW PRIVATE DATA: cookies, tokens, signed URLs, identifiers and personal "
    "data may be present. No redaction. No automatic upload. Review before sharing."
)


@dataclass(frozen=True)
class _Transform:
    source_representation: str
    effective_encoding: str
    charset: str


@dataclass(frozen=True)
class _SectionPlan:
    metadata: dict[str, object]
    member: str
    transform: _Transform | None = None


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _begin_marker(section_id: str) -> bytes:
    return b"-- CIFERECA SECTION BEGIN " + section_id.encode("ascii") + b" --\n"


def _end_marker(section_id: str) -> bytes:
    # The leading LF is framing, never part of the section payload.
    return b"\n-- CIFERECA SECTION END " + section_id.encode("ascii") + b" --\n"


def _has_forbidden_controls(text: str) -> bool:
    return any(ord(char) < 32 and char not in "\t\n\r" or ord(char) == 127
               for char in text)


def _strict_utf8(data: bytes) -> str:
    text = data.decode("utf-8", errors="strict")
    if _has_forbidden_controls(text):
        raise ValueError("capture_text_contains_binary_controls")
    return text


def _object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_json_constant(_value):
    raise ValueError("invalid_json_constant")


def _load_json(data: bytes) -> object:
    text = data.decode("utf-8", errors="strict")
    return json.loads(
        text, object_pairs_hook=_object_without_duplicates,
        parse_constant=_reject_json_constant,
    )


def _safe_member_name(value: object) -> bool:
    return (
        type(value) is str and 0 < len(value) <= 512
        and "\\" not in value and "\x00" not in value
        and not value.startswith("/")
        and all(part not in ("", ".", "..") for part in value.split("/"))
    )


def _mime(headers: dict[str, str]) -> str:
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()


def _textual_kind(mime: str, classification: object) -> str:
    if (mime.startswith(("image/", "audio/", "video/", "font/"))
            or mime in _BINARY_APPLICATIONS or mime.endswith("+zip")
            or classification == "binary"):
        return "binary"
    if (mime.startswith("text/") or mime in _TEXT_APPLICATIONS
            or mime.endswith(("+json", "+xml")) or classification == "text"):
        return "text"
    return "unknown"


def _decode_transport(data: bytes, representation: object,
                      declared_encoding: str) -> tuple[bytes | None, str, str | None]:
    """Return decoded bytes, effective coding and one closed omission reason."""
    if representation == "httpx_buffered_content":
        # HTTPX has already decoded the response content. Never decode twice.
        return data, "identity", None
    if representation != "transport_bytes":
        return None, "", "representation_unknown"
    coding = declared_encoding.strip().lower() or "identity"
    if coding == "identity":
        return data, "identity", None
    if coding in ("gzip", "x-gzip"):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif coding == "deflate":
        decoder = zlib.decompressobj()
    else:
        return None, coding, "encoding_unavailable"
    try:
        decoded = decoder.decompress(data, _MAX_DECODED_BODY_BYTES + 1)
    except zlib.error:
        return None, coding, "encoding_invalid"
    if len(decoded) > _MAX_DECODED_BODY_BYTES:
        return None, coding, "decoded_body_too_large"
    if decoder.unconsumed_tail and len(decoded) >= _MAX_DECODED_BODY_BYTES:
        return None, coding, "decoded_body_too_large"
    if not decoder.eof or decoder.unconsumed_tail or decoder.unused_data:
        # Never label only the first gzip member or a trailing-byte prefix as
        # the complete textual entity.
        return None, coding, "encoding_invalid"
    return decoded, coding, None


def _source_charset(headers: dict[str, str], data: bytes) -> tuple[str, str] | None:
    declared = ""
    for token in headers.get("content-type", "").split(";")[1:]:
        key, separator, value = token.strip().partition("=")
        if separator and key.lower() == "charset":
            declared = value.strip().strip('"').strip("'")
            break
    if declared:
        if len(declared) > 64:
            return None
        try:
            return codecs.lookup(declared).name, "content_type"
        except (LookupError, ValueError):
            return None
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return ("utf-32-le" if data.startswith(b"\xff\xfe\x00\x00")
                else "utf-32-be"), "bom"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return ("utf-16-le" if data.startswith(b"\xff\xfe") else "utf-16-be"), "bom"
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8", "bom"
    # This is an explicit strict export convention, not a claim about the
    # origin server. The metadata records utf8_default rather than inventing a
    # declared source charset. Undecodable bytes are omitted, never replaced.
    return "utf-8", "utf8_default"


def _base_section(section_id: str, member: str, kind: str, data: bytes,
                  *, media_type: str, representation: str,
                  charset_source: str) -> _SectionPlan:
    return _SectionPlan({
        "id": section_id,
        "kind": kind,
        "source_member": member,
        "media_type": media_type,
        "source_charset": "utf-8",
        "exported_charset": "utf-8",
        "charset_source": charset_source,
        "representation": representation,
        "source_bytes": len(data),
        "source_sha256": _digest(data),
        "bytes": len(data),
        "sha256": _digest(data),
    }, member)


def _omission(section_id: str, reason: str, *, ref: str, side: str | None = None,
              member: str | None = None, raw: bytes | None = None,
              body: dict[str, object] | None = None) -> dict[str, object]:
    result: dict[str, object] = {
        "id": section_id,
        "reason": reason,
        "coverage_impact": True,
        "exchange_ref": ref,
        "source_member": member,
    }
    if side is not None:
        result["side"] = side
    if raw is not None:
        result["source_bytes"] = len(raw)
        result["source_sha256"] = _digest(raw)
    if body is not None:
        for key in ("state", "observed_bytes", "stored_bytes", "representation"):
            value = body.get(key)
            if type(value) in (str, int) and not isinstance(value, bool):
                result[key] = value
    return result


def _empty_unobserved_request(entry: dict[str, object], body: dict[str, object],
                              raw: bytes) -> bool:
    """Whether an unread request has no declared or observed text payload.

    This is only a TXT coverage projection: the source ZIP/Trace state remains
    incomplete. Any declared, malformed or ambiguous request body stays an
    omission rather than being presumed empty.
    """
    if raw or body.get("state") != "not_read":
        return False
    observed = body.get("observed_bytes")
    if type(observed) is not int or observed != 0:
        return False
    meta = entry.get("request")
    pairs = meta.get("headers") if type(meta) is dict else None
    if type(pairs) is not list:
        return False
    for pair in pairs:
        if (type(pair) not in (list, tuple) or len(pair) != 2
                or not all(type(value) is str for value in pair)):
            return False
        name, value = pair[0].lower(), pair[1].strip()
        if name == "transfer-encoding":
            return False
        if name == "content-length" and (
                re.fullmatch(r"[0-9]+", value) is None or value.strip("0")):
            return False
    return True


def _plan_body(entry: dict[str, object], side: str, members: dict[str, bytes]):
    ref = entry["exchange_ref"]
    body = entry.get(side + "_body")
    if type(body) is not dict:
        raise ValueError("capture_text_source_invalid")
    member = f"http/bodies/{ref}-{side}.bin"
    raw = members.get(member)
    state = body.get("state")
    omission_id = f"omission-http-{ref}-{side}"
    if state in _EXCLUDED_STATES:
        if raw is not None:
            raise ValueError("capture_text_source_invalid")
        return None, _omission(
            omission_id, state, ref=ref, side=side, body=body,
        ), False
    if type(raw) is not bytes:
        raise ValueError("capture_text_source_invalid")
    if (body.get("blob") != member or body.get("stored_bytes") != len(raw)
            or body.get("sha256") != _digest(raw)):
        raise ValueError("capture_text_source_invalid")
    if not raw:
        observed = body.get("observed_bytes")
        if type(observed) is int and observed > 0:
            return None, _omission(
                omission_id, "body_incomplete", ref=ref, side=side,
                member=member, raw=raw, body=body,
            ), False
        empty_unobserved_request = (
            side == "request" and _empty_unobserved_request(entry, body, raw)
        )
        if state != "complete" and not empty_unobserved_request:
            return None, _omission(
                omission_id, "body_incomplete", ref=ref, side=side,
                member=member, raw=raw, body=body,
            ), False
        # Empty bodies remain represented by http/index.json. They carry no
        # omitted bytes and therefore do not degrade text_coverage. An unread
        # request is eligible only when no payload was declared or observed.
        return None, None, True
    if state != "complete":
        return None, _omission(
            omission_id, "body_incomplete", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False

    meta = entry.get(side)
    headers = _headers(meta)
    mime = _mime(headers)
    classification = body.get("classification")
    kind = _textual_kind(mime, classification)
    if kind != "text":
        reason = "binary_content" if kind == "binary" else "text_type_undetermined"
        return None, _omission(
            omission_id, reason, ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False

    representation = body.get("representation")
    declared_encoding = headers.get("content-encoding", "identity")
    decoded, effective_encoding, reason = _decode_transport(
        raw, representation, declared_encoding,
    )
    if reason is not None or decoded is None:
        return None, _omission(
            omission_id, reason or "encoding_invalid", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False
    if len(decoded) > _MAX_DECODED_BODY_BYTES:
        # Identity bodies do not pass through the bounded compressor. Refuse
        # them before allocating a decoded string or an exported UTF-8 copy.
        return None, _omission(
            omission_id, "decoded_body_too_large", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False
    charset = _source_charset(headers, decoded)
    if charset is None:
        return None, _omission(
            omission_id, "charset_unknown", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False
    charset_name, charset_source = charset
    try:
        text = decoded.decode(charset_name, errors="strict")
    except (LookupError, UnicodeError, ValueError):
        return None, _omission(
            omission_id, "charset_decode_failed", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False
    if _has_forbidden_controls(text):
        return None, _omission(
            omission_id, "binary_content", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False
    exported = text.encode("utf-8", errors="strict")
    if len(exported) > _MAX_DECODED_BODY_BYTES:
        return None, _omission(
            omission_id, "text_body_too_large", ref=ref, side=side,
            member=member, raw=raw, body=body,
        ), False

    if effective_encoding == "identity" and exported == raw:
        projection = "raw"
    elif effective_encoding == "identity":
        projection = "charset_decoded"
    elif exported == decoded:
        projection = "content_decoded"
    else:
        projection = "content_and_charset_decoded"
    section_id = f"http-{ref}-{side}"
    metadata: dict[str, object] = {
        "id": section_id,
        "kind": "http_body",
        "source_member": member,
        "media_type": mime or "unknown",
        "source_charset": charset_name,
        "exported_charset": "utf-8",
        "charset_source": charset_source,
        "representation": projection,
        "source_representation": representation,
        "content_encoding": declared_encoding.strip().lower() or "identity",
        "exchange_ref": ref,
        "side": side,
        "source_bytes": len(raw),
        "source_sha256": _digest(raw),
        "decoded_bytes": len(decoded),
        "decoded_sha256": _digest(decoded),
        "bytes": len(exported),
        "sha256": _digest(exported),
    }
    if type(classification) is str:
        metadata["classification"] = classification
    return _SectionPlan(metadata, member, _Transform(
        representation, effective_encoding, charset_name,
    )), None, False


def _plan_html(index: dict[str, object], members: dict[str, bytes]):
    plans: list[_SectionPlan] = []
    omissions: list[dict[str, object]] = []
    exchanges = {
        entry.get("exchange_ref"): entry for entry in index["exchanges"]
        if type(entry) is dict
    }
    seen: set[str] = set()
    for row in index.get("html_projections", []):
        if type(row) is not dict:
            raise ValueError("capture_text_source_invalid")
        ref = row.get("exchange_ref")
        member = row.get("member")
        if (type(ref) is not str or _REF.fullmatch(ref) is None or ref in seen
                or member != f"html/{ref}.html" or type(members.get(member)) is not bytes):
            raise ValueError("capture_text_source_invalid")
        seen.add(ref)
        raw = members[member]
        try:
            _strict_utf8(raw)
        except (UnicodeError, ValueError):
            omissions.append(_omission(
                f"omission-html-{ref}", "projection_decode_failed",
                ref=ref, member=member, raw=raw,
            ))
            continue
        entry = exchanges.get(ref)
        response_body = entry.get("response_body") if type(entry) is dict else None
        transport_member = response_body.get("blob") if type(response_body) is dict else None
        transport_sha = response_body.get("sha256") if type(response_body) is dict else None
        plan = _base_section(
            f"html-{ref}", member, "html_projection", raw,
            media_type="text/html", representation="producer_decoded",
            charset_source="producer",
        )
        plan.metadata["exchange_ref"] = ref
        plan.metadata["transport_member"] = (
            transport_member if type(transport_member) is str else None
        )
        plan.metadata["transport_sha256"] = (
            transport_sha if type(transport_sha) is str else None
        )
        plans.append(plan)
    return plans, omissions


def _prepare_plans(prepared: PreparedCaptureSession):
    members = prepared.members
    if type(members) is not dict or type(prepared.manifest) is not dict:
        raise ValueError("capture_text_source_invalid")
    manifest_raw = members.get("manifest.json")
    if (type(manifest_raw) is not bytes
            or len(manifest_raw) > _MAX_SOURCE_MANIFEST_BYTES):
        raise ValueError("capture_text_source_invalid")
    source = _load_json(manifest_raw)
    if (type(source) is not dict or source.get("format") != _SOURCE_FORMAT
            or source != prepared.manifest or type(source.get("members")) is not dict):
        raise ValueError("capture_text_source_invalid")
    source_members = source["members"]
    if set(source_members) != set(members) - {"manifest.json"}:
        raise ValueError("capture_text_source_invalid")
    for name, raw in members.items():
        if name == "manifest.json":
            continue
        expected = source_members.get(name)
        if (type(raw) is not bytes or type(expected) is not dict
                or expected.get("bytes") != len(raw)
                or expected.get("sha256") != _digest(raw)):
            raise ValueError("capture_text_source_invalid")

    fixed: list[_SectionPlan] = []
    for section_id, member, kind, media_type in (
        ("readme", "README.txt", "readme", "text/plain"),
        ("journal", "logs/journal.jsonl", "journal", "application/x-ndjson"),
        ("http-index", "http/index.json", "http_index", "application/json"),
    ):
        raw = members.get(member)
        if type(raw) is not bytes:
            raise ValueError("capture_text_source_invalid")
        try:
            _strict_utf8(raw)
        except (UnicodeError, ValueError) as exc:
            raise ValueError("capture_text_required_member_invalid") from exc
        fixed.append(_base_section(
            section_id, member, kind, raw, media_type=media_type,
            representation="raw", charset_source="raw_utf8",
        ))

    projected_bytes = 0
    def account_plan(plan: _SectionPlan) -> None:
        """Stop planning early when payloads alone exceed the total budget."""
        nonlocal projected_bytes
        section_id = plan.metadata["id"]
        projected_bytes += (
            len(_begin_marker(section_id)) + plan.metadata["bytes"]
            + len(_end_marker(section_id))
        )
        if projected_bytes > _MAX_TEXT_BYTES:
            raise ValueError("capture_text_size_limit")

    for plan in fixed:
        account_plan(plan)

    index = _load_json(members["http/index.json"])
    if (type(index) is not dict or index.get("schema") != "cifereca.http-trace/1"
            or type(index.get("exchanges")) is not list
            or len(index["exchanges"]) > _MAX_EXCHANGES
            or type(index.get("html_projections")) is not list
            or len(index["html_projections"]) > _MAX_EXCHANGES
            or type(index.get("html_unavailable")) is not list
            or len(index["html_unavailable"]) > _MAX_EXCHANGES):
        raise ValueError("capture_text_source_invalid")

    bodies: list[_SectionPlan] = []
    omissions: list[dict[str, object]] = []
    empty_bodies = 0
    refs: set[str] = set()
    for entry in index["exchanges"]:
        if type(entry) is not dict:
            raise ValueError("capture_text_source_invalid")
        ref = entry.get("exchange_ref")
        if type(ref) is not str or _REF.fullmatch(ref) is None or ref in refs:
            raise ValueError("capture_text_source_invalid")
        refs.add(ref)
        for side in ("request", "response"):
            plan, omission, empty = _plan_body(entry, side, members)
            if plan is not None:
                account_plan(plan)
                bodies.append(plan)
            if omission is not None:
                omissions.append(omission)
            empty_bodies += int(empty)
    html, html_omissions = _plan_html(index, members)
    for plan in html:
        account_plan(plan)
    omissions.extend(html_omissions)
    plans = fixed + bodies + html
    if (len(plans) > _MAX_SECTIONS or len(omissions) > _MAX_OMISSIONS
            or len({plan.metadata["id"] for plan in plans}) != len(plans)):
        raise ValueError("capture_text_source_invalid")
    return source, index, plans, omissions, empty_bodies


def _build_header(prepared: PreparedCaptureSession, source: dict[str, object],
                  index: dict[str, object], plans: list[_SectionPlan],
                  omissions: list[dict[str, object]], empty_bodies: int) -> bytes:
    sections = [plan.metadata for plan in plans]
    body_count = sum(plan.metadata["kind"] == "http_body" for plan in plans)
    html_count = sum(plan.metadata["kind"] == "html_projection" for plan in plans)
    text_coverage = (
        "partial" if any(row.get("coverage_impact") is True for row in omissions)
        else "complete"
    )
    not_covered = source.get("not_covered")
    if type(not_covered) is not list or not all(type(row) is str for row in not_covered):
        raise ValueError("capture_text_source_invalid")
    header = {
        "format": _FORMAT,
        "schema_version": 1,
        "source_format": _SOURCE_FORMAT,
        "source_manifest_sha256": _digest(prepared.members["manifest.json"]),
        "session_ref": source.get("session_ref"),
        "process_id": source.get("process_id"),
        "capture_started_at_utc": source.get("capture_started_at_utc"),
        "capture_finished_at_utc": source.get("capture_finished_at_utc"),
        "exported_at_utc": source.get("exported_at_utc"),
        "exported_at_local": source.get("exported_at_local"),
        "build_identity": source.get("build_identity"),
        "app_exit_code": source.get("app_exit_code"),
        "capture_coverage": source.get("coverage"),
        "journal_coverage": source.get("journal_coverage"),
        "http_coverage": source.get("http_coverage"),
        "text_coverage": text_coverage,
        "trace_interrupted": source.get("trace_interrupted"),
        "confidentiality": _CONFIDENTIALITY,
        "counts": {
            "source_http_exchanges": len(index["exchanges"]),
            "journal_records": source.get("journal_records"),
            "journal_omitted_records": source.get("journal_omitted_records"),
            "http_omitted_exchanges": source.get("http_omitted_exchanges"),
            "sections": len(sections),
            "http_bodies_included": body_count,
            "html_projections_included": html_count,
            "empty_bodies": empty_bodies,
            "omissions": len(omissions),
        },
        "limits": {
            "max_text_bytes": _MAX_TEXT_BYTES,
            "max_header_bytes": _MAX_HEADER_BYTES,
            "max_decoded_body_bytes": _MAX_DECODED_BODY_BYTES,
        },
        "not_covered": not_covered + ["binary_and_undecodable_members_omitted"],
        "source_html_unavailable": index["html_unavailable"],
        "omissions": omissions,
        "sections": sections,
    }
    return _json_bytes(header)


def _header_prefix(header: bytes) -> bytes:
    return (
        _PREFIX
        + f"HEADER-BYTES: {len(header)}\n".encode("ascii")
        + f"HEADER-SHA256: {_digest(header)}\n".encode("ascii")
        + header + b"\n"
    )


def _section_bytes(plan: _SectionPlan, members: dict[str, bytes]) -> bytes:
    raw = members.get(plan.member)
    metadata = plan.metadata
    if (type(raw) is not bytes or len(raw) != metadata["source_bytes"]
            or _digest(raw) != metadata["source_sha256"]):
        raise ValueError("capture_text_source_changed")
    if plan.transform is None:
        exported = raw
    else:
        transform = plan.transform
        headers = _headers({"headers": [["content-encoding", metadata["content_encoding"]]]})
        decoded, effective_encoding, reason = _decode_transport(
            raw, transform.source_representation,
            headers.get("content-encoding", "identity"),
        )
        if (reason is not None or decoded is None
                or effective_encoding != transform.effective_encoding
                or len(decoded) != metadata["decoded_bytes"]
                or _digest(decoded) != metadata["decoded_sha256"]):
            raise ValueError("capture_text_source_changed")
        try:
            exported = decoded.decode(
                transform.charset, errors="strict",
            ).encode("utf-8", errors="strict")
        except (LookupError, UnicodeError, ValueError) as exc:
            raise ValueError("capture_text_source_changed") from exc
    if len(exported) != metadata["bytes"] or _digest(exported) != metadata["sha256"]:
        raise ValueError("capture_text_source_changed")
    return exported


class _BoundedWriter:
    def __init__(self, stream, limit: int):
        self.stream = stream
        self.limit = limit
        self.total = 0

    def write(self, data: bytes) -> None:
        if self.total + len(data) > self.limit:
            raise ValueError("capture_text_size_limit")
        written = self.stream.write(data)
        if written != len(data):
            raise OSError("capture_text_write_failed")
        self.total += len(data)


def _write_text(stream, prepared: PreparedCaptureSession, header: bytes,
                plans: list[_SectionPlan], expected_size: int) -> None:
    writer = _BoundedWriter(stream, _MAX_TEXT_BYTES)
    reserved_prefix = _header_prefix(header)
    # Reserve the exact bounded header region in the temporary file. The
    # tentative header is never published: it is overwritten only after every
    # payload length and digest has been recomputed during the write below.
    remaining = len(reserved_prefix)
    while remaining:
        chunk = b"\0" * min(remaining, 1024 * 1024)
        writer.write(chunk)
        remaining -= len(chunk)
    for plan in plans:
        section_id = plan.metadata["id"]
        metadata = plan.metadata
        writer.write(_begin_marker(section_id))
        payload = _section_bytes(plan, prepared.members)
        digest = sha256()
        for offset in range(0, len(payload), 1024 * 1024):
            chunk = payload[offset:offset + 1024 * 1024]
            writer.write(chunk)
            digest.update(chunk)
        if (len(payload) != metadata["bytes"]
                or not hmac.compare_digest(digest.hexdigest(), metadata["sha256"])):
            raise ValueError("capture_text_source_changed")
        writer.write(_end_marker(section_id))
    if writer.total != expected_size:
        raise ValueError("capture_text_source_changed")
    final_prefix = _header_prefix(header)
    if len(final_prefix) != len(reserved_prefix):
        raise ValueError("capture_text_source_changed")
    stream.seek(0)
    if stream.write(final_prefix) != len(final_prefix):
        raise OSError("capture_text_write_failed")
    stream.seek(0, 2)


def _text_destination(prepared: PreparedCaptureSession) -> Path:
    now = prepared.exported_at
    return prepared.parent / (
        f"cifereca-capture-{now:%Y%m%d-%H%M%S}-"
        f"{secrets.token_hex(6)}.txt"
    )


def export_capture_session_text(
    directory: Path, *, journal: dict[str, object],
    http_snapshot: dict[str, object], app_exit_code: int,
    build_identity: dict[str, object] | None = None,
    trace_active_at_finish: bool = True,
    trace_uninterrupted: bool = True,
) -> Path:
    """Publish exactly one exclusive 0600 TXT and no intermediate ZIP."""
    prepared = prepare_capture_session(
        directory, journal=journal, http_snapshot=http_snapshot,
        app_exit_code=app_exit_code, build_identity=build_identity,
        trace_active_at_finish=trace_active_at_finish,
        trace_uninterrupted=trace_uninterrupted,
    )
    source, index, plans, omissions, empty_bodies = _prepare_plans(prepared)
    header = _build_header(prepared, source, index, plans, omissions, empty_bodies)
    if len(header) > _MAX_HEADER_BYTES:
        raise ValueError("capture_text_header_limit")
    expected_size = len(_header_prefix(header)) + sum(
        len(_begin_marker(plan.metadata["id"])) + plan.metadata["bytes"]
        + len(_end_marker(plan.metadata["id"])) for plan in plans
    )
    if expected_size > _MAX_TEXT_BYTES:
        raise ValueError("capture_text_size_limit")
    destination = _text_destination(prepared)
    try:
        _publish_private_zip(
            destination,
            lambda stream: _write_text(
                stream, prepared, header, plans, expected_size,
            ),
        )
    except FileExistsError as exc:
        raise FileExistsError("capture_destination_exists") from exc
    return destination


def _read_line(stream, limit: int = 128) -> bytes:
    line = stream.readline(limit + 1)
    if not line or len(line) > limit or not line.endswith(b"\n"):
        raise ValueError("capture_text_invalid")
    return line


def _read_exact(stream, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("capture_text_invalid")
    return data


def _bounded_int(value: object, maximum: int, *, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _validate_section(row: object, *, previous_kind: str) -> str:
    if type(row) is not dict:
        raise ValueError("capture_text_invalid")
    section_id = row.get("id")
    kind = row.get("kind")
    member = row.get("source_member")
    if (type(section_id) is not str or _SECTION_ID.fullmatch(section_id) is None
            or kind not in ("readme", "journal", "http_index", "http_body", "html_projection")
            or not _safe_member_name(member)
            or type(row.get("media_type")) is not str
            or not 0 < len(row["media_type"]) <= 128
            or type(row.get("source_charset")) is not str
            or not 0 < len(row["source_charset"]) <= 64
            or row.get("exported_charset") != "utf-8"
            or row.get("charset_source") not in (
                "content_type", "utf8_default", "bom", "producer", "raw_utf8",
            )
            or row.get("representation") not in (
                "raw", "charset_decoded", "content_decoded",
                "content_and_charset_decoded", "producer_decoded",
            )
            or not _bounded_int(row.get("source_bytes"), _MAX_TEXT_BYTES)
            or type(row.get("source_sha256")) is not str
            or _SHA256.fullmatch(row["source_sha256"]) is None
            or not _bounded_int(row.get("bytes"), _MAX_TEXT_BYTES)
            or type(row.get("sha256")) is not str
            or _SHA256.fullmatch(row["sha256"]) is None):
        raise ValueError("capture_text_invalid")
    if kind in ("readme", "journal", "http_index"):
        expected = {
            "readme": ("readme", "README.txt"),
            "journal": ("journal", "logs/journal.jsonl"),
            "http_index": ("http-index", "http/index.json"),
        }[kind]
        if (section_id, member) != expected or previous_kind not in ("", "readme", "journal"):
            raise ValueError("capture_text_invalid")
    else:
        ref = row.get("exchange_ref")
        if type(ref) is not str or _REF.fullmatch(ref) is None:
            raise ValueError("capture_text_invalid")
        if kind == "http_body":
            if (previous_kind == "html_projection" or row.get("side") not in ("request", "response")
                    or section_id != f"http-{ref}-{row['side']}"
                    or member != f"http/bodies/{ref}-{row['side']}.bin"
                    or type(row.get("source_representation")) is not str
                    or not 0 < len(row["source_representation"]) <= 64
                    or type(row.get("content_encoding")) is not str
                    or not 0 < len(row["content_encoding"]) <= 64
                    or not _bounded_int(row.get("decoded_bytes"), _MAX_TEXT_BYTES)
                    or type(row.get("decoded_sha256")) is not str
                    or _SHA256.fullmatch(row["decoded_sha256"]) is None):
                raise ValueError("capture_text_invalid")
        else:
            if (section_id != f"html-{ref}" or member != f"html/{ref}.html"
                    or not (row.get("transport_member") is None
                            or _safe_member_name(row.get("transport_member")))
                    or not (row.get("transport_sha256") is None
                            or (type(row.get("transport_sha256")) is str
                                and _SHA256.fullmatch(row["transport_sha256"]) is not None))):
                raise ValueError("capture_text_invalid")
    return kind


def _validate_omission(row: object) -> None:
    if type(row) is not dict:
        raise ValueError("capture_text_invalid")
    section_id = row.get("id")
    if (type(section_id) is not str or _SECTION_ID.fullmatch(section_id) is None
            or len(section_id) > 80 or row.get("reason") not in _OMISSION_REASONS
            or row.get("coverage_impact") is not True
            or not (row.get("source_member") is None
                    or _safe_member_name(row.get("source_member")))):
        raise ValueError("capture_text_invalid")
    ref = row.get("exchange_ref")
    if type(ref) is not str or _REF.fullmatch(ref) is None:
        raise ValueError("capture_text_invalid")
    if "side" in row and row["side"] not in ("request", "response"):
        raise ValueError("capture_text_invalid")
    for key in ("source_bytes", "observed_bytes", "stored_bytes", "decoded_bytes"):
        if key in row and not _bounded_int(row[key], _MAX_TEXT_BYTES):
            raise ValueError("capture_text_invalid")
    for key in ("source_sha256", "decoded_sha256"):
        if key in row and (type(row[key]) is not str
                           or _SHA256.fullmatch(row[key]) is None):
            raise ValueError("capture_text_invalid")
    for key in ("state", "representation"):
        if key in row and (type(row[key]) is not str or not 0 < len(row[key]) <= 64):
            raise ValueError("capture_text_invalid")


def _validate_header(header: object):
    if type(header) is not dict:
        raise ValueError("capture_text_invalid")
    if (header.get("format") != _FORMAT or type(header.get("schema_version")) is not int
            or header["schema_version"] != 1 or header.get("source_format") != _SOURCE_FORMAT
            or type(header.get("source_manifest_sha256")) is not str
            or _SHA256.fullmatch(header["source_manifest_sha256"]) is None
            or type(header.get("session_ref")) is not str
            or _REF.fullmatch(header["session_ref"]) is None
            or not _bounded_int(header.get("process_id"), 2**31 - 1, minimum=1)
            or not _bounded_int(header.get("app_exit_code"), 2**31 - 1, minimum=-2**31)
            or type(header.get("build_identity")) is not dict
            or header.get("capture_coverage") not in ("partial", "instrumented_only")
            or header.get("journal_coverage") not in ("complete", "partial")
            or header.get("http_coverage") not in ("partial", "instrumented_only")
            or header.get("text_coverage") not in ("complete", "partial")
            or type(header.get("trace_interrupted")) is not bool
            or type(header.get("confidentiality")) is not str
            or not 0 < len(header["confidentiality"]) <= 512):
        raise ValueError("capture_text_invalid")
    for key in ("capture_started_at_utc", "capture_finished_at_utc",
                "exported_at_utc", "exported_at_local"):
        if type(header.get(key)) is not str or not 0 < len(header[key]) <= 80:
            raise ValueError("capture_text_invalid")
    sections = header.get("sections")
    omissions = header.get("omissions")
    counts = header.get("counts")
    limits = header.get("limits")
    if (type(sections) is not list or not 3 <= len(sections) <= _MAX_SECTIONS
            or type(omissions) is not list or len(omissions) > _MAX_OMISSIONS
            or type(counts) is not dict or type(limits) is not dict
            or type(header.get("not_covered")) is not list
            or not all(type(row) is str for row in header["not_covered"])
            or type(header.get("source_html_unavailable")) is not list
            or len(header["source_html_unavailable"]) > _MAX_EXCHANGES):
        raise ValueError("capture_text_invalid")
    for key in ("max_text_bytes", "max_header_bytes", "max_decoded_body_bytes"):
        maximum = {
            "max_text_bytes": _MAX_TEXT_BYTES,
            "max_header_bytes": _MAX_HEADER_BYTES,
            "max_decoded_body_bytes": _MAX_DECODED_BODY_BYTES,
        }[key]
        if not _bounded_int(limits.get(key), maximum, minimum=1):
            raise ValueError("capture_text_invalid")

    ids: set[str] = set()
    members: set[str] = set()
    previous_kind = ""
    kinds: list[str] = []
    for index, row in enumerate(sections):
        kind = _validate_section(row, previous_kind=previous_kind)
        if index < 3 and kind != ("readme", "journal", "http_index")[index]:
            raise ValueError("capture_text_invalid")
        if index >= 3 and kind in ("readme", "journal", "http_index"):
            raise ValueError("capture_text_invalid")
        section_id = row["id"]
        member = row["source_member"]
        if section_id in ids or member in members:
            raise ValueError("capture_text_invalid")
        ids.add(section_id)
        members.add(member)
        kinds.append(kind)
        previous_kind = kind
    omission_ids: set[str] = set()
    for row in omissions:
        _validate_omission(row)
        if row["id"] in omission_ids:
            raise ValueError("capture_text_invalid")
        omission_ids.add(row["id"])
    expected_text_coverage = (
        "partial" if any(row["coverage_impact"] for row in omissions) else "complete"
    )
    if header["text_coverage"] != expected_text_coverage:
        raise ValueError("capture_text_invalid")
    expected_counts = {
        "sections": len(sections),
        "http_bodies_included": kinds.count("http_body"),
        "html_projections_included": kinds.count("html_projection"),
        "omissions": len(omissions),
    }
    for key, expected in expected_counts.items():
        if counts.get(key) != expected or type(counts.get(key)) is not int:
            raise ValueError("capture_text_invalid")
    for key in ("source_http_exchanges", "journal_records",
                "journal_omitted_records", "http_omitted_exchanges", "empty_bodies"):
        if not _bounded_int(counts.get(key), 100_000_000):
            raise ValueError("capture_text_invalid")
    if counts["source_http_exchanges"] > _MAX_EXCHANGES:
        raise ValueError("capture_text_invalid")
    return sections, limits


def _validate_capture_text(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("capture_text_invalid")
    file_size = path.stat().st_size
    if file_size > _MAX_TEXT_BYTES:
        raise ValueError("capture_text_size_limit")
    with path.open("rb") as stream:
        if _read_line(stream) != _PREFIX:
            raise ValueError("capture_text_invalid")
        match = _HEADER_BYTES.fullmatch(_read_line(stream))
        if match is None:
            raise ValueError("capture_text_invalid")
        header_size = int(match.group(1))
        if not 0 < header_size <= _MAX_HEADER_BYTES:
            raise ValueError("capture_text_size_limit")
        match = _HEADER_SHA256.fullmatch(_read_line(stream))
        if match is None:
            raise ValueError("capture_text_invalid")
        expected_header_hash = match.group(1).decode("ascii")
        header_raw = _read_exact(stream, header_size)
        if _read_exact(stream, 1) != b"\n":
            raise ValueError("capture_text_invalid")
        if not hmac.compare_digest(_digest(header_raw), expected_header_hash):
            raise ValueError("capture_text_invalid")
        header = _load_json(header_raw)
        sections, limits = _validate_header(header)
        if header_size > limits["max_header_bytes"] or file_size > limits["max_text_bytes"]:
            raise ValueError("capture_text_size_limit")
        header_end = stream.tell()
        expected_size = header_end + sum(
            len(_begin_marker(row["id"])) + row["bytes"] + len(_end_marker(row["id"]))
            for row in sections
        )
        if file_size != expected_size:
            raise ValueError("capture_text_invalid")
        for row in sections:
            section_id = row["id"]
            if _read_exact(stream, len(_begin_marker(section_id))) != _begin_marker(section_id):
                raise ValueError("capture_text_invalid")
            remaining = row["bytes"]
            digest = sha256()
            decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
            while remaining:
                chunk = _read_exact(stream, min(remaining, 1024 * 1024))
                digest.update(chunk)
                text_chunk = decoder.decode(chunk, final=False)
                if _has_forbidden_controls(text_chunk):
                    raise ValueError("capture_text_invalid")
                remaining -= len(chunk)
            if _has_forbidden_controls(decoder.decode(b"", final=True)):
                raise ValueError("capture_text_invalid")
            if not hmac.compare_digest(digest.hexdigest(), row["sha256"]):
                raise ValueError("capture_text_invalid")
            if _read_exact(stream, len(_end_marker(section_id))) != _end_marker(section_id):
                raise ValueError("capture_text_invalid")
        if stream.read(1):
            raise ValueError("capture_text_invalid")
    return {
        "format": _FORMAT,
        "status": "valid",
        "capture_coverage": header["capture_coverage"],
        "text_coverage": header["text_coverage"],
        "sections": len(sections),
        "omissions": len(header["omissions"]),
        "bytes": file_size,
    }


def validate_capture_text(path: Path) -> dict[str, object]:
    """Read-only bounded framing/hash verdict; never return private content."""
    try:
        if not isinstance(path, Path):
            raise ValueError("capture_text_invalid")
        return _validate_capture_text(path)
    except ValueError as exc:
        if str(exc) in ("capture_text_invalid", "capture_text_size_limit"):
            raise
        raise ValueError("capture_text_invalid") from None
    except (OSError, UnicodeError, json.JSONDecodeError, EOFError,
            RuntimeError, KeyError, TypeError, OverflowError):
        # Suppress chained OS/JSON exceptions: their context can contain the
        # private path or parser details even when the public message is closed.
        raise ValueError("capture_text_invalid") from None
