"""#4681: real SQLite, exact publication, public broker and Recommendations.

Same-head ablation; provider sessions are absent, all public evidence and
PDF bytes are synthetic. No network, UI timing or cross-SHA claim.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import sys
from time import perf_counter
from types import SimpleNamespace as NS

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/plugins/recommendations"))

from recommendation_service import LibrarySnapshotCache, compute_recommendations
from cifereca.brokers import CatalogBrokerImpl, MetadataBrokerImpl
from cifereca.core import library_projection
from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover
from cifereca.core.notice_c_recommendation_known import known_public_c_binding_facts
from tests.test_sync_state_contract import _service
from tests.test_core_p0_3171_atomic_publication_v14 import (
    new_source, register, target, publish, rows,
)
from tests.test_core_p0_6366_public_c_sqlite_source_search import persist, verified_public
from tests.test_core_p1_4681_library_documentary_projection import _source


def _publish_book(service, root, owner, directory, provider, record, label):
    db = service.storage
    register(db, owner, provider, "card-" + owner)
    db.identity_put({"identity_id": owner, "directory_name": directory, "label": owner})
    source, snapshot = new_source(
        owner, provider=provider, credential="card-" + owner, edition=record,
    )
    path = target(root, directory, filename="seed-" + owner + ".pdf")
    result = publish(db, service.library_dir(), path, source, snapshot)
    public = _source(
        db, provider, record, "https://covers.example.org/" + record + ".jpg",
        themes=[label],
    )
    persist_exact_public_search_cover(db, public)
    return result


def _candidate(db, record, title, label):
    public = verified_public(
        source_provider="fixture-catalogue", record_id=record, title=title,
        author="Autrice distante", thumbnail_url="https://covers.example.org/" + record + ".jpg",
        metadata={"keywords": [label]},
    )
    return persist_exact_public_search_cover(db, persist(db, public))


class _OfflineCatalogue:
    def __init__(self, storage):
        self.delegate = CatalogBrokerImpl(NS(storage=storage))
        self.reads = []

    def searchable_providers(self):
        return ()

    def known_public_notices(self, query, **kwargs):
        self.reads.append((query, kwargs))
        return self.delegate.known_public_notices(query, **kwargs)

    def search(self, *args, **kwargs):
        pytest.fail("supplier dispatch during offline documentary qualification")

    search_progressive = search


def _stats(samples):
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "p50_ms": round(ordered[math.ceil(0.50 * len(ordered)) - 1], 3),
        "p95_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
    }


def _target(result, record):
    return [row for row in result.ranked
            if row.item.source_provider == "fixture-catalogue" and row.item.record_id == record]


def test_documentary_profile_from_real_publication_to_offline_ranking(tmp_path, monkeypatch, capsys):
    service = _service(tmp_path)
    try:
        db = service.storage
        a = _publish_book(service, tmp_path, "default", "hugues", "seller-a", "edition-a", "Cosmos")
        b = _publish_book(service, tmp_path, "alex", "alex", "seller-b", "edition-b", "Cuisine")
        assert a.artifact_id == b.artifact_id and a.placement_id != b.placement_id
        cosmic = _candidate(db, "atlas", "Atlas galactique", "Cosmos")
        culinary = _candidate(db, "recipe", "Recettes végétales", "Cuisine")
        before_rows = rows(db)
        selected = service.current_identity.identity_id
        metadata = MetadataBrokerImpl(service)
        catalog = _OfflineCatalogue(db)

        def forbidden(*args, **kwargs):
            pytest.fail("unexpected scan, supplier or HTTP access")

        monkeypatch.setattr(service, "catalog_scan", forbidden)
        monkeypatch.setattr(service, "search", forbidden)
        monkeypatch.setattr(service, "search_progressive", forbidden)
        monkeypatch.setattr(httpx.Client, "send", forbidden)
        origin_reads = []
        original = library_projection._read_provider_origin_coordinates

        def observe(*args, **kwargs):
            origin_reads.append(kwargs.get("identity_id"))
            return original(*args, **kwargs)

        monkeypatch.setattr(library_projection, "_read_provider_origin_coordinates", observe)

        def compute(owner, enriched, cache):
            start = len(catalog.reads)
            result = compute_recommendations(
                metadata, catalog, owner, max_queries=8, exploration=0,
                use_public_documentary=enriched, snapshot_cache=cache,
            )
            assert result.books_count == 1 and not result.cancelled
            assert len(result.queries) <= 8
            assert [query for query, _ in catalog.reads[start:]] == list(result.queries)
            assert all(options == {"scope": "digital", "provider_ids": ()}
                       for _, options in catalog.reads[start:])
            assert result.providers == result.catalogue_observations == ()
            assert result.network_batches == result.cache_batches == result.cache_unknown_calls == 0
            book, = result.profile_books
            assert book["identity_id"] == owner
            assert book["artifact_id"] == a.artifact_id
            assert book["placement_id"] == (a.placement_id if owner == "default" else b.placement_id)
            return result

        # A real worker holds the exact request identity, not GTK selection.
        # Twenty independent session-cache pairs alternate AB/BA; warm means
        # second calculation in that arm, not an asserted OS page-cache hit.
        measurements = {
            name: {"cold": [], "warm": [], "origin_reads": 0, "local_c_reads": 0}
            for name in ("legacy", "documentary")
        }
        with ThreadPoolExecutor(max_workers=1) as pool:
            for pair in range(20):
                for name in (("legacy", "documentary") if pair % 2 == 0
                             else ("documentary", "legacy")):
                    enriched = name == "documentary"
                    cache = LibrarySnapshotCache()
                    arm = measurements[name]
                    for phase in ("cold", "warm"):
                        reads_before, c_before = len(origin_reads), len(catalog.reads)
                        start = perf_counter()
                        result = pool.submit(compute, "default", enriched, cache).result()
                        arm[phase].append((perf_counter() - start) * 1000)
                        read_count = len(origin_reads) - reads_before
                        arm["origin_reads"] += read_count
                        arm["local_c_reads"] += len(catalog.reads) - c_before
                        assert ("cosmos" in result.queries) is enriched
                        assert "cuisine" not in result.queries
                        assert not _target(result, "recipe")
                        if enriched:
                            assert read_count >= 2
                            assert result.profile_books[0]["public_documentary"]["subjects"] == ("Cosmos",)
                            ranked, = _target(result, "atlas")
                            assert "thèmes proches : cosmos" in ranked.reasons
                            assert known_public_c_binding_facts(ranked.item) == (cosmic.document, cosmic.epoch)
                            assert ranked.item.owned is ranked.item.downloadable is None
                            assert ranked.item.download_url is None
                        else:
                            assert "public_documentary" not in result.profile_books[0]
                            assert not _target(result, "atlas")
                            if phase == "warm":
                                assert read_count == 0
            cache = LibrarySnapshotCache()
            first = pool.submit(compute, "default", True, cache).result()
            other = pool.submit(compute, "alex", True, cache).result()
            assert "cuisine" in other.queries and "cosmos" not in other.queries
            ranked, = _target(other, "recipe")
            assert known_public_c_binding_facts(ranked.item) == (culinary.document, culinary.epoch)
            assert not _target(other, "atlas")
            again = pool.submit(compute, "default", True, cache).result()
            assert first.queries == again.queries
            assert _target(again, "atlas")
            # A second exact public revision claiming the same coarse
            # provider/record makes local origin attribution ambiguous.
            conflict = verified_public(
                source_provider="seller-a", record_id="edition-a",
                revision_id="conflicting-revision", title="Autre édition",
                thumbnail_url="https://covers.example.org/conflict.jpg",
                metadata={"keywords": ["Voyage"]},
            )
            persist_exact_public_search_cover(db, persist(db, conflict, at=200))
            revoked = pool.submit(compute, "default", True, cache).result()
            assert revoked.books_count == first.books_count == 1
            assert "public_documentary" not in revoked.profile_books[0]
            assert "cosmos" not in revoked.queries and not _target(revoked, "atlas")
            assert _target(pool.submit(compute, "alex", True, cache).result(), "recipe")

        assert service.current_identity.identity_id == selected
        assert rows(db) == before_rows
        assert db.entitlements() == [] and db.acquisitions() == []
        assert measurements["documentary"]["origin_reads"] >= 80
        assert measurements["legacy"]["origin_reads"] >= 20
        for arm in measurements.values():
            arm["cold"] = _stats(arm["cold"])
            arm["warm"] = _stats(arm["warm"])
        # A closed numeric receipt in CI, not private library data.
        with capsys.disabled():
            print("CIFERECA_4681_SQLITE_ABLATION=" + json.dumps({
                "pairs": 20, "books_per_identity": 1,
                "same_bytes_distinct_placements": True,
                "scope": "same-head real SQLite worker and local C ranking; no GTK or supplier",
                "arms": measurements,
            }, sort_keys=True), flush=True)
    finally:
        service.close()
