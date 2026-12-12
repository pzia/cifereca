from __future__ import annotations
from collections import Counter, OrderedDict
from dataclasses import replace
import html
import logging
from datetime import date, datetime
import re
import time
from unicodedata import category
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import httpx
from cifereca.plugin_api import (
    HTTPX_TRANSPORT, CatalogueXMLParseError, parse_atom_catalogue,
    catalogue_next, catalogue_url_origin, resolve_catalogue_link,
    parse_bounded_catalogue_xml,
)

from cifereca.plugin_api import (
    Account,
    Cancelled,
    AcquisitionOffer,
    ItemDetail,
    ProviderCapabilities,
    ProviderSearchCapabilities,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderDescriptor,
    ProviderError,
    ProviderPlugin,
    ProviderSession, normalize_language_tag, sanitize_filename_component, description_text, description_element,
    SearchResult, ProviderSearchResponse, PublicSearchNotice,
)

ATOM = "http://www.w3.org/2005/Atom"
DCTERMS = "http://purl.org/dc/terms/"
LANGUAGE_SEARCH_NAMES = {
    "fr": "French", "french": "French", "francais": "French", "français": "French",
    "en": "English", "english": "English",
    "de": "German", "german": "German", "deutsch": "German",
    "es": "Spanish", "spanish": "Spanish", "espanol": "Spanish", "español": "Spanish",
    "it": "Italian", "italian": "Italian", "pt": "Portuguese", "portuguese": "Portuguese",
    "nl": "Dutch", "dutch": "Dutch",
}
LANGUAGE_SEARCH_CODES = {
    "french": "fr", "francais": "fr", "français": "fr", "english": "en",
    "german": "de", "deutsch": "de", "spanish": "es", "espanol": "es", "español": "es",
    "italian": "it", "portuguese": "pt", "dutch": "nl",
}
DEFAULT_OPDS_SEARCH_URL = "https://www.gutenberg.org/ebooks/search.opds/"
GUTENBERG_PAGE_SIZE = 25
MAX_REQUESTED_PAGES = 101
MAX_SEARCH_OPDS_BYTES = 2 * 1024 * 1024  # Bound parsed Atom and HTTP body.
_EPUB_REL = "http://opds-spec.org/acquisition"
_EBOOK_RE = re.compile(r"(?:urn:gutenberg:|/ebooks/)(\d+)", re.I)
_LOG = logging.getLogger("cifereca.plugin.provider.gutenberg")


_XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
_COVER_THUMBNAIL = frozenset({
    "http://opds-spec.org/image/thumbnail", "https://opds-spec.org/image/thumbnail",
    "http://opds-spec.org/thumbnail", "https://opds-spec.org/thumbnail",
})
_COVER_IMAGE = frozenset({
    "http://opds-spec.org/image", "https://opds-spec.org/image",
    "http://opds-spec.org/cover", "https://opds-spec.org/cover",
})
_GUTENBERG_ORIGIN = ("https", "www.gutenberg.org", 443)


def _documentary_cover(entry, feed_base, response_url, ebook_no):
    """The unique entry's own explicit image, never a sibling/acquisition."""
    def official_base(value):
        return catalogue_url_origin(value) == _GUTENBERG_ORIGIN

    def resolve_base(base, raw):
        if raw is None:
            return base
        return resolve_catalogue_link(base, raw, accept=official_base)

    if not official_base(response_url):
        return None
    base = resolve_base(response_url, feed_base)
    base = resolve_base(base, entry.get(_XML_BASE)) if base else None
    if base is None:
        return None
    path = re.compile(r"/cache/epub/" + ebook_no + r"/pg" + ebook_no
                      + r"\.cover\.(?:small|medium|large)\.jpg")
    tiers = (set(), set())
    for link in entry.findall(f"{{{ATOM}}}link"):
        rel = link.get("rel", "").casefold()
        tier = 0 if rel in _COVER_THUMBNAIL else 1 if rel in _COVER_IMAGE else None
        if tier is None:
            continue
        media = link.get("type", "").split(";", 1)[0].strip().lower()
        link_base = resolve_base(base, link.get(_XML_BASE))

        def accept(url):
            parts = urlsplit(url)
            return (len(url) <= 512 and official_base(url) and not parts.query
                    and path.fullmatch(parts.path) is not None)

        image = (resolve_catalogue_link(link_base, link.get("href"), accept=accept)
                 if link_base and media in {"", "image/jpeg"} else None)
        if image is None:
            return None
        tiers[tier].add(image)
        if len(tiers[tier]) > 1:
            return None
    return next(iter(tiers[0] or tiers[1]), None)


def _documentary_subjects(entry):
    """Literal direct subject declarations, not inferred bookshelf genres."""
    exact_schemes = {
        "http://www.gutenberg.org/2009/pgterms/LCSH",
        "https://www.gutenberg.org/2009/pgterms/LCSH",
    }
    values = [
        node.attrib.get("term")
        for node in entry.findall(f"{{{ATOM}}}category")
        if not len(node) and node.attrib.get("scheme") in exact_schemes
    ]
    values.extend(
        node.text
        for namespace in (DCTERMS, "http://purl.org/dc/elements/1.1/")
        for node in entry.findall(f"{{{namespace}}}subject")
        if not len(node) and not node.attrib
    )
    if len(values) > 32:
        return []
    result = []
    for raw in values:
        if type(raw) is not str:
            continue
        value = raw.strip()
        if (not 0 < len(value) <= 240 or not value.isprintable()
                or any(category(ch) in {"Cc", "Cf", "Cs"} for ch in value)
                or re.search(r"(?i)https?://|@|(?:token|auth|cookie|signature|password|secret)\s*=|(?:bearer|basic)\s+\S+", value)
                or re.match(r"(?i)^(?:[/\\]|~/|file:|[a-z]:[/\\])", value)):
            continue
        if value not in result:
            result.append(value)
    return result


def _attested_date(value: str | None) -> str | None:
    """Accept a precise OPDS date, without inferring an edition publication.

    Atom published/updated refer to the feed entry, never the print book.
    Dublin Core issued is the bibliographic publication date only if it
    contains a valid ISO year, year-month or full date.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 4 and text.isascii() and text.isdecimal():
        return text if 1 <= int(text) <= 9999 else None
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", text):
        year, month = (int(piece) for piece in text.split("-"))
        return text if 1 <= year <= 9999 and 1 <= month <= 12 else None
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        try:
            date.fromisoformat(text)
        except ValueError:
            return None
        return text
    return None


def _attested_atom_timestamp(value: str | None) -> str | None:
    """Keep public Atom entry chronology as metadata, never as book issued date."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    text = value.strip()
    if _attested_date(text):
        return text
    if "T" not in text or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", text,
    ):
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Offset-aware dates only; malformed "2025-99" rejected.
    return text if parsed.tzinfo is not None else None


def _safe_url(value: str) -> str:
    """Return a log-safe URL without query/fragment."""
    try:
        parts = urlsplit(str(value or ""))
        if parts.scheme.casefold() == "data":
            return "data:<redacted>"
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        return "<invalid-url>"


def _unavailable_opds_xml():
    """Malformed Atom is a technical search outage, not a confirmed zero."""
    failure = ProviderError("Project Gutenberg OPDS : XML invalide (invalid_opds_feed)")
    failure.code = "search_temporarily_unavailable"
    failure.retryable = False  # No second equivalent OPDS GET.
    return failure


def _unverified_html_opds():
    """HTML 200 may be SSO/login, not proof of public catalogue downtime."""
    return ProviderError("Project Gutenberg OPDS : XML invalide (invalid_opds_feed)")


def _invalid_detail_opds():
    return ProviderError("Project Gutenberg OPDS détail : XML invalide (invalid_opds_feed)")


def _bounded_opds_body(response, failure):
    # No decompression of an unbounded response, even on the detail path.
    encoding = response.headers.get("content-encoding", "").strip().casefold()
    if encoding not in {"", "identity"}:
        raise failure() from None
    declared = response.headers.get("content-length", "")
    if (len(declared) <= 9 and declared.isascii() and declared.isdecimal()
            and int(declared) > MAX_SEARCH_OPDS_BYTES):
        raise failure() from None
    if response.is_stream_consumed:
        # Fully buffered offline fixtures must satisfy the same byte limit.
        if not response.is_closed:
            raise failure() from None
        content = response.content
        if len(content) > MAX_SEARCH_OPDS_BYTES:
            raise failure() from None
        return content
    chunks = []
    total = 0
    for chunk in response.iter_raw(chunk_size=65536):
        total += len(chunk)
        if total > MAX_SEARCH_OPDS_BYTES:
            raise failure() from None
        chunks.append(chunk)
    return b"".join(chunks)


def _detail_atom_root(content: bytes):
    root = parse_bounded_catalogue_xml(content)
    if root.tag not in {"{" + ATOM + "}feed", "{" + ATOM + "}entry"}:
        raise CatalogueXMLParseError("unexpected_root")
    return root


def _html_response_prefix(content: bytes) -> bool:
    prefix = content.lstrip(b" \t\r\n\xef\xbb\xbf").lower()[:80]
    return prefix.startswith((b"<html", b"<!doctype html"))


def _is_html_root(root: ET.Element) -> bool:
    return type(root.tag) is str and root.tag.rsplit("}", 1)[-1].casefold() == "html"


DESCRIPTOR = ProviderDescriptor(
    id="gutenberg",
    display_name="Project Gutenberg",
    description="Project Gutenberg : bibliothèque publique de livres du domaine public, via OPDS.",
    state="ready",
    capabilities=ProviderCapabilities(search=True, holdings=True, direct_download=True),
    search_capabilities=ProviderSearchCapabilities(
        fields=("all", "title", "author", "subject", "language"),
        scopes=("all", "digital"),
        pagination="next-link",
        page_size=GUTENBERG_PAGE_SIZE,
        max_pages=MAX_REQUESTED_PAGES,
        notes=(
            "title/author/subject/language are local post-filters on the fetched OPDS page, not server-side fields",
            "bookshelf remains available through the general query prefix bookshelf:...",
        ),
    ),
    homepage="https://www.gutenberg.org",
    notes=(
        "Catalogue public sans authentification.",
        "Project Gutenberg demande un User-Agent avec une adresse de contact et un rythme de requêtes comparable à celui d'un utilisateur.",
        "Les droits Project Gutenberg sont principalement déterminés selon le droit américain ; vérifier la situation locale avant redistribution.",
    ),
)


def _search_facet(query: str, field: str) -> tuple[str, str, str]:
    raw = " ".join(str(query or "").split())
    selected = str(field or "all").casefold()
    if selected in {"all", ""}:
        match = re.match(r"^(?:lang|language):\s*(.+)$", raw, re.I)
        if match:
            selected = "language"
            raw = match.group(1).strip()
        else:
            match = re.match(r"^(?:bookshelf|shelf):\s*(.+)$", raw, re.I)
            if match:
                selected = "bookshelf"
                raw = match.group(1).strip()
    if selected == "language":
        folded = raw.casefold()
        canonical = LANGUAGE_SEARCH_CODES.get(folded) or normalize_language_tag(folded)
        server = LANGUAGE_SEARCH_NAMES.get(folded) or LANGUAGE_SEARCH_NAMES.get(canonical or "") or raw
        return server, "language", canonical or folded
    if selected in {"bookshelf", "category"}:
        return raw, "bookshelf", raw
    return raw, selected, raw


class GutenbergSession(ProviderSession):
    """Project Gutenberg OPDS session.

    The plugin requests only the OPDS page explicitly asked by the caller.
    For page N it follows Atom rel=next links at most N times; it never prefetches
    beyond the requested page or crawls the catalog.
    """

    def __init__(self, *, config: Any, diagnostics: Any, transport: Any = None, prepare_download=None, **kwargs: Any) -> None:
        super().__init__(descriptor=DESCRIPTOR, **kwargs)
        self.diagnostics = diagnostics
        self.transport = transport
        self.prepare_download = prepare_download
        timeout = float(
            self.options.get("timeout_seconds")
            or (
                config.request_timeout_seconds("gutenberg", self.credential_id)
                if hasattr(config, "request_timeout_seconds")
                else config.get("request_timeout_seconds", 20)
            )
        )
        self.opds_search_url = str(self.options.get("opds_search_url") or DEFAULT_OPDS_SEARCH_URL).strip()
        self.prefer_images = bool(self.options.get("prefer_images", True))
        self.max_download_bytes = int(self.options.get("max_download_bytes", 100 * 1024 * 1024))
        self.contact = self._normalize_contact(str(self.options.get("contact") or ""))
        user_agent = "cifereca-gutenberg/1.2.19"
        if self.contact:
            user_agent += f" (+{self.contact})"
        self.user_agent = user_agent
        self.client = HTTPX_TRANSPORT.client(producer="provider.gutenberg",
            timeout=timeout,
            follow_redirects=True,
            http2=False,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/atom+xml;profile=opds-catalog, application/atom+xml;q=0.9, application/xml;q=0.8, */*;q=0.2",
            },
        )
        self._page_urls = OrderedDict()
        self._detail_feed_cache = OrderedDict()
        self._page_cache_keys = 32
        self._detail_cache_entries = 64

    @staticmethod
    def _normalize_contact(value: str) -> str:
        value = " ".join(str(value or "").strip().split())
        if not value:
            return ""
        if "@" in value and "://" not in value and not value.lower().startswith("mailto:"):
            return "mailto:" + value
        return value

    def _require_contact(self) -> None:
        if not self.contact:
            _LOG.info("TRACE gutenberg request skipped reason=contact_missing")
            raise ProviderConfigurationError(
                "Project Gutenberg : configurez une adresse e-mail ou URL de contact pour le User-Agent OPDS."
            )
        if "\r" in self.contact or "\n" in self.contact:
            _LOG.info("TRACE gutenberg request skipped reason=contact_invalid")
            raise ProviderConfigurationError("Project Gutenberg : contact User-Agent invalide")

    def _diagnostic(self, *args: Any, **kwargs: Any) -> None:
        try:
            if self.diagnostics is not None:
                self.diagnostics.add(*args, **kwargs)
        except Exception:
            pass

    def connect(self) -> list[Account]:
        """Public OPDS connection, not a registered upstream reader.

        Explicit legacy connection keys may be kept by Core for options or
        identity isolation, but no Gutenberg session can attest a borrower.
        """
        self.connected = True
        self._accounts = []
        return self.accounts

    def close(self) -> None:
        self.client.close()
        self.connected = False

    @staticmethod
    def _text(node: ET.Element | None) -> str | None:
        if node is None:
            return None
        value = " ".join("".join(node.itertext()).split())
        return html.unescape(value) if value else None

    @staticmethod
    def _ebook_number(entry: ET.Element, *urls: str | None) -> str | None:
        values = [GutenbergSession._text(entry.find(f"{{{ATOM}}}id")), *urls]
        for value in values:
            if not value:
                continue
            match = _EBOOK_RE.search(str(value))
            if match:
                return match.group(1)
        return None

    @staticmethod
    def _safe_name(value: str, fallback: str = "gutenberg") -> str:
        return sanitize_filename_component(value, fallback)

    def _read_atom_feed(self, content, *, started):
        failure = None
        try:
            return parse_atom_catalogue(content)
        except CatalogueXMLParseError as exc:
            failure = exc.code
        _LOG.warning(
            "TRACE gutenberg parse failed bytes=%s reason=invalid_opds_feed", len(content),
        )
        self._diagnostic(
            "GUTENBERG", "OPDS parse", "error",
            duration_ms=int((time.perf_counter() - started) * 1000),
            detail={"bytes": len(content), "reason": "invalid_opds_feed"},
            level="detailed",
        )
        # Only malformed/unrelated XML is treated as an established
        # protocol outage. HTML and safety refusals never allow fallback.
        raise (_unavailable_opds_xml() if failure in ("malformed", "unexpected_root")
               else _unverified_html_opds())

    def _parse_feed(self, content: bytes, base_url: str) -> list[SearchResult]:
        started = time.perf_counter()
        feed = self._read_atom_feed(content, started=started)
        return self._parse_atom_entries(feed, base_url, byte_count=len(content), started=started)

    def _parse_atom_entries(self, feed, base_url, *, byte_count, started, warnings=None,
                            documentary=False):
        entries = feed.entries
        stats = {
            "entries": len(entries),
            "placeholder": 0,
            "without_epub": 0,
            "without_ebook_id": 0,
            "candidate_editions": 0,
            "detail_only": 0,
        }
        candidates: dict[str, list[dict[str, Any]]] = {}
        occurrences = Counter()
        for entry in entries:
            title = self._text(entry.find(f"{{{ATOM}}}title")) or "Sans titre"
            # Gutenberg returns a placeholder entry for no-result queries.
            if title.casefold() == "no records found.":
                stats["placeholder"] += 1
                continue
            authors = [self._text(a.find(f"{{{ATOM}}}name")) for a in entry.findall(f"{{{ATOM}}}author")]
            author = ", ".join(x for x in authors if x) or None
            description = description_element(entry.find(f"{{{ATOM}}}content")) or description_element(entry.find(f"{{{ATOM}}}summary"))
            # OPDS 1.2: atom:published is when the feed entry became
            # accessible, atom:updated is the entry's last revision. Neither
            # establishes the publication date of the described ebook.
            # Only an explicit dcterms:issued may populate published_at.
            issued = _attested_date(self._text(entry.find(f"{{{DCTERMS}}}issued")))
            if documentary:
                issued_nodes = entry.findall(f"{{{DCTERMS}}}issued")
                issued_values = {
                    _attested_date(self._text(node))
                    if not len(node) and not node.attrib else None
                    for node in issued_nodes
                }
                issued = (next(iter(issued_values))
                          if len(issued_values) == 1 and None not in issued_values
                          else None)
            entry_published = _attested_atom_timestamp(self._text(entry.find(f"{{{ATOM}}}published")))
            entry_updated = _attested_atom_timestamp(self._text(entry.find(f"{{{ATOM}}}updated")))
            language = normalize_language_tag(self._text(entry.find(f"{{{DCTERMS}}}language")))
            # Preserve the legacy scalar for existing local filters. Strong
            # evidence requires the entire selected entry declaration.
            language_nodes = entry.findall(f"{{{DCTERMS}}}language")
            language_proof = None
            if 1 <= len(language_nodes) <= 16:
                raw_tags = [(node.text or "").strip() for node in language_nodes]
                if all(not len(node) and not node.attrib
                       and len(tag) <= 128
                       and re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8}){0,8}", tag)
                       and normalize_language_tag(tag)
                       for node, tag in zip(language_nodes, raw_tags)):
                    language_proof = {
                        "languages": list(dict.fromkeys(normalize_language_tag(tag) for tag in raw_tags)),
                        "bibliography_evidence": {"languages": {
                            "raw_tags": raw_tags, "source": self.provider_id + ".opds",
                            "source_field": "dcterms.language", "scope": "OPDS",
                            "confidence": "explicit_record_field", "freshness": "search_response",
                        }},
                    }
            rights = self._text(entry.find(f"{{{ATOM}}}rights"))
            categories = [
                (html.unescape(str(category.attrib.get("term") or "").strip()), str(category.attrib.get("scheme") or ""))
                for category in entry.findall(f"{{{ATOM}}}category")
                if str(category.attrib.get("term") or "").strip()
            ]
            subjects = [term for term, scheme in categories if "LCSH" in scheme]
            bookshelves = [term for term, scheme in categories if "LCSH" not in scheme]

            thumbnail: str | None = None
            cover: str | None = None
            friendly: str | None = None
            detail_url: str | None = None
            epub_links: list[tuple[str, str]] = []
            link_shapes: list[tuple[str, str, str]] = []
            coordinate_urls: list[str] = []
            public_alternates: set[str] = set()
            direct_atom_links = set(entry.findall(f"{{{ATOM}}}link"))
            # OPDS is Atom-based, but be tolerant of servers that serialize link
            # elements with a different/no namespace.  The semantic attributes
            # (rel/type/href) are what matter here.
            links = [node for node in entry.iter() if str(node.tag).split("}")[-1] == "link"]
            for link in links:
                href = html.unescape(str(link.attrib.get("href") or "").strip())
                if not href:
                    continue
                rel = str(link.attrib.get("rel") or "").strip()
                if documentary and ("thumbnail" in rel.casefold()
                                    or rel.casefold() in _COVER_IMAGE):
                    # Only the strict direct-entry image reader below may
                    # resolve these links for a documentary observation.
                    continue
                href = urljoin(base_url, href)
                typ = str(link.attrib.get("type") or "").split(";", 1)[0].strip().lower()
                link_title = str(link.attrib.get("title") or "")
                href_lower = href.lower()
                is_epub_mime = typ in {"application/epub+zip", "application/epub"}
                is_epub_href = bool(re.search(r"\.epub(?:3)?(?:[./?]|$)", href_lower))
                is_acquisition = "acquisition" in rel.casefold()
                if len(link_shapes) < 12:
                    link_shapes.append((rel or "<none>", typ or "<none>", _safe_url(href)))
                # MIME is authoritative.  If a server uses a generic MIME, accept
                # an EPUB-looking URL only when the relation is acquisition-like.
                if rel.casefold().startswith(_EPUB_REL) and (is_epub_mime or is_epub_href):
                    epub_links.append((href, link_title))
                    coordinate_urls.append(href)
                elif "thumbnail" in rel.casefold():
                    if urlsplit(href).scheme in {"http", "https"}:
                        thumbnail = thumbnail or href
                elif rel.casefold() in {"http://opds-spec.org/image", "https://opds-spec.org/image", "http://opds-spec.org/cover", "https://opds-spec.org/cover"}:
                    if urlsplit(href).scheme in {"http", "https"}:
                        cover = cover or href
                elif rel == "alternate" and typ in {"text/html", "application/xhtml+xml", ""}:
                    friendly = friendly or href
                    coordinate_urls.append(href)
                    # Only direct Atom declarations can attest a web link.
                    if link in direct_atom_links:
                        public_alternates.add(href)
                elif rel == "subsection" and re.search(r"/ebooks/\d+\.opds(?:[/?]|$)", href, re.I):
                    detail_url = detail_url or href
                    coordinate_urls.append(href)

            ebook_no = self._ebook_number(entry, friendly, detail_url, *(href for href, _ in epub_links))
            # Durable admission requires the record's own exact identifier.
            # Count even entries that the legacy acquisition parser discards.
            id_nodes = entry.findall(f"{{{ATOM}}}id")
            title_nodes = entry.findall(f"{{{ATOM}}}title")
            own_id = self._text(id_nodes[0]) if len(id_nodes) == 1 and not len(id_nodes[0]) else None
            exact_id = re.fullmatch(
                r"(?:urn:gutenberg:|https?://www\.gutenberg\.org/ebooks/)([0-9]{1,20})",
                own_id or "",
            )
            if exact_id:
                occurrences[exact_id.group(1)] += 1
            own_coordinates = (
                exact_id is not None and exact_id.group(1) == ebook_no
                and len(title_nodes) == 1 and self._text(title_nodes[0]) is not None
                and not len(title_nodes[0])
                and all(m.group(1) == ebook_no
                        for url in coordinate_urls
                        for m in _EBOOK_RE.finditer(url))
            )
            if not epub_links and not detail_url:
                stats["without_epub"] += 1
                _LOG.debug(
                    "TRACE gutenberg entry without-epub title=%r links=%s",
                    title[:120], link_shapes,
                )
                continue
            if not ebook_no:
                stats["without_ebook_id"] += 1
                continue
            if epub_links:
                stats["candidate_editions"] += 1
            else:
                stats["detail_only"] += 1

            def epub_rank(item: tuple[str, str]) -> tuple[int, int]:
                href, label = item
                text = (href + " " + label).casefold()
                with_images = "images" in text and "noimages" not in text and "no images" not in text
                epub3 = ".epub3" in text or "epub3" in text
                if self.prefer_images:
                    return (2 if with_images else 0, 1 if epub3 else 0)
                return (2 if not with_images else 0, 1 if epub3 else 0)

            acquisition = None
            if epub_links:
                acquisition, _label = max(epub_links, key=epub_rank)
            candidates.setdefault(ebook_no, []).append({
                "title": title,
                "public_coordinates": own_coordinates,
                "observed_friendly": (
                    next(iter(public_alternates)) if len(public_alternates) == 1 else None
                ),
                "author": author,
                "description": description,
                "published": issued,
                "opds_entry_published": entry_published,
                "opds_entry_updated": entry_updated,
                "language": language,
                "language_proof": language_proof,
                "rights": rights,
                "subjects": subjects,
                "documentary_subjects": _documentary_subjects(entry) if documentary else [],
                "bookshelves": bookshelves,
                "thumbnail": thumbnail or cover,
                "documentary_thumbnail": (
                    _documentary_cover(entry, feed.xml_base, base_url, ebook_no)
                    if documentary and own_coordinates else None),
                "cover_origin": "opds_thumbnail" if thumbnail else ("opds_image" if cover else "unavailable"),
                "friendly": friendly or f"https://www.gutenberg.org/ebooks/{ebook_no}",
                "download": acquisition,
                "detail_url": detail_url,
            })

        rows: list[SearchResult] = []
        for ebook_no, editions in candidates.items():
            # The OPDS feed may expose image/no-image editions as separate entries.
            # Pick the edition whose URL matches the user's preference.
            editions.sort(
                key=lambda row: (
                    int("images" in str(row.get("download") or "").casefold() and "noimages" not in str(row.get("download") or "").casefold()),
                    int("epub3" in str(row.get("download") or "").casefold()),
                ),
                reverse=self.prefer_images,
            )
            row = dict(editions[0])
            if documentary and (
                    len(editions) != 1 or occurrences[ebook_no] != 1
                    or not row["public_coordinates"]):
                if warnings is not None:
                    warnings.append("partial_results : notice OPDS exacte non qualifiée")
                continue
            if not row.get("thumbnail"):
                sibling = next((edition for edition in editions if edition.get("thumbnail")), None)
                if sibling:
                    row["thumbnail"] = sibling["thumbnail"]
                    row["cover_origin"] = "opds_other_edition"
            rows.append(SearchResult(
                id=f"gutenberg:{ebook_no}",
                record_id=ebook_no,
                docbase="GUTENBERG",
                medium="digital",
                title=str(row["title"]),
                author=row["author"],
                type="Livre numérique",
                format="EPUB",
                publisher="Project Gutenberg",
                published_at=row["published"],
                description=row["description"],
                thumbnail_url=row["thumbnail"],
                friendly_url=row["friendly"],
                scenario="OPDS",
                source_provider=self.provider_id,
                source_credential=self.credential_id,
                download_url=(str(row["download"]) if row.get("download") else None),
                content_type="ebook",
                source_collection="Project Gutenberg",
                # Public availability is not user ownership.  Gutenberg entries
                # stay directly downloadable, but must not be mirrored as remote_owned.
                owned=False,
                downloadable=True,
                metadata={
                    "language": row["language"],
                    # Never borrow language evidence from a sibling edition
                    # (including the sibling used for a missing thumbnail).
                    **(row["language_proof"] or {}),
                    "rights": row["rights"],
                    # Keep provenance distinct and never fabricate a print
                    # edition's year from the Atom feed update timestamp.
                    **({"publication_date_evidence": "opds.dcterms.issued"}
                       if row.get("published") else {}),
                    **({"opds_entry_published": row["opds_entry_published"]}
                       if row.get("opds_entry_published") else {}),
                    **({"opds_entry_updated": row["opds_entry_updated"]}
                       if row.get("opds_entry_updated") else {}),
                    "subjects": list(row["subjects"]),
                    "bookshelves": list(row.get("bookshelves") or []),
                    "opds_detail_url": row.get("detail_url"),
                    "cover_source": row["cover_origin"],
                    **({
                        "catalog_cover": {
                            "url": row["thumbnail"],
                            "source": f"gutenberg.{row['cover_origin']}",
                            "evidence_id": f"gutenberg:{ebook_no}",
                            "evidence_strength": (
                                100 if row["cover_origin"] == "opds_thumbnail"
                                else 90 if row["cover_origin"] == "opds_image"
                                else 80
                            ),
                        }
                    } if row.get("thumbnail") else {}),
                },
            ))
            if documentary:
                # No sibling image, delivery locator, account, rights or
                # inferred publisher. Keep only facts from this entry.
                offer = rows[-1]
                metadata = dict(row["language_proof"] or {})
                if row["documentary_subjects"]:
                    metadata["subjects"] = list(row["documentary_subjects"])
                web = row["observed_friendly"]
                if web != f"https://www.gutenberg.org/ebooks/{ebook_no}":
                    web = None
                if web is not None:
                    metadata["public_url_evidence"] = (
                        self.provider_id + ".public_search_record_identifier"
                    )
                rows[-1] = replace(
                    offer, source_collection="public_catalog",
                    publisher=None, description=None,
                    thumbnail_url=row["documentary_thumbnail"],
                    friendly_url=web, download_url=None, downloadable=False,
                    owned=False, metadata=metadata,
                )
        if warnings is not None and (
            stats["without_epub"] or stats["without_ebook_id"]
            or (stats["placeholder"] and stats["entries"] != 1)
        ):
            warnings.append("partial_results : entrées OPDS non qualifiées")
        duplicate_editions = max(0, stats["candidate_editions"] - len(candidates))
        duration_ms = int((time.perf_counter() - started) * 1000)
        detail = {
            **stats,
            "covers_available": sum(bool(row.thumbnail_url) for row in rows),
            "covers_unavailable": sum(not row.thumbnail_url for row in rows),
            "unique_books": len(candidates),
            "duplicate_editions": duplicate_editions,
            "rows": len(rows),
            "bytes": byte_count,
            "base_url": _safe_url(base_url),
        }
        _LOG.info(
            "TRACE gutenberg parse end entries=%s candidate_editions=%s detail_only=%s unique_books=%s rows=%s without_epub=%s placeholder=%s duplicates=%s dt_ms=%s",
            stats["entries"], stats["candidate_editions"], stats["detail_only"], len(candidates), len(rows),
            stats["without_epub"], stats["placeholder"], duplicate_editions, duration_ms,
        )
        _LOG.debug(
            "TRACE gutenberg parse sample=%s",
            [(row.record_id, row.title, _safe_url(str(row.download_url or ""))) for row in rows[:5]],
        )
        self._diagnostic(
            "GUTENBERG", "OPDS parse", "ok",
            duration_ms=duration_ms, detail=detail, level="detailed",
        )
        return rows

    @staticmethod
    def _next_page_url(content: bytes, base_url: str) -> str | None:
        # Keep the historical direct-call facade; search shares a feed instead.
        failure = None
        try:
            feed = parse_atom_catalogue(content)
        except CatalogueXMLParseError as exc:
            failure = exc.code
        if failure is not None:
            raise (_unavailable_opds_xml() if failure in ("malformed", "unexpected_root")
                   else _unverified_html_opds())
        return GutenbergSession._next_page_from_atom(feed, base_url)

    @staticmethod
    def _next_page_from_atom(feed, base_url: str) -> str | None:
        # Restrict the destination to the exact request origin, preserving
        # the provider's existing raw link length and entity handling.
        origin = catalogue_url_origin(base_url)
        if origin is None:
            raise ProviderError("Project Gutenberg : opds_next_link_unverified")

        def resolve(raw):
            href = html.unescape(raw)
            if len(href) > 2048:
                return None
            return resolve_catalogue_link(
                base_url, href, accept=lambda value: catalogue_url_origin(value) == origin,
            )

        decision = catalogue_next(
            (link.href for link in feed.links if link.rel.strip().casefold() == "next"),
            resolve=resolve,
        )
        if decision.state == "invalid":
            raise ProviderError("Project Gutenberg : opds_next_link_unverified")
        if decision.state == "ambiguous":
            raise ProviderError("Project Gutenberg : opds_next_link_ambiguous")
        return decision.url

    @staticmethod
    def _field_filter(rows: list[SearchResult], query: str, field: str) -> list[SearchResult]:
        field = str(field or "all").lower()
        if field in {"all", ""}:
            return rows
        if field == "isbn":
            # Gutenberg's OPDS catalog does not expose ISBN as a stable search field.
            return []
        terms = [part.casefold() for part in query.split() if part]
        filtered: list[SearchResult] = []
        for item in rows:
            if field == "title":
                haystack = item.title
            elif field == "author":
                haystack = item.author or ""
            elif field == "subject":
                haystack = " ".join(str(v) for v in item.metadata.get("subjects", []))
            elif field == "bookshelf":
                haystack = " ".join(str(v) for v in (item.metadata.get("bookshelves", []) or item.metadata.get("subjects", [])))
            elif field == "language":
                language = str(item.metadata.get("language") or "")
                if language and normalize_language_tag(language) == normalize_language_tag(query):
                    filtered.append(item)
                continue
            else:
                return rows
            folded = haystack.casefold()
            if all(term in folded for term in terms):
                filtered.append(item)
        return filtered

    def _page_cache(self, query: str) -> list[str | None]:
        key=(self.opds_search_url, query.casefold())
        rows=self._page_urls.get(key)
        if rows is None:
            rows=[]; self._page_urls[key]=rows
        else:
            self._page_urls.move_to_end(key)
        while len(self._page_urls)>self._page_cache_keys: self._page_urls.popitem(last=False)
        return rows

    @staticmethod
    def _remember_page(rows: list[str | None], index: int, url: str | None) -> None:
        while len(rows)<=index: rows.append(None)
        if url: rows[index]=url

    def _detail_feed(self, url: str) -> tuple[bytes,str]:
        cached=self._detail_feed_cache.get(url)
        if cached is not None:
            self._detail_feed_cache.move_to_end(url); return cached
        with self.client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
            response.raise_for_status()
            value = (_bounded_opds_body(response, _invalid_detail_opds), str(response.url))
        self._detail_feed_cache[url]=value
        while len(self._detail_feed_cache)>self._detail_cache_entries: self._detail_feed_cache.popitem(last=False)
        return value

    @staticmethod
    def _detail_cover(content: bytes, base_url: str) -> str | None:
        try: root=_detail_atom_root(content)
        except CatalogueXMLParseError: return None
        image=None
        for link in root.iter():
            if str(link.tag).split('}')[-1] != 'link': continue
            rel=str(link.attrib.get('rel') or '').casefold(); href=str(link.attrib.get('href') or '').strip()
            if not href: continue
            resolved=urljoin(base_url,href); parsed=urlsplit(resolved)
            if parsed.scheme not in {'http','https'}: continue
            if 'thumbnail' in rel: return resolved
            if rel in {'http://opds-spec.org/image','https://opds-spec.org/image','http://opds-spec.org/cover','https://opds-spec.org/cover'}: image=image or resolved
        return image

    def search(self, query: str, scope: str = "all", page: int = 0, field: str = "all") -> list[SearchResult]:
        warnings = []
        self.last_search_warnings = warnings
        return self._search_page(query, scope, page, field, warnings=warnings)

    def search_with_response_facets(
        self, query: str, scope: str = "all", *, field: str = "all",
        content_types: tuple[str, ...] = (),
    ) -> ProviderSearchResponse:
        """One anonymous descriptive page; the ordinary offer API is unchanged."""
        # Closed reasons only: never record a credential, contact, query or URL.
        reason = None
        if not self.connected:
            reason = "not_connected"
        elif self.credential_id != "__public__":
            reason = "not_public_singleton"
        elif type(self.credentials) is not dict or self.credentials:
            reason = "credentials_present"
        elif type(self._accounts) is not list or self._accounts:
            reason = "accounts_present"
        elif self.opds_search_url != DEFAULT_OPDS_SEARCH_URL:
            reason = "noncanonical_endpoint"
        if reason is not None:
            _LOG.info("TRACE gutenberg documentary search skipped reason=%s", reason)
            return ProviderSearchResponse([], partial=True)
        warnings = []
        self.last_search_warnings = warnings
        # The CoreUI Format facet sends the file-format family "epub",
        # not the legacy media category "ebook". Match either explicitly;
        # unsupported requested formats are not an authoritative zero.
        if (type(content_types) not in (tuple, list, set, frozenset)
                or any(type(value) is not str or not 0 < len(value) <= 80
                       for value in content_types)):
            raise ProviderCapabilityError("Project Gutenberg : unsupported_content_type")
        requested = {value.casefold() for value in content_types}
        supported = {"epub", "ebook"}
        if requested - supported:
            warnings.append(
                "partial_results : formats demandés non pris en charge par Gutenberg"
            )
        if requested and not requested & supported:
            return ProviderSearchResponse([], partial=True, catalogue_complete=False)
        # Core uses the catalogue-only scope for ownerless sessions.
        if scope == "catalog":
            scope = "all"
        rows = self._search_page(query, scope, 0, field, warnings=warnings,
                                 documentary=True)
        return ProviderSearchResponse(
            rows, partial=bool(warnings), catalogue_complete=False,
            public_notices=tuple(PublicSearchNotice(row) for row in rows),
        )

    def _search_page(self, query, scope, page, field, *, warnings, documentary=False):
        if type(field) is not str or field.strip().casefold() not in DESCRIPTOR.search_capabilities.fields:
            raise ProviderCapabilityError("Project Gutenberg : unsupported_field")
        if type(scope) is not str or scope.strip().casefold() not in DESCRIPTOR.search_capabilities.scopes:
            raise ProviderCapabilityError("Project Gutenberg : unsupported_scope")
        if type(page) is not int or not 0 <= page < MAX_REQUESTED_PAGES:
            # Validate even an otherwise empty/too-short query: no malformed
            # page may be misreported as a successful empty search.
            raise ProviderCapabilityError("Project Gutenberg : invalid_page")
        # Gutenberg's local field parser previously stringified arbitrary
        # objects before deciding that a short search had no results.
        if query is None:
            query = ""
        if (type(query) is not str or len(query) > 2048
                or any(category(ch) in {"Cc", "Cf", "Cs"} for ch in query)):
            raise ProviderCapabilityError("Project Gutenberg : invalid_query")
        query, field, filter_query = _search_facet(query, field)
        if len(query) < 2:
            # A skipped one-letter query is not evidence of zero hits at
            # Gutenberg. Keep empty-input clearing silent for the UI.
            if query.strip():
                warnings.append(
                    "partial_results : requête trop courte ; Gutenberg non interrogé"
                )
            _LOG.info("TRACE gutenberg search skipped reason=query-too-short query_len=%s", len(query))
            return []
        self._require_contact(); started = time.perf_counter(); rows_cache=self._page_cache(query)
        cached_indexes=[i for i,u in enumerate(rows_cache) if u and i<=page]
        if cached_indexes:
            page_index=max(cached_indexes); current_url=rows_cache[page_index]; params=None
        else:
            page_index=0; current_url=self.opds_search_url; params={"query": query}
        response=None
        while page_index <= page:
            endpoint = _safe_url(current_url)
            _LOG.info("TRACE gutenberg search page begin endpoint=%s query_len=%s scope=%s field=%s requested_page=%s hop=%s",endpoint, len(query), scope, field, page, page_index)
            try:
                # The former Client.get() buffered the entire upstream
                # response before any XML safety check. Bound raw bytes while
                # the socket is open; refuse compression rather than letting
                # httpx inflate an unbounded chunk before our byte budget.
                with self.client.stream(
                    "GET", current_url, params=params,
                    headers={"Accept-Encoding": "identity"},
                ) as response:
                    response.raise_for_status()
                    content = _bounded_opds_body(response, _unavailable_opds_xml)
                    response_url = str(response.url)
            except httpx.HTTPError as exc:
                elapsed_ms = int((time.perf_counter() - started) * 1000); status = getattr(getattr(exc, "response", None), "status_code", None)
                self._diagnostic("GUTENBERG", "OPDS search", "error", duration_ms=elapsed_ms,detail={"endpoint": endpoint, "status": status, "error": type(exc).__name__, "requested_page": page})
                # Typed and stable public status: no upstream body, URI or
                # httpx request representation is allowed in this exception.
                code = (
                    "auth_required" if status == 401 else
                    "access_denied" if status == 403 else
                    "rate_limited" if status == 429 else
                    "service_unavailable"
                )
                failure = ProviderError(
                    f"Project Gutenberg : recherche OPDS indisponible ({code})"
                )
                # The public Core fallback accepts only a built-in, exact
                # machine code; it must never infer an outage from an HTTP
                # 401/403, generic 400, upstream text or exception repr.
                if status == 401:
                    failure.code = "search_authentication_required"
                elif status == 403:
                    failure.code = "search_access_denied"
                elif (status is None or type(status) is int
                      and (status in {408, 429} or status >= 500)):
                    failure.code = "search_temporarily_unavailable"
                    failure.retryable = False  # No second equivalent GET.
                raise failure from None
            parse_started = time.perf_counter()
            feed = self._read_atom_feed(content, started=parse_started)
            self._remember_page(rows_cache,page_index,response_url)
            try:
                next_url=self._next_page_from_atom(feed,response_url)
            except ProviderError:
                if page_index != page:
                    raise
                # Current page remains descriptive evidence. Never follow or
                # certify a broken next declaration, nor discard valid rows.
                warnings.append(
                    "partial_results : pagination OPDS non vérifiée"
                )
                next_url=None
            if next_url: self._remember_page(rows_cache,page_index+1,next_url)
            if page_index == page: break
            if not next_url:
                # This proves only that the *requested OPDS page* does not
                # exist. For a specialized field, earlier pages were never
                # exhaustively searched for a matching author/subject/etc.
                if field not in ("all", ""):
                    warnings.append(
                        "partial_results : filtre local limité à la page OPDS demandée"
                    )
                self._diagnostic("GUTENBERG", "OPDS pagination", "ok",detail={"requested_page": page, "last_available_page": page_index}, level="detailed")
                return []
            current_url=next_url; params=None; page_index+=1
        assert response is not None
        if documentary and catalogue_url_origin(response_url) != catalogue_url_origin(DEFAULT_OPDS_SEARCH_URL):
            warnings.append("partial_results : origine OPDS publique non qualifiée")
            return []
        parsed = self._parse_atom_entries(
            feed, response_url, byte_count=len(content), started=parse_started,
            warnings=warnings, documentary=documentary,
        )
        rows = self._field_filter(parsed, filter_query, field)
        duration_ms = int((time.perf_counter() - started) * 1000)
        if field not in ("all", ""):
            # Filters are applied *after* obtaining one requested OPDS page.
            # Zero rows here are not evidence that the entire corpus lacks
            # a matching author, subject, bookshelf or language.
            warnings.append(
                "partial_results : filtre local limité à la page OPDS demandée"
            )
        self._diagnostic("GUTENBERG", "OPDS search", "ok", duration_ms=duration_ms,detail={"results": len(rows), "parsed_results": len(parsed), "query_len": len(query), "field": field, "page": page},level="detailed")
        return rows

    def _epub_candidates(self, content: bytes, base_url: str) -> list[tuple[str, str]]:
        failed = False
        try:
            root = _detail_atom_root(content)
        except CatalogueXMLParseError:
            failed = True
        if failed:
            raise _invalid_detail_opds()
        rows: list[tuple[str, str]] = []
        for link in root.iter():
            if str(link.tag).split("}")[-1] != "link":
                continue
            href = html.unescape(str(link.attrib.get("href") or "").strip())
            if not href:
                continue
            href = urljoin(base_url, href)
            rel = str(link.attrib.get("rel") or "").strip().casefold()
            typ = str(link.attrib.get("type") or "").split(";", 1)[0].strip().lower()
            label = str(link.attrib.get("title") or "")
            href_lower = href.lower()
            is_epub_mime = typ in {"application/epub+zip", "application/epub"}
            is_epub_href = bool(re.search(r"\.epub(?:3)?(?:[./?]|$)", href_lower))
            if rel.startswith(_EPUB_REL) and (is_epub_mime or is_epub_href):
                rows.append((href, label))
        return rows

    def _resolve_epub_url(self, item: SearchResult) -> str:
        cached = str(item.metadata.get("resolved_epub_url") or "").strip()
        if cached:
            return cached
        direct = str(item.download_url or "").strip()
        if direct:
            return direct
        detail_url = str(item.metadata.get("opds_detail_url") or "").strip()
        if not detail_url:
            raise ProviderError("Project Gutenberg : feed OPDS détaillé absent")
        self._require_contact()
        started = time.perf_counter()
        _LOG.info(
            "TRACE gutenberg detail begin record_id=%s url=%s",
            item.record_id, _safe_url(detail_url),
        )
        try:
            content, response_url = self._detail_feed(detail_url)
        except httpx.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            code = (
                "auth_required" if status == 401 else
                "access_denied" if status == 403 else
                "rate_limited" if status == 429 else
                "service_unavailable"
            )
            _LOG.warning(
                "TRACE gutenberg detail failed status=%s reason=%s dt_ms=%s",
                status if type(status) is int else None, code,
                int((time.perf_counter() - started) * 1000),
            )
            raise ProviderError(f"Project Gutenberg : détail OPDS indisponible ({code})") from None
        candidates = self._epub_candidates(content, response_url)
        if not candidates:
            _LOG.warning(
                "TRACE gutenberg detail no-epub record_id=%s bytes=%s dt_ms=%s",
                item.record_id, len(content), int((time.perf_counter() - started) * 1000),
            )
            raise ProviderError("Project Gutenberg : aucun EPUB dans le feed détaillé")

        def rank(value: tuple[str, str]) -> tuple[int, int]:
            href, label = value
            text = (href + " " + label).casefold()
            with_images = "images" in text and "noimages" not in text and "no images" not in text
            epub3 = ".epub3" in text or "epub3" in text
            if self.prefer_images:
                return (2 if with_images else 0, 1 if epub3 else 0)
            return (2 if not with_images else 0, 1 if epub3 else 0)

        resolved, _label = max(candidates, key=rank)
        item.metadata["resolved_epub_url"] = resolved
        item.download_url = resolved
        _LOG.info(
            "TRACE gutenberg detail resolved record_id=%s candidates=%s url=%s dt_ms=%s",
            item.record_id, len(candidates), _safe_url(resolved), int((time.perf_counter() - started) * 1000),
        )
        return resolved

    def holdings(self, item: SearchResult, search_terms: str = "") -> ItemDetail:
        thumbnail=item.thumbnail_url
        detail_url=str(item.metadata.get("opds_detail_url") or "").strip()
        if not thumbnail and detail_url:
            try:
                content,base_url=self._detail_feed(detail_url); thumbnail=self._detail_cover(content,base_url)
                if thumbnail: item.thumbnail_url=thumbnail
            except (httpx.HTTPError, ProviderError):
                pass
        return ItemDetail(
            record_id=item.record_id,
            docbase=item.docbase,
            title=item.title,
            author=item.author,
            type=item.type,
            year=item.published_at,
            thumbnail_url=thumbnail,
            availability_status="available",
            availability_label="Téléchargement libre",
            holdings=[],
            source_provider=self.provider_id,
            source_credential=self.credential_id,
        )

    def acquisition_offers(self, item: SearchResult) -> list[AcquisitionOffer]:
        url = self._resolve_epub_url(item)
        return [AcquisitionOffer(
            offer_id=f"gutenberg:{item.record_id}",
            media_type="ebook",
            format="epub",
            drm="none",
            source_kind="http",
            source={
                "url": url,
                "headers": {
                    "User-Agent": self.user_agent,
                    "Accept": "application/epub+zip, application/octet-stream;q=0.5, */*;q=0.2",
                },
                "max_bytes": self.max_download_bytes,
                "allowed_content_types": (
                    "application/epub+zip",
                    "application/octet-stream",
                    "application/zip",
                ),
                "expected_format": "epub",
                "overwrite": True,
            },
            priority=20,
            metadata={"rights": item.metadata.get("rights"), "provider": "gutenberg"},
        )]

    def download_direct(self, item: SearchResult, target_dir: Path) -> tuple[Path, str]:
        self._require_contact()
        fetch = (self.prepare_download(target_dir) if self.prepare_download is not None
                 else getattr(self.transport, "fetch", None))
        if not callable(fetch):
            raise ProviderConfigurationError("Project Gutenberg : transport HTTP indisponible")
        offer = self.acquisition_offers(item)[0]
        url = str(offer.source.get("url") or "")
        started = time.perf_counter()
        _LOG.info(
            "TRACE gutenberg download begin record_id=%s url=%s",
            item.record_id, _safe_url(url),
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{self._safe_name(item.title)[:145]}_{self._safe_name(item.record_id)[:20]}.epub"
        path = target_dir / filename
        try:
            source = dict(offer.source, overwrite=False, redirect_policy="same_origin")
            path = Path(fetch(source, path))
        except Cancelled:
            raise
        except Exception as exc:
            _LOG.warning(
                "TRACE gutenberg download failed record_id=%s exception=%s dt_ms=%s error=%s",
                item.record_id, type(exc).__name__, int((time.perf_counter() - started) * 1000), exc,
            )
            if isinstance(exc, ProviderError):
                raise
            raise ProviderError(f"Project Gutenberg : téléchargement EPUB indisponible ({exc})") from exc
        duration_ms = int((time.perf_counter() - started) * 1000)
        size = path.stat().st_size
        _LOG.info(
            "TRACE gutenberg download end record_id=%s path=%s bytes=%s dt_ms=%s",
            item.record_id, path.name, size, duration_ms,
        )
        self._diagnostic(
            "GUTENBERG", "EPUB download", "ok", duration_ms=duration_ms,
            detail={"bytes": size, "record_id": item.record_id, "transport": "transport.http"},
            level="detailed",
        )
        return path, url


class GutenbergPlugin(ProviderPlugin):
    descriptor = DESCRIPTOR

    def __init__(self) -> None:
        self._plugin_config: dict[str, Any] = {}
        self._prepare_download = None

    def activate(self, context: Any) -> "GutenbergPlugin":
        self._plugin_config = dict(getattr(context, "config", {}) or {})
        self._prepare_download = context.broker("http.public_download")
        if not callable(self._prepare_download):
            raise ProviderConfigurationError("Project Gutenberg : transport HTTP requis")
        return self

    def create_session(
        self,
        *,
        credential_id: str,
        label: str,
        credentials: dict[str, Any],
        options: dict[str, Any],
        config: Any,
        storage: Any,
        diagnostics: Any,
    ) -> ProviderSession:
        merged_options = dict(self._plugin_config)
        merged_options.update(options or {})
        return GutenbergSession(
            credential_id=credential_id,
            label=label,
            credentials=credentials,
            options=merged_options,
            config=config,
            diagnostics=diagnostics,
            prepare_download=self._prepare_download,
        )


PLUGIN = GutenbergPlugin()
