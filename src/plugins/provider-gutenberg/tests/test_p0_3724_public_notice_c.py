"""Gutenberg documentary envelope: actual OPDS parser and durable Core C.

All HTTP bodies are synthetic and no acquisition is executed.
"""
from types import SimpleNamespace
from types import SimpleNamespace as NS

import httpx
import pytest

from cifereca_gutenberg import GutenbergSession, DEFAULT_OPDS_SEARCH_URL
from cifereca.core.search_orchestration import (
    _public_rows_from_response, _mirror_remote_results,
)
from cifereca.core.notice_cover_repository import read_notice_cover, evict_notice_cover
from cifereca.core.notice_c_cover_index import read_consolidated_notice_cover
from cifereca.core.notice_c_public_search import search_public_notice_c
from cifereca.core.notice_c_known_projection import merge_public_notice_c_known_rows
from cifereca.storage import Storage
from cifereca.config import Config
from cifereca.diagnostics import Diagnostics
from cifereca.services import LibraryService
from cifereca.core.search_orchestration import capture_search_read_scope


ENTRY = """<entry>
<id>http://www.gutenberg.org/ebooks/42</id><title>Exact OPDS book</title>
<author><name>Example Writer</name></author>
<dcterms:language>en</dcterms:language><dcterms:issued>2020</dcterms:issued>
<updated>2026-01-01T00:00:00Z</updated>
<rights>public claim not an entitlement</rights>
<link rel="alternate" type="text/html" href="/ebooks/42"/>
<link rel="http://opds-spec.org/acquisition" type="application/epub+zip"
 href="/ebooks/42.epub3.images"/>
<link rel="http://opds-spec.org/image" href="/unsafe-cover.jpg?token=secret"/>
</entry>"""


def make_session(entries=ENTRY, *, credential="__public__", credentials=None, options=None,
                 feed_base=None):
    calls = []
    base = f' xml:base="{feed_base}"' if feed_base is not None else ""
    content = ('<feed xmlns="http://www.w3.org/2005/Atom" '
               'xmlns:dcterms="http://purl.org/dc/terms/"' + base + '>'
               + entries + '</feed>').encode()
    obj = GutenbergSession(
        credential_id=credential, label="Gutenberg", credentials=credentials or {},
        options={"contact": "fixture@example.test", **(options or {})},
        config={}, diagnostics=None,
    )
    obj.client.close()
    obj.client = httpx.Client(transport=httpx.MockTransport(
        lambda request: (calls.append(request) or httpx.Response(200, content=content))
    ))
    obj.connect()
    return obj, calls


def test_catalogue_envelope_same_call_persists_and_legacy_offer_remains(tmp_path, monkeypatch):
    session, calls = make_session()
    db = Storage(tmp_path / "state.sqlite")
    parses = []
    original = session._read_atom_feed

    def read(*args, **kwargs):
        parses.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(session, "_read_atom_feed", read)
    try:
        assert session.connected and session.accounts == []
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        assert len(calls) == len(parses) == 1
        assert response.partial is False and response.catalogue_complete is False
        raw, = response.results
        declaration, = response.public_notices
        assert declaration.result is raw
        assert raw.source_collection == "public_catalog"
        assert raw.downloadable is raw.owned is False
        assert raw.download_url is raw.thumbnail_url is raw.description is None
        assert raw.friendly_url == "https://www.gutenberg.org/ebooks/42"
        assert "rights" not in raw.metadata and "opds_detail_url" not in raw.metadata
        row, = _public_rows_from_response(response, session)
        assert _mirror_remote_results(SimpleNamespace(storage=db), [row],
                                      identity_id="alice", require_public_cover_witness=True) == 1
        exact = row._core_notice_cover_document_ref
        canonical = row._core_notice_canonical_cover_document_ref
        source = read_notice_cover(db, exact)
        assert source.attribute.state == "pending"
        c = read_consolidated_notice_cover(db, canonical)
        facts = c.sources[0].public_bibliography
        assert facts.title == "Exact OPDS book"
        assert facts.language_observation.languages == ("en",)
        assert evict_notice_cover(db, exact, expected_epoch=source.epoch)
        assert db.entitlements() == [] and db.acquisitions() == []
        # Separate explicit legacy search still returns the delivery offer;
        # it is not the documentary row and does not imply ownership.
        offer, = session.search("Exact OPDS book")
        assert offer.downloadable is True and offer.owned is False
        assert offer.download_url == "https://www.gutenberg.org/ebooks/42.epub3.images"
        assert session.acquisition_offers(offer)[0].source["url"] == offer.download_url
        assert len(calls) == len(parses) == 2
    finally:
        session.close()
        db.close()

    db = Storage(tmp_path / "state.sqlite")
    try:
        page = search_public_notice_c(db, "Exact OPDS book", group_by_document=True)
        known, = merge_public_notice_c_known_rows([], page, identity_id="bob")
        assert known["_cover_document_ref"] == canonical
        assert known["metadata"]["languages"] == ["en"]
        assert db.entitlements() == [] and db.acquisitions() == []
    finally:
        db.close()


@pytest.mark.parametrize("entries", [
    ENTRY + ENTRY,
    ENTRY.replace("<id>http://www.gutenberg.org/ebooks/42</id>", ""),
    ENTRY.replace("<title>Exact OPDS book</title>", ""),
    ENTRY.replace('href="/ebooks/42.epub3.images"', 'href="/ebooks/43.epub3.images"'),
])
def test_ambiguous_or_incomplete_record_is_not_a_public_occurrence(entries):
    session, calls = make_session(entries)
    try:
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        assert response.results == [] and response.public_notices == ()
        assert response.partial is True
        assert len(calls) == 1
    finally:
        session.close()


@pytest.mark.parametrize("kwargs", [
    {"credential": "private"},
    {"credentials": {"secret": "fixture"}},
    {"options": {"opds_search_url": "https://example.test/search"}},
])
def test_unqualified_session_does_not_search_under_public_contract(kwargs):
    session, calls = make_session(**kwargs)
    try:
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        assert response.results == [] and response.public_notices == ()
        assert response.partial is True and calls == []
    finally:
        session.close()


@pytest.mark.parametrize("extra", [
    '<link rel="alternate" type="text/html" href="/ebooks/43"/>',
    '<link rel="subsection" href="/ebooks/42.opds"/><link rel="subsection" href="/ebooks/43.opds"/>',
])
def test_secondary_coordinate_cannot_be_hidden_behind_first_link(extra):
    for entries in (ENTRY.replace("</entry>", extra + "</entry>"),
                    ENTRY.replace("<id>", extra + "<id>", 1)):
        session, calls = make_session(entries)
        try:
            response = session.search_with_response_facets("Exact OPDS book", "catalog")
            assert response.results == [] and response.public_notices == ()
            assert response.partial is True
            assert len(calls) == 1
        finally:
            session.close()


@pytest.mark.parametrize("extra,expected", [
    ("<dcterms:issued>2020</dcterms:issued>", "2020"),
    ("<dcterms:issued>2021</dcterms:issued>", None),
    ("<dcterms:issued>invalid</dcterms:issued>", None),
    ("<dcterms:issued><other>2020</other></dcterms:issued>", None),
])
def test_publication_date_requires_consistent_explicit_issued_fields(extra, expected):
    session, calls = make_session(ENTRY.replace("</entry>", extra + "</entry>"))
    try:
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        row, = response.results
        assert row.published_at == expected
        assert response.public_notices[0].result is row
        assert len(calls) == 1
        # Legacy offer semantics are deliberately unchanged.
        legacy, = session.search("Exact OPDS book")
        assert legacy.published_at == "2020"
        assert legacy.downloadable is True
    finally:
        session.close()


@pytest.mark.parametrize("extra,expected", [
    ('<link rel="alternate" type="text/html" href="/ebooks/42"/>',
     "https://www.gutenberg.org/ebooks/42"),
    ('<link rel="alternate" type="text/html" href="https://example.test/other"/>', None),
])
def test_web_fact_requires_unique_direct_atom_alternate(extra, expected):
    session, calls = make_session(ENTRY.replace("</entry>", extra + "</entry>"))
    try:
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        row, = response.results
        assert row.friendly_url == expected
        assert ("public_url_evidence" in row.metadata) is (expected is not None)
        assert row.download_url is None and row.downloadable is False
        assert len(calls) == 1
    finally:
        session.close()


@pytest.mark.parametrize("types,count,partial", [
    ((), 1, False),
    (("epub",), 1, False),
    (("EPUB",), 1, False),
    (("ebook",), 1, False),
    (("epub", "pdf"), 1, True),
    (("pdf",), 0, True),
    (("mp3",), 0, True),
])
def test_documentary_format_filter_accepts_core_ui_epub_family(types, count, partial):
    session, calls = make_session()
    try:
        response = session.search_with_response_facets(
            "Exact OPDS book", "catalog", content_types=types,
        )
        assert len(response.results) == len(response.public_notices) == count
        assert response.partial is partial
        assert response.catalogue_complete is False
        assert len(calls) == count
        assert bool(session.last_search_warnings) is partial
        if count:
            row, = response.results
            assert row.format == "EPUB"
            assert response.public_notices[0].result is row
            assert row.downloadable is False and row.download_url is None
        # A new supported call must not inherit earlier format warnings.
        again = session.search_with_response_facets("Exact OPDS book", "catalog",
                                                    content_types=("epub",))
        assert len(again.results) == 1 and again.partial is False
        assert session.last_search_warnings == []
        assert len(calls) == count + 1
    finally:
        session.close()


@pytest.mark.parametrize("types", [None, "epub", (None,), ("x" * 81,)])
def test_malformed_documentary_format_filter_does_not_query(types):
    from cifereca.plugin_api import ProviderCapabilityError

    session, calls = make_session()
    try:
        with pytest.raises(ProviderCapabilityError, match="unsupported_content_type"):
            session.search_with_response_facets("Exact OPDS book", "catalog",
                                                content_types=types)
        assert calls == []
    finally:
        session.close()


@pytest.mark.parametrize("alternate", ["exact", "absent", "ambiguous"])
def test_gutenberg_web_choice_requires_observed_alternate_after_restart(tmp_path, alternate):
    from cifereca.core.notice_c_web_choices import (
        read_public_web_choices, resolve_public_web_choice,
    )
    from contextlib import closing

    expected = "https://www.gutenberg.org/ebooks/42"
    entries = ENTRY
    if alternate == "absent":
        entries = entries.replace('<link rel="alternate" type="text/html" href="/ebooks/42"/>', "")
    elif alternate == "ambiguous":
        entries = entries.replace(
            "</entry>", '<link rel="alternate" type="text/html" href="https://example.test/other"/></entry>',
        )
    session, calls = make_session(entries)
    filename = tmp_path / "web.sqlite"
    try:
        with closing(Storage(filename)) as db:
            response = session.search_with_response_facets("Exact OPDS book", "catalog")
            row, = _public_rows_from_response(response, session)
            assert _mirror_remote_results(SimpleNamespace(storage=db), [row],
                                          identity_id="alice", require_public_cover_witness=True) == 1
            exact = row._core_notice_cover_document_ref
            canonical = row._core_notice_canonical_cover_document_ref
            snapshot = read_consolidated_notice_cover(db, canonical)
            menu = read_public_web_choices(db, canonical)
            assert menu.epoch == snapshot.epoch
            if alternate == "exact":
                ref, = snapshot.catalogue_web_references
                choice, = menu.choices
                assert ref.url == expected
                assert ref.evidence == session.provider_id + ".public_search_record_identifier"
                assert ref.provider_id == choice.provider_id == session.provider_id
                assert ref.record_id == choice.record_id == "42"
                assert ref.access_mode == "public"
                assert resolve_public_web_choice(db, canonical, expected_epoch=menu.epoch,
                                                 choice_id=choice.choice_id) == expected
            else:
                assert snapshot.catalogue_web_references == menu.choices == ()
            source = read_notice_cover(db, exact)
            assert evict_notice_cover(db, exact, expected_epoch=source.epoch)
            assert db.entitlements() == db.acquisitions() == []
        with closing(Storage(filename)) as db:
            assert read_public_web_choices(db, canonical) == menu
            known, = merge_public_notice_c_known_rows(
                [], search_public_notice_c(db, "Exact OPDS book", group_by_document=True),
                identity_id="bob",
            )
            assert known["_cover_document_ref"] == canonical
            if alternate == "exact":
                assert resolve_public_web_choice(db, canonical, expected_epoch=menu.epoch,
                                                 choice_id=choice.choice_id) == expected
                assert resolve_public_web_choice(db, canonical, expected_epoch=menu.epoch + 1,
                                                 choice_id=choice.choice_id) is None
            assert db.entitlements() == db.acquisitions() == []
        assert len(calls) == 1
    finally:
        session.close()


@pytest.mark.parametrize("fields,expected", [
    ('<category scheme="http://www.gutenberg.org/2009/pgterms/LCSH" term="Astronomie"/>', ["Astronomie"]),
    ('<category scheme="https://foreign.example/LCSH" term="Astronomie"/>', None),
    ('<category scheme="http://www.gutenberg.org/2009/pgterms/Bookshelf" term="Astronomie"/>', None),
    ("<dcterms:subject>Astronomie</dcterms:subject>", ["Astronomie"]),
    ("<dcterms:subject><b>Astronomie</b></dcterms:subject>", None),
    ("<dcterms:subject>https://private.example/?token=secret</dcterms:subject>", None),
    ("<dcterms:subject>file:/home/private</dcterms:subject>", None),
    ('<category scheme="http://www.gutenberg.org/2009/pgterms/LCSH" term="Astronomie"/>'
     "<dcterms:subject>Astronomie</dcterms:subject>", ["Astronomie"]),
])
def test_exact_subject_retained_after_eviction_and_restart(tmp_path, fields, expected):
    from contextlib import closing

    session, calls = make_session(ENTRY.replace("</entry>", fields + "</entry>"))
    path = tmp_path / "gutenberg-subject.sqlite"
    try:
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        raw, = response.results
        assert response.public_notices[0].result is raw
        assert raw.metadata.get("subjects") == expected
        assert raw.owned is raw.downloadable is False and raw.download_url is None
        with closing(Storage(path)) as db:
            row, = _public_rows_from_response(response, session)
            assert _mirror_remote_results(SimpleNamespace(storage=db), [row],
                                          identity_id="alice", require_public_cover_witness=True) == 1
            canonical = row._core_notice_canonical_cover_document_ref
            exact = row._core_notice_cover_document_ref
            facts = read_consolidated_notice_cover(db, canonical).sources[0].public_bibliography
            assert (facts.classification.wire() if facts.classification else None) == (
                {"subjects": expected} if expected else None)
            assert evict_notice_cover(db, exact, expected_epoch=read_notice_cover(db, exact).epoch)
        with closing(Storage(path)) as db:
            hits = search_public_notice_c(db, "astronomie", field="subject").hits
            assert len(hits) == int(expected is not None)
            if hits:
                assert hits[0].document == canonical
            assert db.entitlements() == db.acquisitions() == db.placements() == []
        assert len(calls) == 1
    finally:
        session.close()



@pytest.mark.parametrize("image,expected", [
    ('<link rel="http://opds-spec.org/image/thumbnail" href="/cache/epub/42/pg42.cover.medium.jpg"/>',
     "https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"),
    ('<link rel="http://opds-spec.org/image" href="https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"/>',
     "https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"),
    ('<link rel="http://opds-spec.org/image" xml:base="/cache/epub/42/" href="pg42.cover.medium.jpg"/>',
     "https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"),
    ("", None),
    ('<link rel="http://opds-spec.org/image" href="/cache/epub/43/pg43.cover.medium.jpg"/>', None),
    ('<link rel="http://opds-spec.org/image" href="/cache/epub/42/pg43.cover.medium.jpg"/>', None),
    ('<link rel="http://opds-spec.org/image" href="/cache/epub/42/pg42.cover.medium.jpg?token=private"/>', None),
    ('<link rel="http://opds-spec.org/image" href="http://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"/>', None),
    ('<link rel="http://opds-spec.org/image" href="https://other.invalid/cache/epub/42/pg42.cover.medium.jpg"/>', None),
    ('<link rel="http://opds-spec.org/image" xml:base="https://other.invalid/" href="/cache/epub/42/pg42.cover.medium.jpg"/>', None),
    ('<content><link rel="http://opds-spec.org/image" href="/cache/epub/42/pg42.cover.medium.jpg"/></content>', None),
    ('<link rel="http://opds-spec.org/image" href="/cache/epub/42/pg42.cover.medium.jpg"/><link rel="http://opds-spec.org/image" href="/cache/epub/42/pg42.cover.small.jpg"/>', None),
])
def test_documentary_cover_exact_public_occurrence(tmp_path, image, expected):
    entries = ENTRY.replace('<link rel="http://opds-spec.org/image" href="/unsafe-cover.jpg?token=secret"/>', image)
    session, calls = make_session(entries)
    db = Storage(tmp_path / "cover.sqlite")
    try:
        response = session.search_with_response_facets("Exact OPDS book", "catalog")
        raw, = response.results
        assert response.public_notices[0].result is raw
        assert raw.thumbnail_url == expected
        assert raw.download_url is None and raw.downloadable is False
        row, = _public_rows_from_response(response, session)
        assert row.thumbnail_url == expected
        assert _mirror_remote_results(SimpleNamespace(storage=db), [row],
                                      identity_id="alice", require_public_cover_witness=True) == 1
        snapshot = read_consolidated_notice_cover(db, row._core_notice_canonical_cover_document_ref)
        assert tuple(c.url for c in snapshot.candidates) == ((expected,) if expected else ())
        known, = merge_public_notice_c_known_rows(
            [], search_public_notice_c(db, "Exact OPDS book"), identity_id="bob")
        assert known["_cover_document_ref"] == row._core_notice_canonical_cover_document_ref
        assert known["identity_id"] == "bob"
        assert len(calls) == 1
        assert db.entitlements() == [] and db.acquisitions() == []
    finally:
        session.close()
        db.close()



@pytest.mark.parametrize("feed_base,expected", [
    ("/cache/epub/42/", "https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"),
    ("https://other.invalid/cache/epub/42/", None),
])
def test_documentary_cover_respects_declared_feed_base(feed_base, expected):
    entries = ENTRY.replace('<link rel="http://opds-spec.org/image" href="/unsafe-cover.jpg?token=secret"/>',
                            '<link rel="http://opds-spec.org/image" href="pg42.cover.medium.jpg"/>')
    session, calls = make_session(entries, feed_base=feed_base)
    try:
        row, = session.search_with_response_facets("Exact OPDS book", "catalog").results
        assert row.thumbnail_url == expected
        assert len(calls) == 1
    finally:
        session.close()


# #8666 — real Core routing with two Gutenberg sessions, synthetic OPDS.

COVER = "https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"
GOOD_ENTRY = ENTRY.replace("/unsafe-cover.jpg?token=secret", COVER)
QUERY = "Exact OPDS book"


@pytest.fixture
def dual_connection_harness(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "config.json")
    cfg.set("library.directory", str(tmp_path / "library"))
    cfg.set("identities", [{"id": "alice", "label": "Alice"},
                           {"id": "bob", "label": "Bob"}])
    cfg.set("providers.accounts", [])
    service = LibraryService(cfg, Storage(tmp_path / "state.sqlite"), Diagnostics())
    status = NS(enabled=True, state="ready", descriptor=NS(
        id="provider.gutenberg", instantiation="singleton_public"))
    monkeypatch.setattr(service, "_provider_plugin_status",
                        lambda p: status if p == "gutenberg" else None)
    visibility = {"alice": True, "bob": True}
    monkeypatch.setattr(service, "_provider_enabled_for_identity",
                        lambda p, i=None: visibility.get(i or service.current_identity.identity_id, False))
    sessions = []

    def connect(*, owner, public_first, public_options=None, credentials=None):
        pub, public_calls = make_session(GOOD_ENTRY, options=public_options,
                                         credentials=credentials)
        legacy, legacy_calls = make_session(GOOD_ENTRY, credential="legacy")
        sessions.extend((pub, legacy))
        assert pub.connected and legacy.connected
        assert pub.accounts == legacy.accounts == []
        cfg.upsert_provider_account({"provider": "gutenberg", "id": "legacy",
                                     "identity_id": owner, "enabled": True,
                                     "label": "Legacy fixture"})
        service.storage.provider_connection_put({
            "provider_id": "gutenberg", "credential_id": "legacy",
            "identity_id": owner, "enabled": True,
        })
        assert service.storage.identity_for_connection("gutenberg", "legacy") == owner
        assert service.storage.identity_for_connection("gutenberg", "__public__") is None
        ordered = (pub, legacy) if public_first else (legacy, pub)
        service._sessions = {service._session_key(s.provider_id, s.credential_id): s
                             for s in ordered}
        return pub, legacy, public_calls, legacy_calls

    try:
        yield service, connect, visibility
    finally:
        service.close()
        for session in sessions:
            if session.connected:
                session.close()


def _dual_connection_search(service, reader, *, force=True, types=(), mode="scoped"):
    batches = []
    opts = dict(provider_id="gutenberg", force=force, scope="all",
                content_types=types, on_batch=batches.append)
    if mode == "scoped":
        lease = capture_search_read_scope(service, reader)
        summary, rows = service.search_progressive_result_for_scope(lease, QUERY, **opts)
    else:
        assert service.current_identity.identity_id == reader
        summary = service.search_progressive(QUERY, **opts)
        rows = service.last_search
    assert not summary.cancelled
    return summary, tuple(rows), batches


@pytest.mark.parametrize("reader,mode", [("alice", "scoped"), ("bob", "scoped"),
                                       ("alice", "progressive")])
@pytest.mark.parametrize("owner", ["alice", "bob"])
@pytest.mark.parametrize("public_first", [True, False])
@pytest.mark.parametrize("types", [(), ("epub",)])
def test_federated_public_singleton_uses_only_public_occurrence(dual_connection_harness, reader, mode,
                                                               owner, public_first, types):
    service, connect, _ = dual_connection_harness
    pub, legacy, public_calls, legacy_calls = connect(owner=owner, public_first=public_first)
    summary, rows, batches = _dual_connection_search(service, reader, mode=mode, types=types)
    assert len(public_calls) == 1 and not legacy_calls, (summary, len(public_calls), len(legacy_calls))
    assert summary.providers_total == 1 and summary.result_count == 1
    row, = rows
    assert row.source_credential == "__public__"
    assert row.thumbnail_url == COVER and row.source_account_id is None
    assert row.owned is row.downloadable is False and row.download_url is None
    document = row._core_notice_canonical_cover_document_ref
    assert tuple(c.url for c in read_consolidated_notice_cover(service.storage, document).candidates) == (COVER,)
    assert batches and batches[0].results
    warm, cached, _ = _dual_connection_search(service, reader, mode=mode, force=False, types=types)
    assert warm.result_count == 1 and cached[0].thumbnail_url == COVER
    assert len(public_calls) == 1 and not legacy_calls
    assert service.storage.entitlements() == service.storage.acquisitions() == service.storage.placements() == []


@pytest.mark.parametrize("options,credentials,types", [
    ({"opds_search_url": "https://example.test/search"}, None, ()),
    ({"contact": ""}, None, ()),
    (None, {"secret": "fixture"}, ()),
    (None, None, ("pdf",)),
])
def test_public_rejection_never_uses_legacy_as_fallback(dual_connection_harness, options, credentials, types):
    service, connect, _ = dual_connection_harness
    _, _, public_calls, legacy_calls = connect(owner="alice", public_first=False,
                                               public_options=options, credentials=credentials)
    _, rows, _ = _dual_connection_search(service, "alice", types=types)
    assert not rows and not public_calls and not legacy_calls
    assert service.storage.entitlements() == service.storage.acquisitions() == []


def test_identity_toggle_revokes_warm_public_route(dual_connection_harness):
    service, connect, visibility = dual_connection_harness
    _, _, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    assert len(_dual_connection_search(service, "alice")[1]) == 1
    visibility["alice"] = False
    summary, rows, batches = _dual_connection_search(service, "alice", force=False)
    assert summary.providers_total == 0 and not rows and not batches
    assert len(public_calls) == 1 and not legacy_calls


def test_legacy_offer_remains_explicitly_available_without_public_relabel(dual_connection_harness):
    service, connect, _ = dual_connection_harness
    _, legacy, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    response = legacy.search_with_response_facets(QUERY, "catalog")
    assert response.partial is True and not response.results and not legacy_calls
    offer, = legacy.search(QUERY)
    assert offer.downloadable is True and offer.owned is False
    assert offer.source_credential == "legacy"
    assert legacy.acquisition_offers(offer) and len(legacy_calls) == 1 and not public_calls
    assert service.storage.entitlements() == service.storage.acquisitions() == []


def test_sync_public_selection_preserves_documentary_cover(dual_connection_harness):
    service, connect, _ = dual_connection_harness
    _, _, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    row, = service.search(QUERY, provider_id="gutenberg", scope="all", force=True)
    assert row.source_credential == "__public__" and row.thumbnail_url == COVER
    assert not row.downloadable and row.download_url is None
    assert len(public_calls) == 1 and not legacy_calls


def test_missing_public_session_never_promotes_legacy(dual_connection_harness):
    service, connect, _ = dual_connection_harness
    pub, _, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    pub.close()
    summary, rows, _ = _dual_connection_search(service, "alice")
    assert summary.providers_total == 0 and not rows
    assert not public_calls and not legacy_calls
