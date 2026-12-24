"""Synthetic HTTP fixtures; no real supplier requests or files."""
import httpx
import pytest

import cifereca_internet_archive as ia
from cifereca.plugin_api import ProviderCapabilityError, ProviderError
from test_ia_metadata import book


@pytest.fixture
def session(monkeypatch):
    calls = []
    responses = []
    monkeypatch.setattr(ia, "_reserve", lambda host: None)
    monkeypatch.setattr(ia, "_cooldown", lambda host, value: None)

    def handler(request):
        calls.append(request)
        assert responses, "Unexpected request"
        original = responses.pop(0)
        # MockTransport must expose an unread stream, like a real HTTP socket.
        return httpx.Response(original.status_code, headers=original.headers,
                              stream=httpx.ByteStream(original.content))

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    monkeypatch.setattr(ia.HTTPX_TRANSPORT, "client", lambda **kw: client)
    session = ia.InternetArchiveSession(
        credential_id="__public__", label="", credentials={},
        options={"contact": "fixture@example.test"}, config={}, diagnostics=None,
    )
    assert session.connect() == []
    yield session, calls, responses
    session.close()


def search_response(*docs, start=0, total=None):
    return httpx.Response(200, json={"response": {"docs": list(docs), "start": start,
                                                   "numFound": len(docs) if total is None else total}})


def test_search_one_page_and_no_ownership(session):
    s, calls, responses = session
    responses.append(search_response(book(language="eng")))
    result = s.search_with_response_facets("sample", scope="catalog")
    row = result.results[0]
    assert len(result.public_notices) == 1 and not result.catalogue_complete
    assert row.record_id == "sample-book" and row.downloadable is False
    assert row.owned is False and row.download_url is None
    assert s.acquisition_offers(row) == []
    assert len(calls) == 1 and calls[0].url.host == "archive.org"
    assert s.search("sample")[0].id == row.id
    assert len(calls) == 1


def test_page_and_duplicate_refusal(session):
    s, calls, responses = session
    responses.append(search_response(book(), book(), dict(book(), identifier="other"), start=20, total=100))
    assert [r.record_id for r in s.search("sample", page=1)] == ["other"]
    assert s.last_search_warnings and calls[0].url.params["page"] == "2"
    with pytest.raises(ProviderCapabilityError):
        s.search("sample", page=True)
    assert len(calls) == 1


def test_detail_exact_edition_and_restricted_inventory(session):
    s, calls, responses = session
    responses.extend([
        search_response(book()),
        httpx.Response(200, json={"metadata": book(openlibrary_edition="OL123M", **{
            "access-restricted-item": "true"}), "files": [
                {"name": "sample.pdf", "format": "Text PDF", "size": "123"}]}),
        httpx.Response(200, json={"key": "/books/OL123M", "ocaid": "sample-book", "title": "Edition"}),
    ])
    item = s.search("sample")[0]
    detail = s.holdings(item)
    assert "restreint" in detail.availability_label
    assert item.metadata["ia_file_inventory"][0]["restricted"]
    assert item.metadata["openlibrary_edition_evidence"]["title"] == "Edition"
    assert item.downloadable is False and s.acquisition_offers(item) == []
    assert [r.url.host for r in calls] == ["archive.org", "archive.org", "openlibrary.org"]


@pytest.mark.parametrize("response", [
    httpx.Response(429), httpx.Response(503),
    httpx.Response(302, headers={"location": "https://foreign.example.test/data"}),
    httpx.Response(200, content=b'{"response": {}, "response": {}}', headers={"content-type":"application/json"}),
    httpx.Response(200, content=b"{}", headers={"content-type":"text/html"}),
])
def test_failure_never_negative_or_retried(session, response):
    s, calls, responses = session
    responses.append(response)
    with pytest.raises(ProviderError):
        s.search("sample")
    assert len(calls) == 1


def test_wrong_item_scope_never_fetches(session):
    s, calls, responses = session
    responses.append(search_response(book()))
    item = s.search("sample")[0]
    item.source_credential = "different"
    with pytest.raises(ProviderCapabilityError):
        s.holdings(item)
    assert len(calls) == 1


def test_metadata_identity_mismatch_refused(session):
    s, calls, responses = session
    responses.extend([search_response(book()), httpx.Response(200, json={
        "metadata": dict(book(), identifier="other"), "files": []})])
    with pytest.raises(ProviderError, match="identity_mismatch"):
        s.holdings(s.search("sample")[0])
    assert len(calls) == 2


def test_format_filter_is_not_authoritative_empty(session):
    s, calls, responses = session
    result = s.search_with_response_facets("sample", content_types=("epub",))
    assert result.partial and result.catalogue_complete is False
    assert not calls


def test_delivery_evidence_reobserves_and_never_grants_offer(session):
    from ia_metadata import CC0
    s, calls, responses = session
    payload = {"metadata": book(licenseurl=CC0), "files": [
        {"name": "sample.pdf", "format": "Text PDF", "source": "derivative",
         "size": "123", "sha1": "a" * 40, "md5": "b" * 32}]}
    responses.extend([search_response(book()), httpx.Response(200, json=payload),
                      httpx.Response(200, json=dict(payload, metadata=book(
                          licenseurl=CC0, **{"access-restricted-item": "true"})))])
    item = s.search("sample")[0]
    assert len(s._delivery_evidence(item)) == 1
    assert s._delivery_evidence(item) == ()
    assert s.acquisition_offers(item) == []
    assert len(calls) == 3
    assert item.downloadable is False and item.download_url is None


@pytest.mark.parametrize("value,delay", [
    ("120", 120), ("Tue, 14 Nov 2023 22:15:20 GMT", 120),
    ("bad-date", 60), (None, 60), ("0", 1),
])
def test_retry_after_uses_both_standard_forms(monkeypatch, value, delay):
    monkeypatch.setattr(ia, "_NEXT", {"archive.org": 0.0})
    monkeypatch.setattr(ia.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(ia.time, "time", lambda: 1700000000.0)
    ia._cooldown("archive.org", value)
    assert ia._NEXT["archive.org"] == 10 + delay
