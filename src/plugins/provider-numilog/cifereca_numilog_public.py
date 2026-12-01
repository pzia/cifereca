"""Bounded, offline parsing of Numilog's attested public search HTML (#1886).

No HTTP, cookies, account lookup, acquisition or implicit ownership. The
provider's private search is not switched to this parser by this increment.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
import unicodedata
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from cifereca.plugin_api import SearchResult, ProviderCapabilityError
from cifereca_numilog_html import Parser, ParseError, classes, public_book_url

SEARCH_PATH = '/Pages/Recherche/ResultatRecherche.aspx'
GRID_ID = 'ctl02_CentrePage_ListeLivres1_GridView1'
MAX_HTML_BYTES = 4 * 1024 * 1024
MAX_CARDS = 100
_FILTERS = frozenset({'fltrTheme', 'fltrPrice', 'fltrLang', 'fltrPub'})
_PARAMS = _FILTERS | {'mode', 'query', 'GRID_PAGE'}
_ADVANCED_TEXT = frozenset({'RATitle', 'RAAuthor', 'RARef'})
_ADVANCED_CRITERIA = _ADVANCED_TEXT | {'RAFormat', 'RAPublisher'}
_ADVANCED_FORMATS = frozenset({'3', '11', '14', '15', '16'})
_BOOK_PATH = r'/[0-9]{1,12}/[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.ebook'


def requested_public_formats(content_types):
    """Validate the same typed format request for both public read routes."""
    if (type(content_types) not in (tuple, list, set, frozenset)
            or len(content_types) > 32
            or any(type(value) is not str or not 0 < len(value) <= 80
                   for value in content_types)):
        raise ProviderCapabilityError("Numilog public : unsupported_content_type")
    return {value.casefold() for value in content_types} - {"all"}


def filter_public_formats(rows, requested, complete):
    """Pure loaded-page filter; no selected offer is a file receipt."""
    partial = (bool(requested - {"ebook", "epub", "pdf"})
               or any(row.metadata.get('public_search_partial') is True for row in rows))
    if requested and "ebook" not in requested:
        formats = requested & {"epub", "pdf"}
        if formats and any(row.format is None for row in rows):
            partial = True
        rows = [row for row in rows if type(row.format) is str
                and row.format.casefold() in formats]
        complete = False
    return rows, partial, None if partial else complete


class PublicSearchParseError(ParseError):
    """Fixed public code only; never reflect an upstream URL or body."""

    def __init__(self, code):
        self.code = code
        super().__init__('Numilog public search: ' + code)


def _fail(code):
    raise PublicSearchParseError(code)


# Parser's HTML attribute dictionary normally keeps only the last duplicate.
# An earlier hidden marker, public ID, product href or field class must not
# be silently overwritten by another value in hostile or changed markup.
_EVIDENCE_ATTRIBUTES = frozenset({
    'id', 'class', 'href', 'hidden', 'aria-hidden', 'style',
    'data-src', 'src', 'formatid', 'availablelcp',
})


class _PublicSearchParser(Parser):
    # HTMLParser normally treats RCDATA/RAWTEXT other than script/style
    # as markup. A pseudo closing tag in such text must never unwind a
    # hidden ancestor or manufacture a catalogue grid.
    CDATA_CONTENT_ELEMENTS = (
        'script', 'style', 'textarea', 'title', 'xmp', 'iframe',
        'noembed', 'noframes', 'noscript',
    )

    def handle_startendtag(self, tag, attrs):
        # In HTML a slash does not terminate these non-void elements.
        # Refuse the ambiguous boundary rather than admit following text.
        if tag in self.CDATA_CONTENT_ELEMENTS or tag == 'plaintext':
            _fail('html_structure')
        super().handle_startendtag(tag, attrs)

    def handle_starttag(self, tag, attrs):
        # PLAINTEXT has no closing tag in HTML.
        if tag == 'plaintext':
            _fail('html_structure')
        seen = set()
        for name, _value in attrs:
            if name in _EVIDENCE_ATTRIBUTES:
                if name in seen:
                    _fail('ambiguous_html_attribute')
                seen.add(name)
        super().handle_starttag(tag, attrs)


def _safe_text(value, maximum):
    return (type(value) is str and len(value) <= maximum
            and not any(unicodedata.category(c) in {'Cc', 'Cf', 'Cs'} for c in value))


# Public field proof must never come from a hidden/template subtree.
_HIDDEN_TAGS = {*_PublicSearchParser.CDATA_CONTENT_ELEMENTS, 'template', 'svg'}


def _hidden(node):
    style = ''.join((node.attrs.get('style') or '').lower().split())
    aria = node.attrs.get('aria-hidden')
    raw_classes = node.attrs.get('class')
    hidden_classes = ({'hidden', 'd-none', 'sr-only', 'visually-hidden', 'invisible'}
                      & set(raw_classes.casefold().split())
                      if type(raw_classes) is str else set())
    return (node.tag in _HIDDEN_TAGS or 'hidden' in node.attrs
            or bool(hidden_classes)
            or (type(aria) is str and aria.strip().casefold() == 'true')
            or 'display:none' in style or 'visibility:hidden' in style
            or 'visibility:collapse' in style
            # Transparent elements do not provide independently visible
            # public catalogue evidence. Match a complete CSS numeric value
            # rather than accidentally treating opacity:0.5 as invisible.
            or re.search(r'(?:^|;)opacity:0(?:\.0+)?(?:!important)?(?:;|$)', style) is not None)


def _visible_walk(node):
    if _hidden(node):
        return
    yield node
    for child in node.children:
        yield from _visible_walk(child)


def _selected_text(node):
    # Node.text() contains accumulated descendant text. Hidden child text
    # must be rejected, not accidentally projected through its parent.
    if any(_hidden(child) and child.text()
           for child in node.walk() if child is not node):
        _fail('hidden_field')
    return node.text()


def _nodes(node, name):
    return [n for n in _visible_walk(node) if name in classes(n)]


def _optional(node, name, maximum=2000):
    matches = _nodes(node, name)
    if len(matches) > 1:
        _fail('ambiguous_field')
    if not matches:
        return None
    value = _selected_text(matches[0])
    if not _safe_text(value, maximum):
        _fail('invalid_field')
    return value or None


def _query(url, *, allow_advanced=False):
    if not _safe_text(url, 4096) or any(c.isspace() for c in url) or '\\' in url:
        _fail('invalid_search_url')
    try:
        p = urlsplit(url)
        if (p.scheme != 'https' or p.netloc != 'www.numilog.com'
                or p.path != SEARCH_PATH or p.fragment):
            _fail('invalid_search_url')
        q = parse_qs(p.query, keep_blank_values=True, max_num_fields=10)
        if any(len(v) != 1 for v in q.values()):
            _fail('invalid_search_url')
        if allow_advanced and q.get('mode') == ['Ra']:
            # Only the native observed GET coordinates. No advanced pager
            # or POST is attested; the transport keeps its brSimple gate.
            if (set(q) - (_ADVANCED_CRITERIA | {'mode', 'fltrPrice'})
                    or not set(q) & _ADVANCED_CRITERIA
                    or any(not _safe_text(q[k][0], 200) or not q[k][0].strip()
                           for k in q.keys() & _ADVANCED_TEXT)
                    or ('RAFormat' in q and q['RAFormat'][0] not in _ADVANCED_FORMATS)
                    or ('RAPublisher' in q and not re.fullmatch(r'[1-9][0-9]{0,8}', q['RAPublisher'][0]))
                    or ('fltrPrice' in q and q['fltrPrice'][0] not in {'5', '10'})):
                _fail('invalid_search_url')
            return {k: v[0] for k, v in q.items()}
        if (set(q) - _PARAMS or q.get('mode') != ['brSimple'] or 'query' not in q
                or not _safe_text(q['query'][0], 512)):
            _fail('invalid_search_url')
        if 'GRID_PAGE' in q and not re.fullmatch(r'0|[1-9][0-9]{0,3}', q['GRID_PAGE'][0]):
            _fail('invalid_search_url')
        if any(not _safe_text(q[k][0], 128) or not q[k][0] for k in q.keys() & _FILTERS):
            _fail('invalid_search_url')
        return {k: v[0] for k, v in q.items()}
    except ValueError:
        _fail('invalid_search_url')


def _search_link(href, source_url, *, allow_advanced=False, expected_query=None):
    if not _safe_text(href, 4096) or '\\' in href or any(c.isspace() for c in href):
        _fail('invalid_search_url')
    # Relative links are accepted only in the form observed in the fixture.
    if not (href.startswith('https://www.numilog.com' + SEARCH_PATH + '?')
            or href.startswith(SEARCH_PATH + '?')):
        _fail('invalid_search_url')
    value = urljoin(source_url, href)
    target = _query(value, allow_advanced=allow_advanced)
    # #8549: only the observed brSimple query representation for U+00C9.
    # Never decode arbitrary %u escapes, filter values, or a request URL.
    if (expected_query is not None and target.get('mode') == 'brSimple'
            and target.get('query') != expected_query
            and 'É' in expected_query and '%u' not in expected_query.casefold()
            and target.get('query') == expected_query.replace('É', '%u00c9')):
        parts = urlsplit(value)
        fields = parts.query.split('&')
        indices = [i for i, field in enumerate(fields) if field.startswith('query=')]
        if len(indices) == 1:
            index = indices[0]
            raw = fields[index][len('query='):]
            if len(re.findall(r'%25u00c9|%u00c9', raw)) == expected_query.count('É'):
                # Preserve all observed navigation coordinates. Only the exact
                # query value is serialized in the normal public GET encoding.
                fields[index] = urlencode({'query': expected_query})
                normalized = parts._replace(query='&'.join(fields)).geturl()
                expected = {**target, 'query': expected_query}
                if _query(normalized) == expected:
                    return normalized, expected
    if (expected_query is not None and target.get('query') == expected_query
            and re.search(r'%u[0-9a-f]{4}', expected_query, re.I)):
        # A literal legacy-looking query is indistinguishable from an
        # upstream escape in a navigation link. Refuse that transition.
        _fail('invalid_search_url')
    return value, target


def _product_link(href, source_url):
    if not _safe_text(href, 512) or '\\' in href or any(c.isspace() for c in href):
        _fail('invalid_product_url')
    # Validate the RAW relative shape before urljoin removes dot segments.
    # Only ../../ID/slug.ebook is attested; arbitrary traversal is rejected.
    if not re.fullmatch(r'(?:\.\./\.\./|/|https://www\.numilog\.com/)' + _BOOK_PATH[1:], href):
        _fail('invalid_product_url')
    value = public_book_url(urljoin(source_url, href))
    if value is None:
        _fail('invalid_product_url')
    return value


def _price(card):
    columns = _nodes(card, 'ColPrice')
    price_classes = {'ColPrice', 'LblPrice', 'LblDecimal', 'LblSeparatorPrice'}
    visible_card = {id(node) for node in _visible_walk(card)}
    hidden_price = any(classes(node) & price_classes and id(node) not in visible_card
                       for node in card.walk())
    if not columns:
        if hidden_price:
            _fail('hidden_field')
        return None
    if len(columns) != 1:
        _fail('ambiguous_price')
    major, fraction, symbol = (_optional(columns[0], name, 16) for name in
                               ('LblPrice', 'LblDecimal', 'LblSeparatorPrice'))
    if major is None and fraction is None and symbol is None:
        if hidden_price:
            _fail('hidden_field')
        return None
    if major == 'Gratuit':
        # The observed native shape contains an explicit empty decimal
        # node, no currency/separator node, and no competing price fields.
        # Hidden/duplicate selectors cannot attest free availability.
        visible = {id(node) for node in _visible_walk(columns[0])}
        evidence = [node for node in card.walk()
                    if classes(node) & {'ColPrice', 'LblPrice', 'LblDecimal', 'LblSeparatorPrice'}]
        if (fraction is not None or symbol is not None
                or len(_nodes(columns[0], 'LblDecimal')) != 1
                or _nodes(columns[0], 'LblSeparatorPrice')
                or any(id(node) not in visible for node in evidence)):
            _fail('unqualified_price')
        return {'free': True}
    if (not re.fullmatch(r'[0-9]{1,8}', major or '')
            or not re.fullmatch(r'[0-9]{2}', fraction or '') or symbol != '€'):
        _fail('unqualified_price')
    return {
        'amount': f'{int(major)}.{fraction}', 'minor_units': int(major) * 100 + int(fraction),
        'currency': 'EUR', 'display_reconstructed': f'{major},{fraction} {symbol}',
        'raw_parts': [major, fraction, symbol], 'applies_to': 'displayed_card_offer',
        'tax_included': None,
        'source_selectors': {'major': '.ColPrice .LblPrice', 'fraction': '.ColPrice .LblDecimal',
                             'currency': '.ColPrice .LblSeparatorPrice'},
    }


def _card(card, source_url, rank, page_index):
    links = _nodes(card, 'TitleBook')
    if len(links) != 1 or links[0].tag != 'a':
        _fail('ambiguous_product')
    title = _optional(card, 'TitleBook')
    if not title:
        _fail('missing_title')
    url = _product_link(links[0].attrs.get('href'), source_url)
    product_id = urlsplit(url).path.split('/')[1]
    info = {}
    metas = _nodes(card, 'product_meta')
    if len(metas) > 1:
        _fail('ambiguous_metadata')
    if metas:
        for node in _nodes(metas[0], 'LabelInfos'):
            text = _selected_text(node)
            for prefix, key in (('Parution :', 'published_at'), ('Format(s) :', 'formats'),
                                ('Éditeur :', 'publisher'), ('Collection :', 'collection')):
                if text.startswith(prefix):
                    if key in info:
                        _fail('ambiguous_metadata')
                    value = text[len(prefix):].strip()
                    if not _safe_text(value, 2000):
                        _fail('invalid_field')
                    info[key] = value or None
    authors = [_selected_text(n) for n in _nodes(card, 'Author')]
    if len(authors) > 32 or any(not a or not _safe_text(a, 1000) for a in authors):
        _fail('invalid_authors')
    summary = _optional(card, 'list-group-item-text', 16000)
    cover = None
    images = [n for n in _visible_walk(card) if n.tag == 'img' and 'lazy-image' in classes(n)]
    if len(images) > 1:
        _fail('ambiguous_cover')
    warnings = []
    if images:
        raw_cover = images[0].attrs.get('data-src') or images[0].attrs.get('src')
        if type(raw_cover) is str and re.fullmatch(r'https://couverture\.numilog\.com/[0-9]{1,32}_GRANDE\.jpg', raw_cover):
            cover = raw_cover
        elif raw_cover:
            warnings.append('unqualified_cover')
    published = info.get('published_at')
    if published:
        try:
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', published):
                raise ValueError
            date.fromisoformat(published)
        except ValueError:
            published = None
            warnings.append('unqualified_publication_date')
    format_labels = (info.get('formats') or '').split(', ') if info.get('formats') else []
    if len(format_labels) > 10 or any(len(f) > 80 for f in format_labels):
        _fail('invalid_formats')
    selected = _optional(card, 'FormatLivre', 80)
    explicit_selected = _optional(card, 'BuySelectedFormat', 80)
    if selected and explicit_selected and selected != explicit_selected:
        _fail('ambiguous_field')
    selected = explicit_selected or selected
    if selected == 'Choix format':
        selected = None
    options = []
    for option in _nodes(card, 'AvailableFormat'):
        label = _selected_text(option)
        if len(options) >= 10 or not _safe_text(label, 80):
            _fail('invalid_formats')
        # Only qualified attribute values are copied; never an arbitrary
        # JavaScript/event attribute or per-format price/DRM inference.
        raw_id = option.attrs.get('formatid')
        raw_lcp = option.attrs.get('availablelcp')
        options.append({'label': label,
                        'formatid_raw': raw_id if raw_id in {'3', '14'} else None,
                        'availablelcp_raw': raw_lcp if raw_lcp in {'0', '1'} else None})
    # A secondary commercial field must not erase a qualified exact card.
    # Keep a closed diagnostic; never copy the rejected price text.
    try:
        price = _price(card)
    except PublicSearchParseError as exc:
        price = None
        warnings.append(exc.code)
    free = bool(price and price.get('free') is True)
    if free:
        price = None  # No currency or monetary offer is observed.
    elif price is None and not any(code in warnings for code in (
            'ambiguous_price', 'unqualified_price', 'ambiguous_field', 'invalid_field', 'hidden_field')):
        warnings.append('price_not_published')
    metadata = {
        'source_url': source_url, 'source_item_id': product_id, 'rank_on_page': rank,
        'page_index': page_index, 'authors': authors, 'collection': info.get('collection'),
        'summary_kind': 'listing_excerpt', 'price': price,
        'price_observation_kind': 'public_search_html', 'price_capture_timestamp': None,
        'format_labels': format_labels, 'selected_format_label': selected,
        'format_options': options,
        'drm_label': 'sans DRM' if selected and re.search(r'\bsans DRM\b', selected, re.I) else None,
        'isbn_digital': None, 'isbn_print': None, 'language': None,
        'author_roles': None, 'age_range': None,
        'warnings': warnings,
        # The public search parser has already required one unique,
        # supplier-qualified product card and validated its exact title link.
        # This is NOT an owned purchase, an entitlement or a delivery offer.
        'public_url_evidence': 'numilog.public_search_product_card',
    }
    selectors = {
        'title': 'a.TitleBook', 'authors': 'a.Author', 'publisher': '.product_meta .LabelInfos[Éditeur]',
        'collection': '.product_meta .LabelInfos[Collection]', 'published_at': '.product_meta .LabelInfos[Parution]',
        'summary': 'p.list-group-item-text', 'cover_url': 'img.lazy-image[data-src]',
        'format_labels': '.product_meta .LabelInfos[Format(s)]',
    }
    values = {'title': title, 'authors': authors, 'publisher': info.get('publisher'),
              'collection': info.get('collection'), 'published_at': published,
              'summary': summary, 'cover_url': cover, 'format_labels': format_labels}
    # label-qualified source descriptions, not executable CSS for the labels.
    metadata['field_evidence'] = {
        key: {'source_url': source_url, 'source': selectors[key], 'kind': 'observed_public_html'}
        for key, value in values.items() if value
    }
    if selected:
        metadata['field_evidence']['selected_format_label'] = {
            'source_url': source_url,
            'source': '.BuySelectedFormat' if explicit_selected else '.FormatLivre',
            'kind': 'observed_public_html',
        }
    if free:
        metadata['free_offer_observed'] = True
        metadata['field_evidence']['free_offer_observed'] = {
            'source_url': source_url, 'source': '.ColPrice .LblPrice', 'kind': 'observed_public_html',
        }
    if price:
        metadata['field_evidence']['price'] = {
            'source_url': source_url, 'source': '.ColPrice', 'kind': 'observed_public_html',
        }
    result_id = 'numilog:public:' + product_id
    only_format = format_labels[0].casefold() if len(format_labels) == 1 else ''
    format_name = 'EPUB' if only_format in {'epub', 'epub sans drm'} else 'PDF' if only_format == 'pdf' else None
    return SearchResult(
        id=result_id, record_id=result_id, docbase='NUMILOG', medium='digital', title=title,
        author=' ; '.join(authors) or None, type='Livre numérique', format=format_name,
        publisher=info.get('publisher'), published_at=published, description=summary,
        thumbnail_url=cover, friendly_url=url, scenario='NUMILOG_PUBLIC',
        source_provider='numilog', source_credential='__public__', source_collection='public_catalog',
        owned=False, downloadable=False, download_url=None,
        price=price['amount'] if price else None, currency=price['currency'] if price else None,
        metadata=metadata,
    )


@dataclass(frozen=True)
class PublicSearchPage:
    items: tuple[SearchResult, ...]
    total_results: int
    page_index: int
    next_url: str | None
    pagination_links: tuple[dict, ...]
    facets: tuple[dict, ...]
    sort_options: tuple[dict, ...]
    complete: bool
    diagnostics: tuple[str, ...] = ()


def parse_public_search(text, source_url):
    """Parse one page, never fetch another; invalid layouts cannot mean zero."""
    query = _query(source_url, allow_advanced=True)
    advanced = query['mode'] == 'Ra'
    page_index = int(query.get('GRID_PAGE', '0'))
    if type(text) is not str or len(text) > MAX_HTML_BYTES or len(text.encode('utf-8', errors='replace')) > MAX_HTML_BYTES:
        _fail('html_size')
    try:
        root = _PublicSearchParser(text).root
    except PublicSearchParseError:
        # Preserve a fixed, verified reason for ambiguous evidence instead
        # of treating it as an ordinary malformed-upstream-layout error.
        raise
    except ParseError:
        _fail('html_structure')
    grids = [n for n in _visible_walk(root) if n.tag == 'table' and n.attrs.get('id') == GRID_ID]
    if advanced:
        # #7163 observed positive advanced page: tr.LivreDuThemeDetail
        # and lblNbLivres. No empty advanced layout or pager was captured.
        if len(grids) > 1:
            _fail('unknown_search_layout')
        cards = _nodes(grids[0] if grids else root, 'LivreDuThemeDetail')
        if (not cards or any(n.tag != 'tr' for n in cards)
                or any(len(_nodes(n, 'LivreDuThemeDetail')) != 1 for n in cards)
                or (not grids and any(len(_nodes(n, 'BestSalesItem')) != 1 for n in cards))
                or len(_nodes(root, 'LivreDuThemeDetail')) != len(cards)):
            _fail('unknown_search_layout')
        empty_markers = [n for n in _visible_walk(root)
                         if n.attrs.get('id') == GRID_ID + '_ctl01_lblAucunLivre']
        if empty_markers:
            _fail('inconsistent_results')
    else:
        if len(grids) != 1:
            _fail('unknown_search_layout')
        cards = _nodes(grids[0], 'LivreDuThemeDetail')
        # Exact result selectors outside the qualified grid are competing
        # evidence, not ignorable rows in an otherwise complete result.
        if (len(_nodes(root, 'LivreDuThemeDetail')) != len(cards)
                or any(n.tag != 'tr' for n in cards)
                or any(len(_nodes(n, 'LivreDuThemeDetail')) != 1 for n in cards)):
            _fail('unknown_search_layout')
        empty_markers = [n for n in _visible_walk(grids[0])
                         if n.attrs.get('id') == GRID_ID + '_ctl01_lblAucunLivre']
        if len([n for n in _visible_walk(root)
                if n.attrs.get('id') == GRID_ID + '_ctl01_lblAucunLivre']) != len(empty_markers):
            _fail('inconsistent_results')
    explicit_empty = (len(empty_markers) == 1
                      and empty_markers[0].tag == 'span'
                      and {'alert', 'alert-warning'}.issubset(classes(empty_markers[0]))
                      and _selected_text(empty_markers[0]) == 'Aucun livre trouvé avec ces critères.')
    # The observed layout uses a numeric ResultatDetail and optionally
    # a separate literal "résultat(s)" label. Do not discard unknown
    # competing counters and then claim an exhaustive zero/one result.
    total_nodes = _nodes(root, 'ResultatDetail')
    # The native ASP.NET counter was also present in the simple-search
    # loup receipt. Its exact ID can attest the number even without the
    # styling class, but never a page without the qualified result grid.
    native = [n for n in _visible_walk(root)
              if n.attrs.get('id') == GRID_ID.removesuffix('_GridView1') + '_lblNbLivres']
    if len(native) > 1:
        _fail('unqualified_total')
    if not advanced and native:
        if native[0].tag != 'span' or not re.fullmatch(r'[0-9]{1,9}', _selected_text(native[0])):
            _fail('unqualified_total')
        if not any(node is native[0] for node in total_nodes):
            total_nodes.append(native[0])
    total_labels = [_selected_text(n) for n in total_nodes]
    totals = [value for value in total_labels if re.fullmatch(r'[0-9]{1,9}', value)]
    other_labels = [value for value in total_labels if not re.fullmatch(r'[0-9]{1,9}', value)]
    if (other_labels not in ([], ['résultat(s)'])
            or (other_labels and not totals)):
        _fail('unqualified_total')
    if advanced:
        counters = [n for n in _visible_walk(root)
                    if n.attrs.get('id') in {'lblNbLivres', GRID_ID.removesuffix('_GridView1') + '_lblNbLivres'}]
        if len(counters) != 1:
            _fail('unqualified_total')
        count = _selected_text(counters[0])
        if not re.fullmatch(r'[0-9]{1,9}', count) or count == '0':
            _fail('unqualified_total')
        total = int(count)
        # The older numeric counter, if present, is independent negative
        # evidence. Never prefer one contradictory count over another.
        if totals and (len(totals) != 1 or int(totals[0]) != total):
            _fail('inconsistent_results')
    elif not totals and explicit_empty and not cards and not _nodes(root, 'pagination'):
        total = 0  # Observed upstream empty result, never a generic missing count.
    elif len(totals) == 1:
        total = int(totals[0])
        if empty_markers and (not explicit_empty or total != 0):
            _fail('inconsistent_results')
    else:
        _fail('unqualified_total')
    if len(cards) > MAX_CARDS or len(cards) > total or (total and not cards):
        _fail('inconsistent_results')
    items = tuple(_card(card, source_url, rank, page_index) for rank, card in enumerate(cards, 1))
    if len({item.record_id for item in items}) != len(items):
        _fail('duplicate_product')
    diagnostics = set()
    if any(set(item.metadata['warnings']) & {
            'ambiguous_price', 'unqualified_price', 'ambiguous_field', 'invalid_field', 'hidden_field'}
           for item in items):
        diagnostics.add('price_unqualified')
    pagers = _nodes(root, 'pagination')
    if advanced and pagers:
        _fail('invalid_pagination')
    if len(pagers) > 1:
        _fail('ambiguous_pagination')
    if total == 0 and pagers:
        _fail('inconsistent_pagination')
    pages, next_urls = [], set()
    if pagers:
        current = _optional(pagers[0], 'PagerCurrentPage', 8)
        if current != str(page_index + 1):
            _fail('inconsistent_page')
        for index, link in enumerate(n for n in _visible_walk(pagers[0]) if n.tag == 'a'):
            if index >= 100:
                _fail('excessive_pagination')
            try:
                url, target = _search_link(link.attrs.get('href'), source_url,
                                           expected_query=query['query'])
                # First-page links omit GRID_PAGE; all other coordinates are exact.
                if {k: v for k, v in target.items() if k != 'GRID_PAGE'} != {k: v for k, v in query.items() if k != 'GRID_PAGE'}:
                    _fail('pagination_query_changed')
                label = _selected_text(link)
                if not _safe_text(label, 32):
                    _fail('invalid_pagination')
            except PublicSearchParseError as exc:
                # The grid/count/card evidence is already qualified. Deny
                # only this transition, not the current positive results.
                if not items:
                    raise
                diagnostics.add(exc.code)
                continue
            pages.append({'label': label, 'url': url, 'GRID_PAGE': target.get('GRID_PAGE', '0')})
            if int(target.get('GRID_PAGE', '0')) == page_index + 1:
                next_urls.add(url)
    # Equivalent textual query ordering must not create multiple next links.
    next_queries = {urlencode(sorted(_query(u).items())) for u in next_urls}
    if len(next_queries) > 1:
        _fail('ambiguous_pagination')
    # A complete first-page count cannot coexist with a source-advertised
    # later page, even when GRID_PAGE=1 is missing or malformed upstream.
    # The absence of a *direct* next_url alone never proves exhaustion.
    if (page_index == 0 and total == len(items)
            and any(int(link['GRID_PAGE']) > 0 for link in pages)):
        _fail('inconsistent_pagination')
    facets = []
    for index, link in enumerate(_nodes(root, 'panel-sous-filtre')):
        if index >= 200 or link.tag != 'a':
            _fail('invalid_facets')
        try:
            url, target = _search_link(link.attrs.get('href'), source_url,
                                       allow_advanced=advanced,
                                       expected_query=None if advanced else query['query'])
            # Preserve every other active filter; reset to page zero.
            changed = [key for key in _FILTERS if target.get(key) != query.get(key)]
            if (len(changed) != 1
                    or changed[0] not in target
                    or target.get('mode') != query['mode']
                    or (advanced and {k: v for k, v in target.items() if k in _ADVANCED_CRITERIA}
                        != {k: v for k, v in query.items() if k in _ADVANCED_CRITERIA})
                    or (not advanced and target.get('query') != query['query'])
                    or target.get('GRID_PAGE', '0') != '0'):
                _fail('invalid_facets')
            key = changed[0]
            label = _selected_text(link)
            if not _safe_text(label, 2000):
                _fail('invalid_facets')
        except PublicSearchParseError as exc:
            # Advanced navigation is not a live attested brSimple route;
            # zero/unknown layouts keep the previous fail-closed behavior.
            if advanced or not items:
                raise
            diagnostics.add(exc.code)
            continue
        facets.append({'label': label, 'parameter': key, 'value': target[key], 'url': url})
    sorts = [n for n in _visible_walk(root) if n.tag == 'select' and n.attrs.get('id') == 'ListeTrier']
    if len(sorts) > 1:
        _fail('ambiguous_sort')
    sort_options = []
    if sorts:
        for option in (n for n in _visible_walk(sorts[0]) if n.tag == 'option'):
            value, label = option.attrs.get('value'), _selected_text(option)
            if len(sort_options) >= 20 or not _safe_text(value, 80) or not _safe_text(label, 200):
                _fail('invalid_sort')
            sort_options.append({'value': value, 'label': label})
    reasons = tuple(sorted(diagnostics))
    if reasons:
        for item in items:
            item.metadata['public_search_partial'] = True
            item.metadata['public_search_diagnostics'] = reasons
    return PublicSearchPage(items, total, page_index, sorted(next_urls)[0] if next_urls else None,
                            tuple(pages), tuple(facets), tuple(sort_options),
                            page_index == 0 and total == len(items) and not next_urls and not reasons,
                            reasons)
