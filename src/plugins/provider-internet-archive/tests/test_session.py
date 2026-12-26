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


def delivery_payload(*files, **changes):
    from ia_metadata import CC0
    payload = {
        "metadata": book(licenseurl=CC0),
        "files": list(files) or [{
            "name": "sample.pdf", "format": "Text PDF", "source": "derivative",
            "size": "123", "sha1": "a" * 40, "md5": "b" * 32,
        }],
        "d1": "ia903205.us.archive.org",
        "d2": "ia803205.us.archive.org",
        "dir": "/16/items/sample-book",
        "server": "ia903205.us.archive.org",
    }
    payload.update(changes)
    return payload


def delivery_response(payload):
    return httpx.Response(200, json=payload)


def test_search_one_page_and_no_ownership(session):
    s, calls, responses = session
    responses.append(search_response(book(language="eng")))
    result = s.search_with_response_facets("sample", scope="catalog")
    row = result.results[0]
    assert len(result.public_notices) == 1 and not result.catalogue_complete
    assert row.record_id == "sample-book" and row.downloadable is False
    assert row.owned is False and row.download_url is None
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
    assert item.downloadable is False and item.download_url is None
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


def test_delivery_evidence_reobserves_and_revokes_changed_rights(session):
    from ia_metadata import CC0
    s, calls, responses = session
    payload = delivery_payload()
    responses.extend([
        search_response(book()), delivery_response(payload),
        delivery_response(dict(payload, metadata=book(
            licenseurl=CC0, **{"access-restricted-item": "true"}))),
    ])
    item = s.search("sample")[0]
    assert len(s._delivery_evidence(item)) == 1
    assert s._delivery_evidence(item) == ()
    assert len(calls) == 3
    assert item.downloadable is False and item.download_url is None


def test_distinct_offers_require_explicit_exact_selection(session, tmp_path):
    s, calls, responses = session
    pdf = {"name": "sample.pdf", "format": "Text PDF", "source": "derivative",
           "size": "123", "sha1": "a" * 40, "md5": "b" * 32}
    epub = {"name": "sample.epub", "format": "EPUB", "source": "derivative",
            "size": "456", "sha1": "c" * 40, "md5": "d" * 32}
    payload = delivery_payload(pdf, epub)
    responses.extend([search_response(book()), delivery_response(payload),
                      delivery_response(payload), delivery_response(payload)])
    item = s.search("sample")[0]
    offers = s.acquisition_offers(item)
    assert {offer.format for offer in offers} == {"epub", "pdf"}
    assert len({offer.offer_id for offer in offers}) == 2
    assert all(offer.preferred_format == "" for offer in offers)
    with pytest.raises(ProviderError, match="selection"):
        s.download_direct(item, tmp_path)
    assert len(calls) == 2

    selected_id = next(offer.offer_id for offer in offers if offer.format == "pdf")
    with pytest.raises(ProviderError, match="confirmation explicite"):
        s.select_acquisition_offer(item, selected_id)
    assert len(calls) == 2 and not item.downloadable
    selected = s.select_acquisition_offer(item, selected_id, confirmed=True)
    assert item.downloadable is True and item.owned is False
    assert item.format == "PDF" and item.download_url == selected.source["url"]
    assert item.metadata["ia_acquisition_selection"] == {
        "offer_id": selected.offer_id,
        "evidence_id": selected.metadata["evidence_id"],
        "format": "pdf",
        "url": selected.source["url"],
        "confirmed": True,
    }
    fetched = []

    def prepare(target_dir):
        def fetch(source, path):
            fetched.append((source, path))
            path.write_bytes(b"x" * source["expected_size"])
            return path
        return fetch

    s.prepare_download = prepare
    path, url = s.download_direct(item, tmp_path)
    assert path.suffix == ".pdf" and path.read_bytes() == b"x" * 123
    assert url == selected.source["url"] and len(fetched) == 1
    source = fetched[0][0]
    assert source["url"].endswith("/sample.pdf")
    assert source["expected_format"] == "pdf" and source["expected_size"] == 123
    assert source["expected_sha1"] == "a" * 40 and source["expected_md5"] == "b" * 32
    assert source["redirect_policy"] == "attested_https" and source["overwrite"] is False
    assert source["allowed_urls"] == selected.source["allowed_urls"]
    assert len(calls) == 4


def test_download_refuses_fresh_evidence_change_without_fetch(session, tmp_path):
    s, calls, responses = session
    payload = delivery_payload()
    changed = delivery_payload()
    changed["files"][0]["sha1"] = "c" * 40
    responses.extend([search_response(book()), delivery_response(payload),
                      delivery_response(payload), delivery_response(changed)])
    item = s.search("sample")[0]
    offer = s.acquisition_offers(item)[0]
    s.select_acquisition_offer(item, offer.offer_id, confirmed=True)
    s.prepare_download = lambda target_dir: pytest.fail("broker must not be activated")
    with pytest.raises(ProviderError, match="offre"):
        s.download_direct(item, tmp_path)
    assert len(calls) == 4
    assert not list(tmp_path.iterdir())


def test_download_allows_fresh_server_alias_change_only(session, tmp_path):
    s, calls, responses = session
    payload = delivery_payload()
    changed = delivery_payload(server=payload["d2"])
    responses.extend([search_response(book()), delivery_response(payload),
                      delivery_response(payload), delivery_response(changed)])
    item = s.search("sample")[0]
    offer = s.acquisition_offers(item)[0]
    s.select_acquisition_offer(item, offer.offer_id, confirmed=True)
    fetched = []

    def prepare(target_dir):
        def fetch(source, path):
            fetched.append(source)
            path.write_bytes(b"x" * source["expected_size"])
            return path
        return fetch

    s.prepare_download = prepare
    path, url = s.download_direct(item, tmp_path)
    assert path.read_bytes() == b"x" * 123
    assert url == offer.source["url"]
    assert fetched[0]["allowed_urls"] == offer.source["allowed_urls"]
    assert len(calls) == 4


def test_unknown_or_ambiguous_selection_never_mutates_item(session):
    s, calls, responses = session
    payload = delivery_payload(
        {"name": "one.epub", "format": "EPUB", "source": "original",
         "size": "123", "sha1": "a" * 40, "md5": "b" * 32},
        {"name": "two.epub", "format": "EPUB", "source": "derivative",
         "size": "456", "sha1": "c" * 40, "md5": "d" * 32},
    )
    responses.extend([search_response(book()), delivery_response(payload),
                      delivery_response(payload)])
    item = s.search("sample")[0]
    before = dict(item.metadata)
    with pytest.raises(ProviderError, match="offre"):
        s.select_acquisition_offer(item, "internet-archive:unknown", confirmed=True)
    assert item.metadata == before and not item.downloadable and item.download_url is None
    assert len(calls) == 2


def test_configured_anonymous_credential_keeps_public_notices(monkeypatch):
    monkeypatch.setattr(ia, "_reserve", lambda host: None)

    def handler(request):
        original = search_response(book())
        return httpx.Response(original.status_code, headers=original.headers,
                              stream=httpx.ByteStream(original.content))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(ia.HTTPX_TRANSPORT, "client", lambda **kw: client)
    session = ia.InternetArchiveSession(
        credential_id="legacy", label="", credentials={},
        options={"contact": "fixture@example.test"}, config={}, diagnostics=None,
    )
    assert session.connect() == [] and session.accounts == []
    result = session.search_with_response_facets("sample", scope="catalog")
    assert len(result.results) == len(result.public_notices) == 1
    assert result.results[0].source_credential == "legacy"
    session.close()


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
