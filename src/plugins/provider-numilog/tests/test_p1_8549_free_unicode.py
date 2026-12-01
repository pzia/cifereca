"""Synthetic public shapes from #8549; no claim to replay private archives."""
from html import escape
from urllib.parse import parse_qs, urlsplit

import pytest

from cifereca_numilog_public import GRID_ID, SEARCH_PATH, parse_public_search
from cifereca_numilog_public_client import public_search_url
from cifereca_numilog import NumilogSession
import cifereca_numilog_public_client as client
import cifereca_numilog_public_provider as public_provider


PAID = '<span class="LblPrice">9</span><span class="LblDecimal">99</span><span class="LblSeparatorPrice">€</span>'
FREE = '<span class="LblPrice">Gratuit</span><span class="LblDecimal"></span>'
QUERY = 'Été'
URL = public_search_url(QUERY)


def card(i, price=PAID, format_label='EPUB'):
    return (f'<tr class="LivreDuThemeDetail"><td><a class="TitleBook" href="/{i}/titre.ebook">'
            f'Titre {i}</a><div class="product_meta"><span class="LabelInfos">Format(s) : {format_label}</span></div>'
            f'<div class="ColPrice">{price}</div></td></tr>')


def link(raw, suffix, label, klass=''):
    href = escape(SEARCH_PATH + '?mode=brSimple&query=' + raw + suffix, quote=True)
    return f'<a class="{klass}" href="{href}">{label}</a>'


def body(cards, total, nav=''):
    return (f'<span class="ResultatDetail">{total}</span>'
            f'<table id="{GRID_ID}"><tbody>{cards}</tbody></table>{nav}')


@pytest.mark.parametrize('format_label', ['EPUB', 'PDF, EPUB'])
def test_nineteen_paid_and_one_exact_free_card(format_label):
    result = parse_public_search(body(
        ''.join(card(i) for i in range(1, 20)) + card(20, FREE, format_label), 20), URL)
    assert len(result.items) == 20 and result.complete
    assert all(row.price == '9.99' and row.currency == 'EUR' for row in result.items[:19])
    row = result.items[-1]
    assert row.metadata['free_offer_observed'] is True
    assert row.metadata['price'] is row.price is row.currency is None
    assert 'free_offer_observed' in row.metadata['field_evidence']
    assert all(not row.owned and not row.downloadable and row.download_url is None for row in result.items)


@pytest.mark.parametrize('price', [
    FREE + '<span class="LblSeparatorPrice">€</span>',
    FREE.replace('></span>', '>99</span>'),
    FREE.replace('LblDecimal', 'other'),
    FREE.replace('class="LblPrice"', 'hidden class="LblPrice"'),
    FREE + '<span hidden class="LblPrice">9</span>',
    FREE + '<span class="LblPrice">9</span>',
    FREE.replace('Gratuit', 'gratuit'),
])
def test_unqualified_secondary_price_does_not_create_free_or_erase_exact_card(price):
    result = parse_public_search(body(card(1, price) + card(2), 2), URL)
    assert len(result.items) == 2
    row = result.items[0]
    assert row.price is None and row.currency is None and 'free_offer_observed' not in row.metadata
    assert row.metadata['warnings']
    assert not result.complete and result.diagnostics == ('price_unqualified',)
    assert result.items[1].price == '9.99'


@pytest.mark.parametrize('raw', ['%u00c9t%C3%A9', '%25u00c9t%C3%A9', '%C3%89t%C3%A9'])
def test_exact_native_unicode_navigation_preserves_all_coordinates(raw):
    pager = '<nav class="pagination"><span class="PagerCurrentPage">1</span>' + ''.join(
        link(raw, '&GRID_PAGE=' + str(i), str(i+1)) for i in range(3)) + '</nav>'
    facets = ''.join(link(raw, '&fltrTheme=' + str(i), 'Thème', 'panel-sous-filtre')
                     for i in range(57))
    page = parse_public_search(body(''.join(card(i) for i in range(1, 21)), 100, pager + facets), URL)
    assert len(page.items) == 20 and page.total_results == 100
    assert len(page.pagination_links) == 3 and len(page.facets) == 57
    assert page.next_url and not page.complete and not page.diagnostics
    for target in (*page.pagination_links, *page.facets):
        parsed = parse_qs(urlsplit(target['url']).query)
        assert parsed['query'] == [QUERY] and parsed['mode'] == ['brSimple']
        assert '%u' not in target['url'] and '%25u' not in target['url']


@pytest.mark.parametrize('raw', ['%u00e9t%C3%A9', '%2525u00c9t%C3%A9',
                                '%u00c9t%C3%A9bis', '%u00c9t%C3%A9%26GRID_PAGE%3D9'])
def test_unqualified_legacy_query_is_not_followable(raw):
    nav = ('<nav class="pagination"><span class="PagerCurrentPage">1</span>'
           + link(raw, '&GRID_PAGE=1', '2') + '</nav>'
           + link(raw, '&fltrLang=fr', 'Français', 'panel-sous-filtre'))
    page = parse_public_search(body(card(1), 2, nav), URL)
    assert len(page.items) == 1 and not page.complete
    assert page.next_url is None and not page.pagination_links and not page.facets
    assert page.items[0].metadata['public_search_partial'] is True


def test_literal_legacy_looking_query_never_becomes_a_navigation_capability():
    raw = '%25u00c9t%C3%A9'
    nav = '<nav class="pagination"><span class="PagerCurrentPage">1</span>' + link(
        raw, '&GRID_PAGE=1', '2') + '</nav>'
    page = parse_public_search(body(card(1), 2, nav), public_search_url('%u00c9té'))
    assert len(page.items) == 1 and not page.complete and page.next_url is None
    assert page.diagnostics == ('invalid_search_url',)


def test_partial_public_projection_both_entrypoints_without_private_io(monkeypatch):
    nav = '<nav class="pagination"><span class="PagerCurrentPage">1</span>' + link(
        '%2525u00c9t%C3%A9', '&GRID_PAGE=1', '2') + '</nav>'
    page = parse_public_search(body(card(1, FREE) + card(2), 3, nav), URL)
    calls = []
    def fetch(query, *, page=0, field='all'):
        calls.append((query, page, field))
        return observed
    observed = page
    monkeypatch.setattr(client, 'fetch_public_search', fetch)
    monkeypatch.setattr(public_provider, 'fetch_public_search', fetch)
    private = NumilogSession(credential_id='fictional', label='', credentials={}, options={},
                             config={}, diagnostics=None)
    private.library = lambda: pytest.fail('private inventory')
    public = public_provider.NumilogPublicSession(
        credential_id='__public__', label='', credentials={}, options={})
    try:
        public.connect()
        for session in (private, public):
            response = session.search_with_response_facets(QUERY, 'catalog')
            assert len(response.results) == len(response.public_notices) == 2
            assert response.partial and response.catalogue_complete is not True
            assert response.results[0].metadata['free_offer_observed'] is True
            assert all(not r.owned and not r.downloadable for r in response.results)
        assert calls == [(QUERY, 0, 'all'), (QUERY, 0, 'all')]
    finally:
        public.close()
        private.close()



def test_native_unicode_client_follows_only_admitted_canonical_link(monkeypatch):
    from cifereca.plugin_api import ProviderCapabilityError
    import httpx

    native = '%u00c9t%C3%A9'
    nav = ('<nav class="pagination"><span class="PagerCurrentPage">1</span>'
           + link(native, '&GRID_PAGE=1', '2') + '</nav>')
    requests, parameters = [], []
    payload = [body(card(1), 2, nav)]
    def handle(request):
        requests.append((request.method, str(request.url)))
        assert 'authorization' not in request.headers and 'cookie' not in request.headers
        return httpx.Response(200, headers={'content-type': 'text/html'}, text=payload[0])
    def factory(**kwargs):
        parameters.append(kwargs)
        return httpx.Client(transport=httpx.MockTransport(handle),
                            headers=kwargs.get('headers'),
                            follow_redirects=kwargs['follow_redirects'],
                            trust_env=kwargs['trust_env'])
    monkeypatch.setattr(client.HTTPX_TRANSPORT, 'client', factory)
    session = public_provider.NumilogPublicSession(
        credential_id='__public__', label='', credentials={}, options={})
    try:
        session.connect()
        first = session.browse_public_search(QUERY)
        assert first.next_url == public_search_url(QUERY, 1)
        assert requests == [('GET', URL)]
        raw_url = 'https://www.numilog.com' + SEARCH_PATH + '?mode=brSimple&query=' + native + '&GRID_PAGE=1'
        with pytest.raises(ProviderCapabilityError, match='unverified_navigation'):
            session.follow_public_link(raw_url)
        assert requests == [('GET', URL)]
        payload[0] = body(card(2), 2)
        later = session.follow_public_link(first.next_url)
        assert later.page_index == 1 and later.items[0].record_id != first.items[0].record_id
        assert requests == [('GET', URL), ('GET', first.next_url)]
        assert all(not row.owned and not row.downloadable for row in later.items)
        assert all(not p['follow_redirects'] and not p['trust_env'] for p in parameters)
        assert all('cookies' not in p and 'Authorization' not in p['headers'] for p in parameters)
    finally:
        session.close()
