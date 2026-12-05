"""#8666: real Core routing with two Gutenberg sessions, synthetic OPDS."""
from types import SimpleNamespace as NS

import pytest

from cifereca.config import Config
from cifereca.diagnostics import Diagnostics
from cifereca.services import LibraryService
from cifereca.storage import Storage
from cifereca.core.search_orchestration import capture_search_read_scope
from cifereca.core.notice_c_cover_index import read_consolidated_notice_cover
from test_p0_3724_public_notice_c import make_session, ENTRY

COVER = "https://www.gutenberg.org/cache/epub/42/pg42.cover.medium.jpg"
GOOD_ENTRY = ENTRY.replace("/unsafe-cover.jpg?token=secret", COVER)
QUERY = "Exact OPDS book"


@pytest.fixture
def harness(tmp_path, monkeypatch):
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


def search(service, reader, *, force=True, types=(), mode="scoped"):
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
def test_federated_public_singleton_uses_only_public_occurrence(harness, reader, mode,
                                                               owner, public_first, types):
    service, connect, _ = harness
    pub, legacy, public_calls, legacy_calls = connect(owner=owner, public_first=public_first)
    summary, rows, batches = search(service, reader, mode=mode, types=types)
    assert len(public_calls) == 1 and not legacy_calls, (summary, len(public_calls), len(legacy_calls))
    assert summary.providers_total == 1 and summary.result_count == 1
    row, = rows
    assert row.source_credential == "__public__"
    assert row.thumbnail_url == COVER and row.source_account_id is None
    assert row.owned is row.downloadable is False and row.download_url is None
    document = row._core_notice_canonical_cover_document_ref
    assert tuple(c.url for c in read_consolidated_notice_cover(service.storage, document).candidates) == (COVER,)
    assert batches and batches[0].results
    warm, cached, _ = search(service, reader, mode=mode, force=False, types=types)
    assert warm.result_count == 1 and cached[0].thumbnail_url == COVER
    assert len(public_calls) == 1 and not legacy_calls
    assert service.storage.entitlements() == service.storage.acquisitions() == service.storage.placements() == []


@pytest.mark.parametrize("options,credentials,types", [
    ({"opds_search_url": "https://example.test/search"}, None, ()),
    ({"contact": ""}, None, ()),
    (None, {"secret": "fixture"}, ()),
    (None, None, ("pdf",)),
])
def test_public_rejection_never_uses_legacy_as_fallback(harness, options, credentials, types):
    service, connect, _ = harness
    _, _, public_calls, legacy_calls = connect(owner="alice", public_first=False,
                                               public_options=options, credentials=credentials)
    _, rows, _ = search(service, "alice", types=types)
    assert not rows and not public_calls and not legacy_calls
    assert service.storage.entitlements() == service.storage.acquisitions() == []


def test_identity_toggle_revokes_warm_public_route(harness):
    service, connect, visibility = harness
    _, _, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    assert len(search(service, "alice")[1]) == 1
    visibility["alice"] = False
    summary, rows, batches = search(service, "alice", force=False)
    assert summary.providers_total == 0 and not rows and not batches
    assert len(public_calls) == 1 and not legacy_calls


def test_legacy_offer_remains_explicitly_available_without_public_relabel(harness):
    service, connect, _ = harness
    _, legacy, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    response = legacy.search_with_response_facets(QUERY, "catalog")
    assert response.partial is True and not response.results and not legacy_calls
    offer, = legacy.search(QUERY)
    assert offer.downloadable is True and offer.owned is False
    assert offer.source_credential == "legacy"
    assert legacy.acquisition_offers(offer) and len(legacy_calls) == 1 and not public_calls
    assert service.storage.entitlements() == service.storage.acquisitions() == []


def test_sync_public_selection_preserves_documentary_cover(harness):
    service, connect, _ = harness
    _, _, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    row, = service.search(QUERY, provider_id="gutenberg", scope="all", force=True)
    assert row.source_credential == "__public__" and row.thumbnail_url == COVER
    assert not row.downloadable and row.download_url is None
    assert len(public_calls) == 1 and not legacy_calls


def test_missing_public_session_never_promotes_legacy(harness):
    service, connect, _ = harness
    pub, _, public_calls, legacy_calls = connect(owner="alice", public_first=False)
    pub.close()
    summary, rows, _ = search(service, "alice")
    assert summary.providers_total == 0 and not rows
    assert not public_calls and not legacy_calls
