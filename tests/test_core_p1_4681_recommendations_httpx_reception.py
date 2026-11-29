"""#4681/#8479 real recommendation federation and HTTPX trace boundary.

Synthetic recorded public HTML; only wire transport is substituted, using
the actual Core HTTPX service and its normal capture wrapper. No network.
"""
from pathlib import Path
from copy import copy
import json
from time import perf_counter

import httpx
import pytest

from cifereca import http_trace
from cifereca.plugin_api import PublicNoticeRankingGroupBroker
from cifereca.brokers import CatalogBrokerImpl, MetadataBrokerImpl
from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover
from cifereca.core.notice_c_known_projection import matching_live_public_canonical_ref
from cifereca.core.notice_c_cached_revision import matching_cached_public_canonical_ref
from cifereca.core.notice_c_recommendation_known import known_public_c_binding_facts
from cifereca.logging_utils import diagnostics_level, set_diagnostics_level
from tests.test_core_p0_3171_atomic_publication_v14 import new_source, register, target, publish
from tests.test_core_p0_6366_public_c_sqlite_source_search import persist, verified_public
from tests.test_core_p1_4681_documentary_ranking_integration import (
    LibrarySnapshotCache, compute_recommendations,
)
from tests.test_sync_state_contract import _service

PLUGIN = Path(__file__).resolve().parents[1] / "src/plugins/provider-numilog"
HTML = PLUGIN / "tests/fixtures/observed_search-loup-0.html"


@pytest.mark.parametrize("trace_enabled", (False, True))
def test_public_recommendations_httpx_cold_warm_and_429(tmp_path, monkeypatch, capsys, trace_enabled):
    monkeypatch.syspath_prepend(str(PLUGIN))
    import cifereca_numilog_public_client as client
    from cifereca_numilog_public_cache import PublicCatalogueCache
    from cifereca_numilog_public_provider import NumilogPublicSession

    service = _service(tmp_path)
    previous_level = diagnostics_level()
    session = None
    try:
        db = service.storage
        owner = "default"
        register(db, owner, "seller-fixture", "card-fixture")
        db.identity_put({"identity_id": owner, "directory_name": "hugues", "label": "Hugues"})
        key, snapshot = new_source(owner, provider="seller-fixture",
                                   credential="card-fixture", edition="seed")
        path = target(tmp_path, "hugues", filename="Loup.pdf")
        publication = publish(db, service.library_dir(), path, key, snapshot)
        db.catalog_entry_put({
            "artifact_id": publication.artifact_id, "placement_id": publication.placement_id,
            "identity_id": owner, "provider_id": "local", "item_id": "seed",
            "title": "Loup", "local_state": "local", "media_format": "pdf",
            "metadata": {"subjects": ["loup"], "path": str(path)},
        })
        evidence = verified_public(
            source_provider="seller-fixture", record_id="seed", title="Seed",
            metadata={"keywords": ["loup"]},
        )
        persist_exact_public_search_cover(db, persist(db, evidence))

        calls, status = [], [200]
        body = HTML.read_bytes()
        capture = http_trace.HTTPTraceCapture()
        monkeypatch.setattr(http_trace, "HTTP_TRACE", capture)
        set_diagnostics_level("trace" if trace_enabled else "normal")
        real_client = client.HTTPX_TRANSPORT.client

        def serve(request):
            assert request.method == "GET" and request.url.host == "www.numilog.com"
            assert request.url.params.get("query") == "loup"
            assert "authorization" not in request.headers and "cookie" not in request.headers
            calls.append(status[0])
            return httpx.Response(
                status[0], content=body if status[0] == 200 else b"",
                headers={"content-type": "text/html; charset=utf-8", "retry-after": "60"},
                request=request,
            )

        def fixture_client(**options):
            assert options["producer"] == "provider.numilog.public"
            assert options["trust_env"] is options["follow_redirects"] is False
            # Keep Core's trace transport, replacing only the wrapped wire.
            return real_client(**options, transport=httpx.MockTransport(serve))

        def forbidden(*args, **kwargs):
            pytest.fail("unexpected real network or library scan")
        monkeypatch.setattr(client.HTTPX_TRANSPORT, "client", fixture_client)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
        monkeypatch.setattr(service, "catalog_scan", forbidden)
        session = NumilogPublicSession(
            credential_id="__public__", label="Public fixture",
            credentials={}, options={},
        )
        session._public_cache = PublicCatalogueCache(clock=lambda: 100.0)
        session.connect()
        service._sessions = {session.provider_id: session}
        assert [p for p, _ in service.searchable_providers()] == [session.provider_id]
        metadata = MetadataBrokerImpl(service)
        catalog = CatalogBrokerImpl(service)
        scoped = catalog.for_identity(owner)
        assert isinstance(scoped, PublicNoticeRankingGroupBroker)
        assert not isinstance(catalog, PublicNoticeRankingGroupBroker)
        cache = LibrarySnapshotCache()
        receipt = {}
        dispatches = []
        original_dispatch = service.search_progressive_for_scope

        def observe_dispatch(*args, **kwargs):
            dispatches.append(1)
            return original_dispatch(*args, **kwargs)

        monkeypatch.setattr(service, "search_progressive_for_scope", observe_dispatch)

        def run(phase):
            start = perf_counter()
            prior = len(calls)
            prior_dispatches = len(dispatches)
            result = compute_recommendations(
                metadata, catalog, owner, max_queries=1, exploration=0,
                use_public_documentary=True, snapshot_cache=cache,
            )
            assert result.books_count == 1 and not result.cancelled
            assert result.queries == ("loup",)
            assert result.profile_books[0]["public_documentary"]["subjects"] == ("loup",)
            assert [p for p, _ in result.providers] == [session.provider_id]
            observation, = result.catalogue_observations
            assert observation.provider_id == session.provider_id and observation.batches == 1
            assert len(dispatches) - prior_dispatches == 1
            receipt[phase] = {
                "dispatches": len(dispatches) - prior_dispatches, "wire_calls": len(calls) - prior,
                "cached_batches": result.cache_batches, "noncached_batches": result.network_batches,
                "failures": observation.failures, "partial": observation.partial_batches,
                "stale": observation.stale_batches, "ms": round((perf_counter() - start) * 1000, 3),
            }
            return result, observation

        cold, cold_obs = run("cold")
        assert calls == [200] and cold_obs.failures == 0 and cold_obs.results_seen > 0
        assert any(row.item.source_provider == session.provider_id for row in cold.ranked)
        warm, warm_obs = run("warm")
        assert calls == [200] and warm_obs.failures == 0
        # The cold provider response itself creates C. The warm corpus is
        # therefore not identical: it adds a separately admitted documentary
        # projection. Record exact overlap, without treating title equality
        # as edition identity or assuming the duplicate is harmless.
        def supplier_rows(result):
            return [notice.item for row in result.ranked for notice in row.notices
                    if notice.item.source_provider == session.provider_id]
        live, = supplier_rows(cold)
        merged, = [row for row in warm.ranked if session.provider_id in row.sources]
        assert len(merged.notices) == 2 and merged.query_hits == 1
        assert merged.group_key
        canonical = matching_live_public_canonical_ref(live, identity_id=owner)
        assert canonical is not None
        known, = [item for item in supplier_rows(warm)
                  if item.source_collection == "notice_c_public"]
        cached, = [item for item in supplier_rows(warm)
                   if item.source_collection != "notice_c_public"]
        binding = known_public_c_binding_facts(known)
        assert binding is not None and binding[0] == canonical
        assert matching_cached_public_canonical_ref(cached, identity_id=owner) == canonical
        assert known.title == cached.title == live.title
        assert known.source_credential == "" and cached.source_credential == "__public__"
        assert set(row.item.title for row in cold.ranked) == set(row.item.title for row in warm.ranked)
        receipt["warm"]["exact_c_overlap_rows"] = 1
        receipt["warm"]["exact_c_originals"] = 2
        group = scoped.public_c_ranking_group_key(live)
        assert type(group) is str and group.startswith("public-c.v1:")
        assert scoped.public_c_ranking_group_key(cached) == group
        assert scoped.public_c_ranking_group_key(known) == group
        # Original native receipts only: clones and visible metadata are
        # not proof, even with copied private attributes and equal titles.
        for item in (live, cached, known):
            assert scoped.public_c_ranking_group_key(copy(item)) is None
        assert scoped.public_c_ranking_group_key({
            "title": live.title, "metadata": {"notice_c_known": True},
        }) is None
        saved_epoch = cached._core_notice_canonical_cover_document_epoch
        cached._core_notice_canonical_cover_document_epoch = saved_epoch + 1
        assert scoped.public_c_ranking_group_key(cached) is None
        cached._core_notice_canonical_cover_document_epoch = saved_epoch
        assert scoped.public_c_ranking_group_key(cached) == group
        known.title += " modified"
        assert scoped.public_c_ranking_group_key(known) is None
        known.title = live.title
        assert scoped.public_c_ranking_group_key(known) == group
        # Distinct exact canonical seed is never grouped by similar theme.
        seed, = [row.item for row in warm.ranked if row.item.source_provider == "seller-fixture"]
        seed_key = scoped.public_c_ranking_group_key(seed)
        assert seed_key is not None and seed_key != group
        # Both original occurrences remain available under one rank.
        assert merged.group_key == next(row.group_key for row in cold.ranked
                                       if session.provider_id in row.sources)

        # Invalidate both transport-independent caches only as a fixture
        # action, not as a claimed automatic user refresh implementation.
        db.cache_delete_namespace("search")
        session._public_cache.clear()
        status[0] = 429
        limited, limited_obs = run("rate_limited")
        assert calls == [200, 429]
        assert limited_obs.failures or limited_obs.stale_batches or limited_obs.partial_batches
        db.cache_delete_namespace("search")
        blocked, blocked_obs = run("cooldown")
        assert calls == [200, 429]
        assert blocked_obs.failures or blocked_obs.stale_batches or blocked_obs.partial_batches
        for result in (cold, warm, limited, blocked):
            assert all(not row.item.owned and not row.item.downloadable
                       and row.item.download_url is None for row in result.ranked)
        assert db.entitlements() == [] and db.acquisitions() == []
        exchanges = capture.snapshot()["exchanges"]
        assert len(exchanges) == (2 if trace_enabled else 0)
        assert all(e["request"]["producer"] == "provider.numilog.public" for e in exchanges)
        # A source-generation revocation denies even valid known C keys.
        service._source_context_epoch += 1
        for item in (live, cached, known, seed):
            assert scoped.public_c_ranking_group_key(item) is None
        assert calls == [200, 429]
        with capsys.disabled():
            print("CIFERECA_4681_HTTPX_RECEPTION=" + json.dumps({
                "trace": trace_enabled, "wire_statuses": calls, "capture_exchanges": len(exchanges),
                "scope": "real broker/federation/Numilog parser/Core HTTPX over MockTransport, one query, no GTK or supplier",
                "phases": receipt,
            }, sort_keys=True), flush=True)
    finally:
        if session is not None:
            session.close()
        service.close()
        set_diagnostics_level(previous_level)
