"""#4681: exact public documentary labels are opt-in to the profile read only."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from recommendation_engine import (
    ExplicitReadingSignal, build_profile, build_queries, content_score, is_already_present,
)
from recommendation_service import LibrarySnapshotCache, compute_recommendations


def _book(owner="A", facts=None):
    row = {
        "key": "artifact:a", "identity_id": owner,
        "title": "Journal", "author": "Autrice",
        "isbn": "9780306406157",
        "state": "local", "local": True,
        "artifact_id": "sha256:a", "placement_id": "p-a",
        "placements": [{"placement_id": "p-a", "identity_id": owner, "state": "present"}],
        "metadata": {"subjects": ["Astronomie"]},
    }
    if facts is not None:
        row["public_documentary"] = facts
    return row


class _Metadata:
    def __init__(self):
        self.calls = []
        self.rows = {"A": [_book(facts={"subjects": ("Astronomie", "Cosmos"), "series": ("Atlas céleste",)})],
                     "B": [_book("B", {"subjects": ("Cuisine",)})]}

    def library_entries(self, *, identity_id, scan):
        assert scan is False
        self.calls.append(("legacy", identity_id))
        return [_book(identity_id)]

    def library_documentary_entries(self, *, identity_id):
        self.calls.append(("documentary", identity_id))
        return deepcopy(self.rows[identity_id])


class _Catalog:
    def __init__(self):
        self.calls = []

    def searchable_providers(self):
        return [("fixture", "Fixture")]

    def search(self, query, **kwargs):
        assert kwargs["force"] is False
        self.calls.append(query)
        return [
            {"title": "Cosmic atlas", "source_provider": "fixture",
             "record_id": "cosmos", "metadata": {"subjects": ["Cosmos"]}},
            {"title": "Cookbook", "source_provider": "fixture",
             "record_id": "cuisine", "metadata": {"subjects": ["Cuisine"]}},
            {"title": "Owned", "isbn": "9780306406157",
             "metadata": {"subjects": ["Cosmos"]}},
            {"title": "Journal", "author": "Homonyme", "isbn": "9780140328721",
             "metadata": {"subjects": ["Cosmos"]}},
            {"title": "Injected", "public_documentary": {"subjects": ("Cosmos",)}},
        ]


def _compute(meta, owner="A", *, enriched=True, cache=None, **options):
    catalog = _Catalog()
    result = compute_recommendations(
        meta, catalog, owner, max_queries=8, exploration=0,
        use_public_documentary=enriched, snapshot_cache=cache, **options,
    )
    assert catalog.calls == list(result.queries)
    assert len(catalog.calls) <= 8
    return result


def test_fresh_grouped_read_replaces_legacy_only_for_declared_mode_and_revokes_at_same_count():
    meta, cache = _Metadata(), LibrarySnapshotCache()
    before = _compute(meta, enriched=False, cache=cache)
    first = _compute(meta, cache=cache)
    assert "cosmos" not in before.queries and "cosmos" in first.queries
    assert "Atlas céleste" in first.queries
    assert first.books_count == before.books_count == 1
    baseline = {row.item["title"]: row for row in before.ranked}
    enriched = {row.item["title"]: row for row in first.ranked}
    # The fixture returns the same offers for every query. RRF keeps offers
    # found by at least two queries even with zero documentary content score.
    # Compare relevance and reasons, not disappearance of those offers.
    assert set(baseline) == set(enriched) == {"Journal", "Cookbook", "Cosmic atlas", "Injected"}
    assert enriched["Cosmic atlas"].score > baseline["Cosmic atlas"].score
    assert "thèmes proches : cosmos" in enriched["Cosmic atlas"].reasons
    assert not any(reason.startswith("thèmes proches") for reason in baseline["Cosmic atlas"].reasons)
    assert not any(reason.startswith("thèmes proches") for reason in enriched["Injected"].reasons)
    assert enriched["Cosmic atlas"].score > enriched["Injected"].score
    assert enriched["Journal"].item["isbn"] == "9780140328721"
    other = _compute(meta, "B", cache=cache)
    assert "cuisine" in other.queries and "cosmos" not in other.queries
    meta.rows["A"][0].pop("public_documentary")
    after = _compute(meta, cache=cache)
    assert after.queries == before.queries
    assert [(row.item["title"], row.score, row.reasons) for row in after.ranked] == [
        (row.item["title"], row.score, row.reasons) for row in before.ranked
    ]
    _compute(meta, enriched=False, cache=cache)
    assert meta.calls == [("legacy", "A"), ("documentary", "A"),
                          ("documentary", "B"), ("documentary", "A")]


def test_legacy_broker_and_dynamic_mock_keep_historical_cache():
    meta = Mock(library_entries=Mock(return_value=[_book()]))
    cache = LibrarySnapshotCache()
    first = _compute(meta, cache=cache)
    second = _compute(meta, cache=cache)
    assert first.queries == second.queries
    meta.library_entries.assert_called_once_with(identity_id="A", scan=False)
    assert not meta.library_documentary_entries.called


def test_declared_broker_failure_does_not_fall_back_to_stale_cache():
    class Failed(_Metadata):
        def library_documentary_entries(self, *, identity_id):
            raise RuntimeError("documentary_read_failed")

    meta, cache = Failed(), LibrarySnapshotCache()
    _compute(meta, enriched=False, cache=cache)
    with pytest.raises(RuntimeError, match="documentary_read_failed"):
        _compute(meta, cache=cache)
    assert meta.calls == [("legacy", "A")]


def test_documentary_weights_native_precedence_and_candidate_boundary():
    book = _book(facts={"subjects": ("ASTRONOMIE", "Cosmos"), "series": ("C Series",)})
    book["metadata"]["series"] = ["Native Series"]
    original = deepcopy(book)
    profile = build_profile([book], identity_id="A", include_public_documentary=True)
    assert profile.subjects == {"astronomie": 1, "cosmos": 1}
    assert profile.series == {"native series": 1}
    assert build_profile([book]).subjects == {"astronomie": 1}
    assert book == original
    assert content_score(profile, {"title": "Atlas", "public_documentary": {"subjects": ("Cosmos",)}}) == (0.0, ())
    for preference, expected in (("liked", 2), ("not_interested", 0)):
        weighted = build_profile(
            [book], identity_id="A", include_public_documentary=True,
            documentary_source_policy="attested_local",
            explicit_signals=(ExplicitReadingSignal("A", "artifact:a", preference),),
        )
        assert weighted.subjects.get("cosmos", 0) == expected
        assert is_already_present(weighted, {"isbn": book["isbn"], "title": "Autre"})


@pytest.mark.parametrize("facts", [
    {"subjects": ["Cosmos"]},
    {"subjects": ("Cosmos", {"label": "Secret"})},
    {"subjects": ("Cosmos",) * 33},
    {"subjects": ("Cosmos",), "awards": ("Prix",)},
    {"subjects": ("Cosmos\n",)},
    {"subjects": ("x" * 8193,)},
])
def test_malformed_facet_is_not_a_signal(facts):
    book = _book(facts=facts)
    assert build_profile([book], identity_id="A", include_public_documentary=True) == build_profile([book])


@pytest.mark.parametrize("change", [
    {"identity_id": "B"}, {"state": "remote_loan_active"}, {"local": False},
    {"placement_id": "wrong"}, {"placements": []},
    {"placements": [{"placement_id": "p-a", "identity_id": "B", "state": "present"}]},
    {"placements": [{"placement_id": "p-a", "identity_id": "A", "state": "absent"}]},
])
def test_only_exact_local_scope_supplies_public_labels(change):
    book = _book(facts={"subjects": ("Cosmos",)})
    book.update(change)
    assert build_profile([book], identity_id="A", include_public_documentary=True).subjects == {"astronomie": 1}
