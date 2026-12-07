"""Read-only documentary review of a selected, reattested reader entry (#8188)."""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Mapping
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
import zlib

from .device_usb_managed_scan import (
    MAX_SELECTED_BYTES, UsbInventoryEntry, UsbReaderInventory, snapshot_reader_entry,
)


@dataclass(frozen=True, slots=True, repr=False)
class ReaderDocumentReview:
    status: str
    observed_format: str | None = None
    protection: str = "unknown"
    title: str | None = None
    authors: tuple[str, ...] = ()
    declared_collections: tuple[str, ...] = ()


def _short(value: object) -> str | None:
    if type(value) is not str:
        return None
    value = " ".join(value.split())[:512]
    return value if value and value.isprintable() else None


def _labels(values: object) -> tuple[str, ...]:
    if type(values) is not list:
        return ()
    return tuple(text for value in values[:64] if (text := _short(value)) is not None)


def _review_bytes(content: bytes, hint: str) -> ReaderDocumentReview:
    from ..artifact_inspection import inspect_artifact_content
    from ..epub_metadata import _xml

    expected = "epub" if hint == "kepub" else hint
    try:
        if content.startswith(b"%PDF-"):
            if expected != "pdf":
                return ReaderDocumentReview("format_mismatch", "pdf")
        elif content.startswith(b"PK"):
            return _review_epub_stream(BytesIO(content), hint)
        else:
            if len(content) > 2 * 1024 * 1024:
                return ReaderDocumentReview("format_unverified")
            root = _xml(content)
            if root.tag.rsplit("}", 1)[-1].casefold() != "fulfillmenttoken":
                return ReaderDocumentReview("format_unverified")
            # ACSM is a token, not a book. Never expose token fields or fulfill.
            return ReaderDocumentReview("acsm_token" if expected == "acsm" else "format_mismatch", "acsm")
        result = inspect_artifact_content(content, expected_format=expected, strict_structure=True)
        if not result.valid or result.media_format != expected:
            return ReaderDocumentReview("format_unverified", result.media_format)
        if result.protected is True:
            return ReaderDocumentReview("protection_reported", result.media_format, "reported")
        return ReaderDocumentReview("review", "pdf")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, NotImplementedError,
            EOFError, OverflowError, BadZipFile, zlib.error, ElementTree.ParseError):
        return ReaderDocumentReview("format_unverified")


def _review_epub_stream(stream: BinaryIO, hint: str) -> ReaderDocumentReview:
    """Review an already captured seekable stream without materializing it."""
    from ..artifact_inspection import _epub_encryption_protected, _validate_epub_archive
    from ..epub_metadata import MAX_XML, _bounded_directory, _read, _xml, inspect_epub

    try:
        stream.seek(0)
        if stream.read(2) != b"PK":
            return ReaderDocumentReview("format_unverified")
        stream.seek(0)
        # Bound central directory allocation BEFORE ZipFile, then bound
        # total decompression prior to the existing strict CRC validator.
        _bounded_directory(stream)
        with ZipFile(stream) as archive:
            infos = archive.infolist()
            names = {info.filename for info in infos}
            if len(names) != len(infos) or any(info.flag_bits & 1 for info in infos):
                return ReaderDocumentReview("archive_unverified")
            if sum(info.file_size for info in infos) > 128 * 1024 * 1024:
                return ReaderDocumentReview("archive_unverified")
            if "META-INF/container.xml" not in names:
                return ReaderDocumentReview("format_unverified")
            # The shared structural parser also reads these XML documents.
            # Reject unsafe declarations before invoking it on reader bytes.
            mime = _read(archive, "mimetype", 100).strip()
            container = _xml(_read(archive, "META-INF/container.xml", MAX_XML))
            roots = [node.get("full-path") for node in container.iter()
                     if node.tag.rsplit("}", 1)[-1].casefold() == "rootfile"]
            if len(roots) != 1 or not roots[0]:
                return ReaderDocumentReview("archive_unverified")
            _xml(_read(archive, roots[0], MAX_XML))
            # Never interpret a rights/license payload. A reported marker
            # is enough to withhold metadata and future import admission.
            if {"META-INF/rights.xml", "META-INF/license.lcpl"} & names:
                return ReaderDocumentReview("protection_reported", "epub", "reported")
            if "META-INF/encryption.xml" in names:
                _xml(_read(archive, "META-INF/encryption.xml", 256 * 1024))
            if hint not in ("epub", "kepub"):
                return ReaderDocumentReview("format_mismatch", "epub")
            if mime and mime != b"application/epub+zip":
                return ReaderDocumentReview("format_unverified")
            if _validate_epub_archive(archive) is not None:
                return ReaderDocumentReview("format_unverified", "epub")
            if _epub_encryption_protected(archive):
                return ReaderDocumentReview("protection_reported", "epub", "reported")
        stream.seek(0)
        metadata = inspect_epub(stream, metadata_only=True)
        if metadata.get("epub_status") != "ok":
            return ReaderDocumentReview("metadata_unverified", "epub")
        values = metadata.get("epub_metadata") or {}
        series = values.get("series") or []
        collections = [row.get("name") for row in series[:64] if type(row) is dict] if type(series) is list else []
        # EPUB metadata is descriptive, not a device collection or legal right.
        return ReaderDocumentReview("review", "epub", "not_detected",
                                    _short(values.get("title")), _labels(values.get("authors")), _labels(collections))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, NotImplementedError,
            EOFError, OverflowError, BadZipFile, zlib.error, ElementTree.ParseError):
        return ReaderDocumentReview("format_unverified")


def review_reader_entry(
    *, identity_id: str, binding: Mapping[str, object], mountpoint: Path,
    inventory: UsbReaderInventory, entry: UsbInventoryEntry,
    max_bytes: int = MAX_SELECTED_BYTES,
) -> ReaderDocumentReview:
    """Advisory only, on verified bytes; no cache, rights, imports or writes."""
    content = snapshot_reader_entry(identity_id=identity_id, binding=binding,
        mountpoint=mountpoint, inventory=inventory, entry=entry, max_bytes=max_bytes)
    if content is None:
        return ReaderDocumentReview("source_unverified")
    return _review_bytes(content, entry.format_hint)
