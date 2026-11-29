"""#4681: paired 653-book SQLite workload; no real supplier or GTK.

32 exact public C origins among 653 local artifacts. A/B is an ablation of
the optional read port at one SHA, not a comparison of product versions.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from time import perf_counter

import httpx
import pytest

from cifereca.brokers import MetadataBrokerImpl
from cifereca.core import library_projection
from cifereca.core.canonical_publication import publish_completed_acquisition
from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover
from tests.test_core_p0_3171_atomic_publication_v14 import new_source, register, target, rows
from tests.test_core_p1_4681_library_documentary_projection import _source
from tests.test_core_p1_4681_documentary_ranking_integration import (
    _candidate, _OfflineCatalogue, _stats, _target,
    LibrarySnapshotCache, compute_recommendations,
)
from tests.test_sync_state_contract import _service

BOOKS = 653
ATTESTED = 32
PAIRS = 20


def _populate(service, root):
    db = service.storage
    register(db, "default", "seller-a", "card-A")
    db.identity_put({"identity_id": "default", "directory_name": "hugues", "label": "Hugues"})
    artifacts = set()
    for i in range(BOOKS):
        record = f"volume-{i:04d}"
        path = target(root, "hugues", filename=record + ".pdf")
        payload = path.read_bytes() + record.encode("ascii")
        path.write_bytes(payload)
        digest = sha256(payload).hexdigest()
        artifact = "sha256:" + digest
        if i < ATTESTED:
            key, snapshot = new_source(
                "default", provider="seller-a", credential="card-A",
                edition=record, right="purchase-" + record,
            )
            result = publish_completed_acquisition(
                db, library_root=service.library_dir(), path=path,
                source=key, snapshot=snapshot, final_sha256=digest,
                delivery_receipt_ref="synthetic-completed-delivery",
            )
            assert result.artifact_id == artifact
            placement = result.placement_id
            source = _source(
                db, "seller-a", record, "https://covers.example.org/" + record + ".jpg",
                themes=["Cosmos"],
            )
            persist_exact_public_search_cover(db, source)
        else:
            db.artifact_put({
                "artifact_id": artifact, "sha256": digest, "size": len(payload),
                "media_format": "pdf", "metadata": {},
            })
            placement = db.placement_put({
                "artifact_id": artifact, "identity_id": "default",
                "path": str(path), "provider_id": "local",
                "source_item_id": record, "state": "present",
                "metadata": {"placement_kind": "library"},
            })
        db.catalog_entry_put({
            "artifact_id": artifact, "placement_id": placement,
            "identity_id": "default", "provider_id": "local", "item_id": record,
            "title": f"Volume historique {i:04d}", "author": "Autrice locale",
            "local_state": "local", "media_format": "pdf",
            "metadata": {"subjects": ["histoire"], "path": str(path)},
        })
        artifacts.add(artifact)
    assert len(artifacts) == BOOKS
    return artifacts


def test_documentary_volume_same_head_ablation(tmp_path, monkeypatch, capsys):
    service = _service(tmp_path)
    try:
        db = service.storage
        artifacts = _populate(service, tmp_path)
        cosmic = _candidate(db, "atlas", "Atlas galactique", "Cosmos")
        before_rows = rows(db)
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

        def compute(enriched, cache):
            start = len(catalog.reads)
            result = compute_recommendations(
                metadata, catalog, "default", max_queries=8, exploration=0,
                use_public_documentary=enriched, snapshot_cache=cache,
            )
            assert result.books_count == BOOKS and not result.cancelled
            assert len(result.queries) <= 8
            assert [query for query, _ in catalog.reads[start:]] == list(result.queries)
            assert result.providers == result.catalogue_observations == ()
            assert result.network_batches == result.cache_batches == result.cache_unknown_calls == 0
            assert {book["artifact_id"] for book in result.profile_books} == artifacts
            assert all(book["identity_id"] == "default" for book in result.profile_books)
            assert sum("public_documentary" in book for book in result.profile_books) == (ATTESTED if enriched else 0)
            assert ("cosmos" in result.queries) is enriched
            if enriched:
                ranked, = _target(result, "atlas")
                assert "thèmes proches : cosmos" in ranked.reasons
                assert ranked.item.owned is ranked.item.downloadable is None
                assert ranked.item.download_url is None
                from cifereca.core.notice_c_recommendation_known import known_public_c_binding_facts
                assert known_public_c_binding_facts(ranked.item) == (cosmic.document, cosmic.epoch)
            else:
                assert not _target(result, "atlas")
            return result.queries

        arms = {name: {"cold": [], "warm": [], "origin_reads": 0, "local_c_reads": 0}
                for name in ("legacy", "documentary")}
        with ThreadPoolExecutor(max_workers=1) as pool:
            for pair in range(PAIRS):
                for name in (("legacy", "documentary") if pair % 2 == 0
                             else ("documentary", "legacy")):
                    enriched = name == "documentary"
                    cache = LibrarySnapshotCache()
                    arm = arms[name]
                    previous = None
                    for phase in ("cold", "warm"):
                        reads_before, c_before = len(origin_reads), len(catalog.reads)
                        start = perf_counter()
                        queries = pool.submit(compute, enriched, cache).result()
                        arm[phase].append((perf_counter() - start) * 1000)
                        read_count = len(origin_reads) - reads_before
                        # Two group reads in the full projection; no N+1
                        # origin reader induced by the 653-row corpus.
                        assert read_count == (2 if enriched or phase == "cold" else 0)
                        assert previous is None or queries == previous
                        previous = queries
                        arm["origin_reads"] += read_count
                        arm["local_c_reads"] += len(catalog.reads) - c_before
        assert rows(db) == before_rows
        assert db.entitlements() == [] and db.acquisitions() == []
        assert arms["legacy"]["origin_reads"] == 2 * PAIRS
        assert arms["documentary"]["origin_reads"] == 4 * PAIRS
        for arm in arms.values():
            arm["cold"] = _stats(arm["cold"])
            arm["warm"] = _stats(arm["warm"])
        with capsys.disabled():
            print("CIFERECA_4681_VOLUME_ABLATION=" + json.dumps({
                "books": BOOKS, "exact_public_c": ATTESTED, "pairs": PAIRS,
                "scope": "same-head SQLite projection and local C ranking; no GTK or supplier; session cache cold/warm",
                "arms": arms,
            }, sort_keys=True), flush=True)
    finally:
        service.close()
