"""Structural discovery of book links on BiblioAccess 1409 MyLoans HTML.

This is deliberately NOT a loan parser: other book links may appear in menus,
recommendations, or a public landing page. A candidate is neither an
entitlement nor evidence of an authenticated borrower. No network access.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit

from biblioaccess_scraping_coordinates import book_id_from_url
from biblioaccess_delivery_url import classify_loan_delivery

MY_LOANS_URL = "https://www.biblioaccess.com/1409/Catalog/MyLoans"
MAX_HTML_BYTES = 256 * 1024
MAX_ANCHORS = 512
MAX_CANDIDATES = 128
MAX_LOAN_ROWS = 128
_MAX_TEXT = 512
_ROW_CLASS = re.compile(r"JSProductRow-([0-9]{1,18})")
_PAGINATION_CLASSES = frozenset({
    "pagination", "pager", "paging", "load-more", "loadmore",
    "next-page", "nextpage",
})
_PAGE_QUERY = re.compile(r"(?:^|&)(?:page|p|pageindex|offset)=[0-9]+(?:&|$)", re.I)
_IMAGE_EXT = re.compile(r"\.(?:jpe?g|png|gif|webp)$", re.I)
_MAX_ROW_IMAGES = 8


def _public_same_tenant_cover(src: object) -> str | None:
    """Accept only an exact book-anchor image on the observed 1409 host.

    A relative cover is resolved against the already observed MyLoans page,
    never a guessed CDN or a rewritten entitlement. HTTP, other tenants,
    signed URLs and unknown image endpoints are not an image attestation.
    """
    if (type(src) is not str or not 0 < len(src) <= 1024
            or src != src.strip()
            or any(ord(ch) < 33 or ord(ch) == 127 or ch == "\\" for ch in src)):
        return None
    try:
        uri = urljoin(MY_LOANS_URL, src)
        parsed = urlsplit(uri)
        # #8154: observed MyLoans Book anchors use this public Numilog CDN.
        # Admit only the documented image family, not arbitrary CDN paths.
        if parsed.netloc == "couverture.numilog.com":
            if (src.startswith("https://") and parsed.scheme == "https"
                    and not parsed.query and not parsed.fragment
                    and re.fullmatch(r"/[A-Za-z0-9_-]{1,128}_GRANDE\.jpg", parsed.path)):
                return uri
            return None
        if (len(uri) > 1024 or parsed.scheme != "https"
                or parsed.hostname != "www.biblioaccess.com"
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443)
                or parsed.query or parsed.fragment or "%" in parsed.path
                or not _IMAGE_EXT.search(parsed.path)
                or any(part in ("account", "fulfillment", "myloans", "download")
                       for part in parsed.path.casefold().split("/"))):
            return None
        return uri
    except (ValueError, TypeError):
        return None


class LoanPageError(ValueError):
    """Stable structural error codes, never include HTML or links."""


@dataclass(frozen=True)
class ObservedLoanRow:
    """Positive row structure, NOT an entitlement or authoritative loan ID.

    The template product reference and the catalog book ID are independent.
    A signed ACSM URL is ephemeral and never crosses into a Core Loan or log.
    """
    product_ref: str = field(repr=False)
    book_id: str = field(repr=False)
    title: str = field(repr=False)
    due_at_local: str = field(repr=False)
    acsm_offer_present: bool = False
    # Closed provider-owned kind. A PNB /do is an offer, not confirmed ACSM.
    delivery_kind: str | None = None
    # Memory-only exact action URL from an authenticated MyLoans response.
    # The token is never repr()'d, persisted, or attached to a Core Loan.
    acsm_url: str | None = field(default=None, repr=False, compare=False)
    # Optional descriptive image from the exact same catalogue book anchor.
    # A thumbnail is never a delivery/entitlement or proof of a file.
    thumbnail_url: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class LoanPageCandidates:
    """Ephemeral structural hints; never evidence of a user loan."""

    page_book_link_count: int
    page_book_unique_count: int
    inventory_verified: bool = False
    identity_verified: bool = False
    completeness: str = "unknown"
    # Strictly recognized rows of the observed tenant 1409 MyLoans layout.
    # A positive row is not by itself proof of the authenticated borrower.
    page_loan_row_count: int = 0
    page_loan_row_partial_count: int = 0
    logout_form_observed: bool = False
    pagination_observed: bool = False
    _loan_rows: tuple[ObservedLoanRow, ...] = field(
        default=(), repr=False, compare=False,
    )
    _book_ids: tuple[str, ...] = field(default=(), repr=False, compare=False)
    _book_urls: tuple[tuple[str, str], ...] = field(
        default=(), repr=False, compare=False,
    )


class _CandidateLinks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors = 0
        self.book_links = 0
        self.urls: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        self.anchors += 1
        if self.anchors > MAX_ANCHORS:
            raise LoanPageError("loans_page_anchor_limit")
        values = dict(attrs)
        raw = values.get("href")
        if not isinstance(raw, str) or not raw or len(raw) > 4096:
            return
        try:
            target = urljoin(MY_LOANS_URL, raw)
            identifier = book_id_from_url(target)
        except (ValueError, TypeError):
            return
        if identifier is None:
            return
        self.book_links += 1
        if identifier not in self.urls:
            if len(self.urls) >= MAX_CANDIDATES:
                raise LoanPageError("loans_page_candidate_limit")
            # Preserve the exact, validated notice link for a later qualified
            # mapping; never reconstruct a path or use it for acquisition.
            self.urls[identifier] = target


class _ObservedRows(HTMLParser):
    """Strict, bounded read of loan-specific DOM; no free-text heuristics.

    The current observed page contains div.JSProductRow-N with a
    p.titleLoans, span.jsDateEnd, and a same-tenant Catalog/Book link.
    These elements have to occur within the SAME row. The independent
    template product ref is not interchangeable with the Book ID.
    """
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.div_depth = 0
        self.row_depth = 0
        self.row = None
        self.download_depth = 0
        self.capture = None
        self.capture_data = []
        self.rows = []
        self.partial_rows = 0
        self.logout_form_observed = False
        self.pagination_observed = False
        self._seen_refs = set()
        self.anchor_depth = 0
        self.anchor_book_id = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        classes = values.get("class", "").split()
        # A visible paginator/load-more means one MyLoans GET cannot prove
        # the end of the inventory. Never follow these links implicitly.
        if tag in {"a", "link", "nav", "ul", "button", "div"}:
            lowered = {value.casefold() for value in classes}
            if lowered & _PAGINATION_CLASSES:
                self.pagination_observed = True
            rel = values.get("rel")
            if type(rel) is str and "next" in rel.casefold().split():
                self.pagination_observed = True
            label = values.get("aria-label")
            if type(label) is str and label.casefold() in {"next page", "page suivante"}:
                self.pagination_observed = True
            href = values.get("href")
            if type(href) is str:
                try:
                    target = urlsplit(urljoin(MY_LOANS_URL, href))
                    if (target.scheme == "https"
                            and target.hostname == "www.biblioaccess.com"
                            and target.path == "/1409/Catalog/MyLoans"
                            and _PAGE_QUERY.search(target.query)):
                        self.pagination_observed = True
                except ValueError:
                    pass
        if tag == "form" and (
            values.get("id") == "logoutForm"
            and values.get("method", "").lower() == "post"
            and values.get("action") == "/1409/Account/LogOff"
        ):
            self.logout_form_observed = True
        if tag == "div":
            self.div_depth += 1
            ids = [match.group(1) for name in classes
                   if (match := _ROW_CLASS.fullmatch(name))]
            if ids:
                if self.row is not None or len(ids) != 1:
                    raise LoanPageError("loans_page_nested_row")
                if len(self.rows) + self.partial_rows >= MAX_LOAN_ROWS:
                    raise LoanPageError("loans_page_row_limit")
                self.row_depth = self.div_depth
                self.anchor_depth = 0
                self.anchor_book_id = None
                self.row = {
                    "ref": ids[0], "titles": [], "dates": [], "book_ids": set(),
                    "covers": set(), "cover_overflow": False,
                    "acsm": False, "acsm_url": None,
                    "delivery_kind": None, "ambiguous": False,
                }
            if (self.row is not None and "downloadbook" in classes
                    and "JSdownloadbook-" + self.row["ref"] in classes):
                self.download_depth = self.div_depth

        if self.row is None:
            return
        if tag == "p" and "titleLoans" in classes:
            self._start_capture("title")
        elif tag == "span" and "jsDateEnd" in classes:
            self._start_capture("date")
        elif tag == "img" and self.anchor_depth == 1 and self.anchor_book_id:
            # No image from the menu, other books, download icon, or page
            # exterior can become a loan cover. Keep the optional read bounded.
            cover = _public_same_tenant_cover(values.get("src"))
            if cover:
                if len(self.row["covers"]) >= _MAX_ROW_IMAGES:
                    self.row["cover_overflow"] = True
                else:
                    self.row["covers"].add((self.anchor_book_id, cover))
        elif tag == "a":
            self.anchor_depth += 1
            self.anchor_book_id = None
            href = values.get("href")
            if type(href) is not str or len(href) > 4096:
                return
            try:
                target = urljoin(MY_LOANS_URL, href)
                book_id = book_id_from_url(target)
                if book_id is not None:
                    self.row["book_ids"].add(book_id)
                    if self.anchor_depth == 1:
                        self.anchor_book_id = book_id
                if self.download_depth:
                    kind = classify_loan_delivery(href)
                    if kind is not None:
                        # An authenticated row may attest a PNB /do action
                        # without asserting the response is an Adobe ACSM.
                        # The raw signed URL remains private and transient.
                        if self.row["acsm_url"] is not None:
                            self.row["ambiguous"] = True
                        else:
                            self.row["acsm_url"] = href
                            self.row["acsm"] = True
                            self.row["delivery_kind"] = kind
            except ValueError:
                pass

    def _start_capture(self, kind):
        if self.capture is not None:
            self.row["ambiguous"] = True
            return
        self.capture = kind
        self.capture_data = []

    def handle_data(self, text):
        if self.row is not None and self.capture is not None:
            self.capture_data.append(text)

    def handle_endtag(self, tag):
        if self.row is not None and self.capture is not None:
            if ((self.capture == "title" and tag == "p")
                    or (self.capture == "date" and tag == "span")):
                text = " ".join("".join(self.capture_data).split())
                if len(text) > _MAX_TEXT:
                    self.row["ambiguous"] = True
                self.row["titles" if self.capture == "title" else "dates"].append(text)
                self.capture = None
                self.capture_data = []
        if tag == "a" and self.row is not None:
            self.anchor_depth = max(0, self.anchor_depth - 1)
            self.anchor_book_id = None
        if tag == "div":
            if self.download_depth == self.div_depth:
                self.download_depth = 0
            if self.row is not None and self.div_depth == self.row_depth:
                self._finish_row()
            self.div_depth = max(0, self.div_depth - 1)

    def _finish_row(self):
        row = self.row
        self.row = None
        self.row_depth = 0
        self.download_depth = 0
        self.anchor_depth = 0
        self.anchor_book_id = None
        # A repeated product reference could contain different notice,
        # deadline or entitlement data. Never stage the first occurrence
        # and silently discard the conflicting second one: the entire
        # snapshot is structurally ambiguous and cannot publish loans.
        if row["ref"] in self._seen_refs:
            raise LoanPageError("loans_page_duplicate_product_ref")
        titles, dates = row["titles"], row["dates"]
        valid_date = False
        if len(dates) == 1 and re.fullmatch(
            r"[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}", dates[0],
        ):
            try:
                # Fixed-width digits were validated above. Use the calendar
                # constructor, avoiding strptime's lazy import in replay.
                value = dates[0]
                date = datetime(int(value[6:10]), int(value[3:5]),
                                int(value[0:2]), int(value[11:13]),
                                int(value[14:16]), int(value[17:19]))
                valid_date = 2000 <= date.year <= 2100
            except ValueError:
                pass
        if (not row["ambiguous"]
                and len(titles) == 1 and bool(titles[0])
                and len(row["book_ids"]) == 1 and valid_date):
            book_id = next(iter(row["book_ids"]))
            admissible_images = {
                url for linked_book, url in row["covers"]
                if linked_book == book_id
            }
            image = (
                next(iter(admissible_images))
                if not row["cover_overflow"] and len(admissible_images) == 1
                else None
            )
            self.rows.append(ObservedLoanRow(
                product_ref=row["ref"],
                book_id=book_id,
                title=titles[0], due_at_local=dates[0],
                acsm_offer_present=row["acsm"],
                delivery_kind=row["delivery_kind"],
                acsm_url=row["acsm_url"],
                thumbnail_url=image,
            ))
        else:
            self.partial_rows += 1
        self._seen_refs.add(row["ref"])


def inspect_myloans_html(html: str) -> LoanPageCandidates:
    """Extract distinct same-tenant bibliographic links without loan claims."""
    if (type(html) is not str or len(html.encode("utf-8")) > MAX_HTML_BYTES):
        raise LoanPageError("loans_page_body_limit")
    parser = _CandidateLinks()
    rows = _ObservedRows()
    try:
        parser.feed(html)
        parser.close()
        rows.feed(html)
        rows.close()
        if rows.row is not None:
            # Truncated DOM cannot publish a positive row or a zero inventory.
            raise LoanPageError("loans_page_row_unclosed")
    except LoanPageError:
        raise
    except (ValueError, UnicodeError):
        raise LoanPageError("loans_page_html_invalid") from None
    return LoanPageCandidates(
        page_book_link_count=parser.book_links,
        page_book_unique_count=len(parser.urls),
        page_loan_row_count=len(rows.rows),
        page_loan_row_partial_count=rows.partial_rows,
        logout_form_observed=rows.logout_form_observed,
        pagination_observed=rows.pagination_observed,
        _loan_rows=tuple(rows.rows),
        _book_ids=tuple(parser.urls),
        _book_urls=tuple(parser.urls.items()),
    )


def myloans_page_complete(observation, *, status, row_count: int) -> bool:
    """Structural coverage only; live/archived identity scope is external."""
    return (
        type(status) is int
        and status == 200
        and observation.logout_form_observed is True
        and type(getattr(observation, "page_loan_row_count", None)) is int
        and observation.page_loan_row_count == row_count
        and type(getattr(observation, "page_loan_row_partial_count", None)) is int
        and observation.page_loan_row_partial_count == 0
        and type(getattr(observation, "pagination_observed", None)) is bool
        and observation.pagination_observed is False
    )
