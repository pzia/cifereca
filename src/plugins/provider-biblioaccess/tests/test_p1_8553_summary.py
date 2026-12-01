"""Expurgated synthetic structures from six #8553 HTTP 200 bodies (30/11).

Cold: two positive and two explicit zero; warm: two positive repeats.
No raw HTML, real search term, book identifier, token or account data.
"""
import httpx
import pytest

from test_biblioaccess_catalogue_provider import _session, provider
from biblioaccess_observations import (
    extract_summary_catalogue_links, search_summary_url, summary_attests_zero,
)


def _layout(content):
    return '<main id="body"><div class="container-fluid"><div class="row"><div class="col-lg-9">' + content + '</div></div></div></main>'


def _title(href, title):
    return f'<div class="title"><a href="{href}">{title}</a></div>'


def _cards():
    return "".join(
        f'<div><div class="row"><div class="col-lg-3 col-sm-3 col-4 img-shadow-1 text-center"><a href="/1409/Catalog/Book/{i}/titre"><img src="cover.png"></a></div>'
        f'<div class="col-lg-9 col-sm-9 col-8"><div class="row"><div class="col-lg-8 col-sm-8 text-md-left">'
        + _title(f"/1409/Catalog/Book/{i}/titre", f"Titre {i}")
        + '<div class="authors">Auteur fictif</div><div class="publisher">Éditeur fictif</div>'
        + '<div class="desc truncate-text">Description fictive</div></div></div></div></div></div>'
        for i in range(101, 106)
    )


def test_direct_summary_five_public_notices_no_navigation_or_rights():
    calls = []
    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/1409/Catalog/SearchResultSummary"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        return httpx.Response(200, headers={"content-type": "text/html"}, text=(
            _layout(_cards() + _title("/1409/Catalog/Book/101/titre", "Titre 101")
            + _title("/1717/Catalog/Book/999/x", "Autre tenant")
            + _title("/1409/Account/Loans", "Compte")
            + '<a href="/1409/Catalog/Search?query=roman&amp;type=1">Voir les 22 résultats...</a>')
        ))

    session, client = _session(handler)
    try:
        session.connect()
        response = session.search_with_response_facets("roman")
        assert [row.record_id for row in response.results] == [str(i) for i in range(101, 106)]
        assert len(response.public_notices) == 5
        assert response.partial is True and response.catalogue_complete is False
        assert response.terminal_empty is False
        assert all(not row.owned and not row.downloadable and row.download_url is None
                   for row in response.results)
        assert session.last_search_warnings
        assert len(calls) == 1
        assert len(session.search("roman")) == 5
        assert session.search("roman", page=1) == []
        assert session.last_search_warnings
        assert len(calls) == 3
        assert not client._last_search_ids
    finally:
        session.close()


@pytest.mark.parametrize("body", [
    _layout(_title("/1717/Catalog/Book/1/x", "Autre tenant")),
    _layout(_title("/1409/Catalog/Book/1/x?ticket=fictif", "Lien privé")),
    _layout('<div class="title"><a href="/1409/Catalog/Book/1/x" href="/1409/Catalog/Book/2/x">Ambigu</a></div>'),
    _layout(_title("/1409/Catalog/Book/1/x", "A") + _title("/1409/Catalog/Book/1/x", "B")),
    _layout(_title("/1409/Catalog/Book/1/x", "A") + _title("/1409/Catalog/Book/1/y", "A")),
    _layout('<div hidden>' + _title("/1409/Catalog/Book/1/x", "Titre") + '</div>'),
    _layout('<div style="opacity:0">' + _title("/1409/Catalog/Book/1/x", "Titre") + '</div>'),
    _layout('<div aria-hidden=" true ">' + _title("/1409/Catalog/Book/1/x", "Titre") + '</div>'),
    _layout(_title("/1409/Catalog/Book/1/x", "Voir la fiche")),
    _layout(_title("/1409/Catalog/Book/1/x", "<b>Titre</b>")),
    _title("/1409/Catalog/Book/1/x", "Hors résultat"),
    _layout('<a href="/1409/Catalog/Book/1/x">Hors titre</a>'),
    '<main id="body">' + _title("/1409/Catalog/Book/1/x", "Hors colonne") + '</main>',
    _layout(_cards()) + _layout("Autre main"),
    '<form action="/Account/Login"></form>' + _layout(_cards()),
    '<input type="password">' + _layout(_cards()),
    '<meta http-equiv="refresh" content="0">' + _layout(_cards()),
    '<p>Aucun résultat pour la recherche roman</p>' + _layout(_cards()),
    '<p>Aucun résultat pour la recherche autre</p>' + _layout(_cards()),
    '<base href="https://evil.example/">' + _layout(_cards()),
])
def test_summary_unqualified_is_never_zero_or_positive(body):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, headers={"content-type": "text/html"}, text=body)
    session, _ = _session(handler)
    try:
        session.connect()
        with pytest.raises(provider.ProviderError, match="search_unavailable"):
            session.search_with_response_facets("roman")
        assert len(calls) == 1
    finally:
        session.close()


@pytest.mark.parametrize("query,body", [
    ("roman", "<p>Aucun résultat pour la recherche roman</p>"),
    ("Été", "<div>Aucun résultat pour la recherche <strong>Été</strong></div>"),
    ("roman", _layout('<span>Aucun résultat pour la recherche "roman".</span>')),
    ("Été", _layout('<span>Aucun résultat pour la recherche "Été".</span>')),
])
def test_summary_explicit_zero_keeps_existing_guard(query, body):
    session, _ = _session(lambda _: httpx.Response(
        200, headers={"content-type": "text/html"}, text=body))
    try:
        session.connect()
        response = session.search_with_response_facets(query)
        assert response.results == [] and response.terminal_empty
        assert response.catalogue_complete is True and response.partial is False
    finally:
        session.close()


@pytest.mark.parametrize("query", [
    "roman exemple", "roman", "roman exemple", "roman",
], ids=["cold_a", "cold_b", "warm_a", "warm_b"])
def test_observed_positive_summary_shape(query):
    url = search_summary_url(query)
    # The repeated warm summaries retain the same shape as their cold witness.
    encoded = url.split("?", 1)[1]
    body = _layout(_cards() + f'<a href="/1409/Catalog/Search?{encoded}&amp;type=1">Voir les 22 résultats...</a>')
    observation = extract_summary_catalogue_links(url, body)
    assert observation.book_ids == tuple(str(i) for i in range(101, 106))
    assert dict(observation.book_urls) == {
        str(i): f"https://www.biblioaccess.com/1409/Catalog/Book/{i}/titre"
        for i in range(101, 106)
    }
    assert dict(observation.book_titles) == {str(i): f"Titre {i}" for i in range(101, 106)}
    assert observation.completeness == "partial" and observation.next_page_url is None
    assert not summary_attests_zero(url, body)


@pytest.mark.parametrize("body", [
    '<span>Aucun résultat pour la recherche "roman".</span>',
    _layout('<span>Aucun résultat pour la recherche "autre".</span>'),
    _layout('<span>Aucun résultat pour la recherche "roman"</span>'),
    _layout('<span>Aucun résultat pour la recherche "roman". Suite</span>'),
    _layout('<span hidden>Aucun résultat pour la recherche "roman".</span>'),
    _layout('<span style="opacity:0">Aucun résultat pour la recherche "roman".</span>'),
    _layout('<span>Aucun résultat pour la recherche "roman".</span>' + _cards()),
    _layout('<span>Aucun résultat pour la recherche "roman".</span>') + '<a href="/1409/Catalog/Search?query=roman">Résultats</a>',
    _layout('<span>Aucun résultat pour la recherche "roman".</span>') + '<form action="/Account/Login"></form>',
    '<base href="https://evil.example/">' + _layout('<span>Aucun résultat pour la recherche "roman".</span>'),
])
def test_native_zero_refuses_unqualified_or_contradictory_evidence(body):
    url = search_summary_url("roman")
    assert not summary_attests_zero(url, body)
    assert not extract_summary_catalogue_links(url, body).book_ids
