from __future__ import annotations

import json
import math
from time import perf_counter

from recommendation_service import LibrarySnapshotCache, compute_recommendations
from recommendations import UxRecommendationsView


BOOK_COUNT = 562
BURST_SIZE = 3


def _books():
    return [
        {
            "title": f"Livre {index:03d}",
            "author": f"Auteur {index % 37:02d}",
            "description": f"Description déterministe {index % 19}",
            "metadata": {
                "subjects": [f"Sujet {index % 23}", f"Thème {index % 11}"],
                "series": [f"Série {index % 17}"],
            },
        }
        for index in range(BOOK_COUNT)
    ]


class _Metadata:
    def __init__(self):
        self.calls = 0
        self.rows = _books()

    def library_entries(self, **kwargs):
        assert kwargs == {"identity_id": "default", "scan": False}
        self.calls += 1
        return self.rows


class _Catalog:
    def searchable_providers(self):
        # This recipe isolates the cost/call-count of the library snapshot and
        # profile/query preparation from network/catalogue latency.
        return []


class _GLib:
    def __init__(self):
        self.next_id = 1
        self.sources = {}

    def timeout_add(self, _delay, callback):
        source_id = self.next_id
        self.next_id += 1
        self.sources[source_id] = callback
        return source_id

    def source_remove(self, source_id):
        self.sources.pop(source_id, None)

    def run_pending(self):
        callbacks = list(self.sources.items())
        self.sources.clear()
        for _source_id, callback in callbacks:
            callback()


def _compute(metadata, snapshot_cache=None):
    return compute_recommendations(
        metadata,
        _Catalog(),
        "default",
        max_queries=8,
        max_results=120,
        snapshot_cache=snapshot_cache,
    )


def measure_snapshot_burst():
    baseline = _Metadata()
    started = perf_counter()
    for _ in range(BURST_SIZE):
        _compute(baseline)
    baseline_ms = (perf_counter() - started) * 1000.0

    cached = _Metadata()
    snapshot_cache = LibrarySnapshotCache()
    started = perf_counter()
    for _ in range(BURST_SIZE):
        _compute(cached, snapshot_cache)
    cached_ms = (perf_counter() - started) * 1000.0

    current = _Metadata()
    view = object.__new__(UxRecommendationsView)
    view._active_identity_id = "default"
    view._identity_ids = ["default"]
    view._overview_refresh_pending = False
    view._overview_refresh_source_id = 0
    view._busy = False
    view.GLib = _GLib()
    view._reload_identities = lambda: None

    def refresh():
        view._clear_overview_refresh()
        _compute(current)

    view.refresh = refresh

    started = perf_counter()
    for _ in range(BURST_SIZE):
        view._identity_overview_changed()
    scheduled_after_burst = len(view.GLib.sources)
    view.GLib.run_pending()
    coalesced_ms = (perf_counter() - started) * 1000.0

    return {
        "books": BOOK_COUNT,
        "events": BURST_SIZE,
        "baseline_snapshots": baseline.calls,
        "cached_snapshots": cached.calls,
        "coalesced_snapshots": current.calls,
        "scheduled_refreshes_after_burst": scheduled_after_burst,
        "baseline_elapsed_ms": round(baseline_ms, 3),
        "cached_elapsed_ms": round(cached_ms, 3),
        "coalesced_elapsed_ms": round(coalesced_ms, 3),
        "scope": "synthetic in-memory snapshot + real Recommendations profile/query preparation; no catalogue/network/UI rendering",
    }


def test_562_book_overview_burst_reduces_complete_library_snapshots_from_three_to_one():
    measurement = measure_snapshot_burst()

    assert measurement["books"] == 562
    assert measurement["baseline_snapshots"] == 3
    assert measurement["cached_snapshots"] == 1
    assert measurement["scheduled_refreshes_after_burst"] == 1
    assert measurement["coalesced_snapshots"] == 1


def measure_documentary_pairs(pairs=20):
    """Same corpus/engine; only the declared documentary port changes.

    A and B have independent caches, with cold then warm computations.
    No transport, SQLite, rendering or performance SLA is simulated here.
    """
    class Metadata:
        def __init__(self):
            self.legacy_reads = 0
            self.documentary_reads = 0
            self.rows = [
                {
                    "title": f"Livre {index:03d}", "author": f"Auteur {index % 37:02d}",
                    "key": f"book:{index}", "identity_id": "default",
                    "state": "local", "local": True,
                    "artifact_id": f"sha256:{index}", "placement_id": f"p:{index}",
                    "placements": [{"placement_id": f"p:{index}",
                                    "identity_id": "default", "state": "present"}],
                    "metadata": {"subjects": ["histoire"]},
                }
                for index in range(653)
            ]
            self.enriched = [
                {**row, "public_documentary": {"subjects": ("histoire", "cosmos"),
                                               "series": ("Atlas céleste",)}}
                for row in self.rows
            ]

        def library_entries(self, *, identity_id, scan):
            assert identity_id == "default" and scan is False
            self.legacy_reads += 1
            return self.rows

        def library_documentary_entries(self, *, identity_id):
            assert identity_id == "default"
            self.documentary_reads += 1
            return self.enriched

    class Catalogue:
        def __init__(self):
            self.calls = []
            self.candidates = [
                {"title": "Atlas", "source_provider": "fixture",
                 "record_id": "atlas", "metadata": {"subjects": ["cosmos"]}},
                {"title": "Archives", "source_provider": "fixture",
                 "record_id": "archive", "metadata": {"subjects": ["histoire"]}},
            ]

        def searchable_providers(self):
            return [("fixture", "Fixture")]

        def search(self, query, **kwargs):
            assert kwargs["force"] is False
            self.calls.append(query)
            return self.candidates

    if type(pairs) is not int or not 1 <= pairs <= 100:
        raise ValueError("invalid_pair_count")

    arms = {name: {"cold": [], "warm": [], "reads": 0, "dispatches": 0}
            for name in ("legacy", "documentary")}
    for pair in range(pairs):
        for name in (("legacy", "documentary") if pair % 2 == 0
                     else ("documentary", "legacy")):
            metadata, cache, catalog = Metadata(), LibrarySnapshotCache(), Catalogue()
            enriched = name == "documentary"
            arm = arms[name]
            previous = None
            for phase in ("cold", "warm"):
                started = perf_counter()
                result = compute_recommendations(
                    metadata, catalog, "default", max_queries=8,
                    snapshot_cache=cache, use_public_documentary=enriched,
                    exploration=0,
                )
                arm[phase].append((perf_counter() - started) * 1000)
                assert result.books_count == 653 and not result.cancelled
                assert len(result.queries) <= 8
                assert ("cosmos" in result.queries) is enriched
                atlas = next(row for row in result.ranked if row.item["record_id"] == "atlas")
                assert ("thèmes proches : cosmos" in atlas.reasons) is enriched
                assert previous is None or previous == result.queries
                previous = result.queries
            assert len(catalog.calls) == 2 * len(previous)
            assert metadata.legacy_reads == int(not enriched)
            assert metadata.documentary_reads == 2 * int(enriched)
            arm["reads"] += metadata.legacy_reads + metadata.documentary_reads
            arm["dispatches"] += len(catalog.calls)
    for arm in arms.values():
        for phase in ("cold", "warm"):
            values = sorted(arm[phase])
            arm[phase] = {
                "n": len(values),
                "p50_ms": round(values[math.ceil(len(values) * 0.50) - 1], 3),
                "p95_ms": round(values[math.ceil(len(values) * 0.95) - 1], 3),
            }
    return {
        "books": 653, "pairs": pairs, "arms": arms,
        "scope": "same-head flag ablation, in-memory rows, real ranking, synthetic broker; no SQLite/GTK/HTTP",
    }


def test_documentary_pairs_preserve_budget_and_report_fresh_reads_separately():
    measurement = measure_documentary_pairs(pairs=2)
    legacy = measurement["arms"]["legacy"]
    documentary = measurement["arms"]["documentary"]
    assert legacy["reads"] == 2
    assert documentary["reads"] == 4
    for arm in (legacy, documentary):
        assert arm["cold"]["n"] == arm["warm"]["n"] == 2
        assert arm["dispatches"] <= 2 * 2 * 8


if __name__ == "__main__":
    print(json.dumps({
        "burst": measure_snapshot_burst(),
        "documentary_pairs": measure_documentary_pairs(),
    }, ensure_ascii=False, indent=2))
