"""Pure BiblioAccess tenant 1409 notice coordinates; no session or transport."""
from __future__ import annotations

import re
from urllib.parse import unquote, urljoin, urlsplit

BOOK_HOST = "www.biblioaccess.com"
TENANT = "1409"
_BOOK_PATH = re.compile(r"^/1409/Catalog/Book/([0-9]{1,18})(?:/[^/?#]*)?/?$")


def _parts(url: str):
    if type(url) is not str or not url or url != url.strip():
        return None
    if any(ch.isspace() or ord(ch) < 32 or ch == "\\"
           or ord(ch) == 127 for ch in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.hostname != BOOK_HOST
                or parts.port not in (None, 443) or parts.username is not None
                or parts.password is not None or parts.fragment):
            return None
        return parts
    except ValueError:
        return None


def book_id_from_url(url: str) -> str | None:
    """Notice identifier only; never a loan ID or an entitlement."""
    parts = _parts(url)
    if parts is None or parts.query:
        return None
    match = _BOOK_PATH.fullmatch(parts.path)
    if match is None:
        return None
    # The optional slug is descriptive, but may not change the exact
    # route or book coordinate after URL/server decoding. Accept ordinary
    # UTF-8 escapes in a slug, not a second layer of escaping, encoded
    # separators, matrix parameters, dot segments or acquisition files.
    slug = parts.path[len("/1409/Catalog/Book/") + len(match.group(1)):].strip("/")
    if re.search(r"%(?![0-9a-fA-F]{2})", slug):
        return None
    try:
        decoded = unquote(slug, errors="strict")
    except UnicodeError:
        return None
    if (decoded in {".", ".."}
            or any(ch in "/\\?#;%" or ord(ch) < 32 or ord(ch) == 127 for ch in decoded)
            or decoded.casefold().endswith((".acsm", ".lcpl", ".epub", ".pdf", ".zip"))):
        return None
    return match.group(1)


def public_numilog_cover_url(src: object, *, catalogue: bool = False) -> str | None:
    """Observed public CDN image families; the MyLoans default stays exact."""
    size = r"(?:GRANDE|TRESGRANDE)" if catalogue else r"GRANDE"
    if type(src) is str and re.fullmatch(
            r"https://couverture\.numilog\.com/[A-Za-z0-9_-]{1,128}_" + size + r"\.jpg", src):
        return src
    return None


def public_catalogue_cover_url(page_url: str, src: object) -> str | None:
    """Only observed public image families; resolve against this response."""
    if (type(src) is not str or not 0 < len(src) <= 512
            or not src.isascii()
            or any(ord(ch) < 33 or ord(ch) == 127 or ch == "\\" for ch in src)):
        return None
    if public_numilog_cover_url(src, catalogue=True):
        return src
    try:
        raw = urlsplit(src)
        if any(part in {".", ".."} for part in raw.path.split("/")):
            return None
        uri = urljoin(page_url, src)
        parts = _parts(uri)
        if (parts is None or parts.query or len(uri) > 512
                or not re.fullmatch(r"/1409/Covers/[A-Za-z0-9_-]{1,200}\.(?:jpe?g|png|gif|webp)",
                                    parts.path, re.I)):
            return None
        return uri
    except (ValueError, UnicodeError):
        return None
