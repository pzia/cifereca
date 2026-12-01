"""Minimal expurgated structures from the six #8553 terrain bodies."""
import httpx
import pytest

from test_biblioaccess_catalogue_provider import _session, provider


def _title(body):
    return '<main id="body"><div class="title">' + body + '</div></main>'


def _cards():
    return '<main id="body"><div class="container-fluid"><div class="row justify-content-center mt-2"><div class="col-lg-9">' + "".join(
        f'<div><div class="row"><div class="col-lg-3 col-sm-3 col-4 img-shadow-1 text-center">'
        f'<a href="/1409/Catalog/Book/{i}/titre"><img src="/synthetic.png"></a></div>'
        f'<div class="col-lg-9 col-sm-9 col-8"><div class="row"><div class="col-lg-8 col-sm-8 text-md-left">'
        f'<div class="title"><a href="/1409/Catalog/Book/{i}/titre">Titre {i}</a></div>'
        '<div class="authors">Auteur fictif</div><div class="publisher">Éditeur fictif</div>'
        '<div class="desc truncate-text">Description fictive</div></div></div></div></div></div>'
        for i in range(101, 106)
    ) + '</div></div></div></main>'


def test_direct_summary_five_public_notices_no_navigation_or_rights():
    calls = []
    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/1409/Catalog/SearchResultSummary"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        return httpx.Response(200, headers={"content-type": "text/html"}, text=(
            _cards() + _title('<a href="/1409/Catalog/Book/101/titre">Titre 101</a>')
            '<a href="/1717/Catalog/Book/999/x">Autre tenant</a>'
            '<a href="/1409/Account/Loans">Compte</a>'
            '<a rel="next" href="/1409/Catalog/Search?query=roman&amp;pageindex=1">Suivant</a>'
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
    _title('<a href="/1717/Catalog/Book/1/x">Autre tenant</a>'),
    _title('<a href="/1409/Catalog/Book/1/x?ticket=fictif">Lien privé</a>'),
    _title('<a href="/1409/Catalog/Book/1/x" href="/1409/Catalog/Book/2/x">Ambigu</a>'),
    _title('<a href="/1409/Catalog/Book/1/x">A</a><a href="/1409/Catalog/Book/1/x">B</a>'),
    '<div hidden>' + _title('<a href="/1409/Catalog/Book/1/x">Titre</a>') + '</div>',
    _title('<a href="/1409/Catalog/Book/1/x">Voir la fiche</a>'),
    '<a href="/1409/Catalog/Book/1/x">Titre hors zone</a>',
    '<div class="title"><a href="/1409/Catalog/Book/1/x">Titre hors main</a></div>',
    _title('<a href="/1409/Catalog/Book/1/x"><img src="/synthetic.png"></a>'),
    '<form action="/Account/Login"></form>' + _cards(),
    '<input type="password">' + _cards(),
    '<meta http-equiv="refresh" content="0">' + _cards(),
    '<p>Aucun résultat pour la recherche roman</p>' + _cards(),
    '<p>Aucun résultat pour la recherche autre</p>' + _cards(),
    '<span>Aucun résultat pour la recherche "roman".</span>' + _cards(),
    '<span>Aucun résultat pour la recherche "autre".</span>',
    '<span>Aucun résultat pour la recherche "roman"</span>',
    '<span hidden>Aucun résultat pour la recherche "roman".</span>',
    '<base href="https://evil.example/">' + _cards(),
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
    ("roman fictif", '<main id="body"><div class="row justify-content-center mt-2"><div class="col-lg-9"><span>Aucun résultat pour la recherche "roman fictif".</span></div></div></main>'),
    ("Été", '<main id="body"><div class="row justify-content-center mt-2"><div class="col-lg-9"><span>Aucun résultat pour la recherche &quot;Été&quot;.</span></div></div></main>'),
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
