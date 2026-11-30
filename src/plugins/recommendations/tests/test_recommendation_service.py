import logging

import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from recommendation_service import LibrarySnapshotCache, compute_recommendations
from recommendation_engine import ExplicitReadingSignal


class Metadata:
    def __init__(self):
        self.calls = []

    def library_entries(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs["identity_id"] == "id-1"
        return [
            {"title": "Seed 1", "author": "Alice", "metadata": {"subjects": ["histoire"]}},
            {"title": "Seed 2", "author": "Alice", "metadata": {"subjects": ["mémoire"]}},
        ]


class Catalog:
    def searchable_providers(self):
        return [("opds", "OPDS test")]

    def search(self, query, **kwargs):
        assert kwargs["force"] is False
        return [{"title": f"Candidate {query}", "author": "Alice", "metadata": {"subjects": ["histoire"]}, "source_provider": "opds"}]


class ProgressiveCatalog:
    def __init__(self):
        self.calls = []

    def searchable_providers(self):
        return [("a", "Catalogue A"), ("b", "Catalogue B")]

    def search_progressive(self, query, *, on_batch, **kwargs):
        self.calls.append((query, kwargs))
        assert kwargs["force"] is False
        assert kwargs["scope"] == "digital"
        on_batch(SimpleNamespace(
            provider_id="a", results=({"title": f"{query} A", "author": "Alice", "source_provider": "a"},),
            warnings=(), error_message="", cached=True,
        ))
        on_batch(SimpleNamespace(
            provider_id="b", results=({"title": f"{query} B", "author": "Alice", "source_provider": "b"},),
            warnings=(), error_message="", cached=False,
        ))
        return SimpleNamespace(warnings=(), cancelled=False)


def test_service_uses_public_brokers_and_returns_results(caplog):
    metadata = Metadata()
    with caplog.at_level(logging.INFO, logger="cifereca.plugin.recommendations"):
        result = compute_recommendations(metadata, Catalog(), "id-1", max_queries=3)
    assert metadata.calls == [{"identity_id": "id-1", "scan": False}]
    assert result.books_count == 2
    assert result.providers == (("opds", "OPDS test"),)
    assert result.ranked
    assert result.cache_unknown_calls == len(result.queries)
    assert [book["title"] for book in result.profile_books] == ["Seed 1", "Seed 2"]

    # Trace is produced by the very same service computation; no second scan.
    rows = [
        record.getMessage()
        for record in caplog.records
        if record.name == "cifereca.plugin.recommendations"
        and "TRACE recommendations performance" in record.getMessage()
    ]
    assert len(rows) == 1
    trace = rows[0]
    assert f"books={result.books_count}" in trace
    assert f"queries={len(result.queries)}" in trace
    assert f"providers={len(result.providers)}" in trace
    for field in ("snapshot_ms=", "snapshot_cached=", "profile_ms=", "providers_ms=", "catalog_ms=", "rank_ms=", "total_ms="):
        assert field in trace
    assert "id-1" not in trace
    assert "Seed 1" not in trace
    assert "Candidate" not in trace


def test_progressive_search_reports_cache_network_and_progress():
    events = []
    catalog = ProgressiveCatalog()
    result = compute_recommendations(Metadata(), catalog, "id-1", max_queries=2, progress=lambda *args: events.append(args))
    assert len(catalog.calls) == len(result.queries)
    assert result.cache_batches == len(result.queries)
    assert result.network_batches == len(result.queries)
    assert result.cache_unknown_calls == 0
    assert events
    assert events[-1][0] == events[-1][1]
    assert events[-1][2] == ""
    assert any("catalogues 1/2" in event[2] for event in events)
    assert any("cache 1 / hors cache 0" in event[2] for event in events)


def test_progressive_provider_rows_are_fairly_interleaved_before_limit():
    class ThreeResults(ProgressiveCatalog):
        def search_progressive(self, query, *, on_batch, **kwargs):
            on_batch(SimpleNamespace(
                provider_id="a",
                results=tuple({"title": f"A{i}", "author": "Alice", "source_provider": "a"} for i in range(4)),
                warnings=(), error_message="", cached=True,
            ))
            on_batch(SimpleNamespace(
                provider_id="b",
                results=tuple({"title": f"B{i}", "author": "Alice", "source_provider": "b"} for i in range(4)),
                warnings=(), error_message="", cached=True,
            ))
            return SimpleNamespace(warnings=(), cancelled=False)

    result = compute_recommendations(Metadata(), ThreeResults(), "id-1", max_queries=1, per_query=4, max_results=10, exploration=0)
    titles = {row.item["title"] for row in result.ranked}
    assert any(title.startswith("A") for title in titles)
    assert any(title.startswith("B") for title in titles)


def test_progressive_and_final_rankings_keep_all_credential_bound_notices():
    class MultiAccountCatalog(Catalog):
        def search_progressive(self, query, *, on_batch, **kwargs):
            common = {
                "title": "Candidate", "author": "Alice",
                "isbn": "9780306406157",
                "metadata": {"subjects": ["histoire"]},
                "source_provider": "opds", "record_id": "record-1",
            }
            for credential in ("account-a", "account-b"):
                on_batch(SimpleNamespace(
                    provider_id="opds",
                    results=({**common, "source_credential": credential},),
                    warnings=(), error_message="", cached=True,
                ))
            return SimpleNamespace(warnings=(), cancelled=False)

    events = []
    result = compute_recommendations(
        Metadata(), MultiAccountCatalog(), "id-1",
        max_queries=1, exploration=0, partial=events.append,
    )

    assert len(events) == 2
    assert [n.source_credential for n in events[0].ranked[0].notices] == ["account-a"]
    assert {n.source_credential for n in events[1].ranked[0].notices} == {
        "account-a", "account-b"
    }
    assert len(result.ranked) == 1
    assert {n.source_credential for n in result.ranked[0].notices} == {
        "account-a", "account-b"
    }


class OwnedCatalog:
    def searchable_providers(self):
        return [("opds", "OPDS test")]

    def search(self, query, **kwargs):
        return [{
            "title": "Seed 1",
            "author": "Alice",
            "metadata": {"subjects": ["histoire"]},
            "source_provider": "opds",
        }]


def test_service_can_include_owned_books_when_filter_is_disabled():
    hidden = compute_recommendations(Metadata(), OwnedCatalog(), "id-1", max_queries=2)
    shown = compute_recommendations(
        Metadata(),
        OwnedCatalog(),
        "id-1",
        max_queries=2,
        exclude_owned=False,
    )
    assert hidden.ranked == ()
    assert shown.ranked
    assert shown.ranked[0].item["title"] == "Seed 1"


def test_snapshot_cache_reuses_library_projection_until_invalidated():
    metadata = Metadata()
    cache = LibrarySnapshotCache()

    first = compute_recommendations(
        metadata, Catalog(), "id-1", max_queries=2, snapshot_cache=cache
    )
    second = compute_recommendations(
        metadata, Catalog(), "id-1", max_queries=2, snapshot_cache=cache
    )

    assert len(metadata.calls) == 1
    assert first.profile_books == second.profile_books

    cache.invalidate()
    compute_recommendations(
        metadata, Catalog(), "id-1", max_queries=2, snapshot_cache=cache
    )
    assert len(metadata.calls) == 2


def test_snapshot_cache_reloads_if_invalidated_during_inflight_read():
    class BlockingMetadata:
        def __init__(self):
            self.calls = 0
            self.first_read_started = Event()
            self.release_first_read = Event()

        def library_entries(self, **kwargs):
            assert kwargs == {"identity_id": "id-1", "scan": False}
            self.calls += 1
            if self.calls == 1:
                self.first_read_started.set()
                assert self.release_first_read.wait(timeout=2)
                return [{"title": "Stale", "author": "Alice"}]
            return [{"title": "Fresh", "author": "Alice"}]

    metadata = BlockingMetadata()
    cache = LibrarySnapshotCache()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(cache.load, metadata, "id-1")
        assert metadata.first_read_started.wait(timeout=2)

        cache.invalidate("id-1")
        metadata.release_first_read.set()
        snapshot = future.result(timeout=2)

    assert metadata.calls == 2
    assert snapshot.books[0]["title"] == "Fresh"
    assert snapshot.cached is False
    assert cache._inflight == {}

    cached = cache.load(metadata, "id-1")
    assert cached.cached is True
    assert cached.books == snapshot.books
    assert metadata.calls == 2


def test_snapshot_cache_can_invalidate_one_identity_without_dropping_others():
    class MultiMetadata:
        def __init__(self):
            self.calls = []

        def library_entries(self, **kwargs):
            identity_id = kwargs["identity_id"]
            self.calls.append(identity_id)
            return [{"title": f"Seed {identity_id}", "author": "Alice", "metadata": {"subjects": ["histoire"]}}]

    metadata = MultiMetadata()
    cache = LibrarySnapshotCache()
    cache.load(metadata, "id-1")
    cache.load(metadata, "id-2")
    cache.load(metadata, "id-1")
    cache.load(metadata, "id-2")
    assert metadata.calls == ["id-1", "id-2"]

    cache.invalidate("id-1")
    cache.load(metadata, "id-1")
    cache.load(metadata, "id-2")
    assert metadata.calls == ["id-1", "id-2", "id-1"]


class ExactPreferenceMetadata:
    def __init__(self):
        self.calls = []

    def library_entries(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs == {"identity_id": "id-1", "scan": False}
        return [
            {"key": "entry:bob", "identity_id": "id-1",
             "title": "First book", "author": "Bob"},
            {"key": "entry:alice", "identity_id": "id-1",
             "title": "Second book", "author": "Alice"},
        ]


class PreferenceCatalog:
    def __init__(self):
        self.queries = []

    def searchable_providers(self):
        return [("test", "Catalogue test")]

    def search(self, query, **kwargs):
        assert kwargs["force"] is False
        self.queries.append(query)
        return []


def test_service_optin_explicit_preferences_change_queries_without_rescan():
    metadata = ExactPreferenceMetadata()
    catalog = PreferenceCatalog()
    cache = LibrarySnapshotCache()
    ordinary = compute_recommendations(
        metadata, catalog, "id-1", max_queries=2, snapshot_cache=cache,
    )
    preferred = compute_recommendations(
        metadata, catalog, "id-1", max_queries=2, snapshot_cache=cache,
        explicit_signals=(ExplicitReadingSignal(
            "id-1", "entry:bob", "liked",
        ),),
    )
    # Equal neutral weights are ordered by normalized signal, not input
    # order. A real opt-in must still overcome that deterministic tie.
    assert ordinary.queries[:2] == ("Alice", "Bob")
    assert preferred.queries[:2] == ("Bob", "Alice")
    assert ordinary.books_count == preferred.books_count == 2
    assert metadata.calls == [{"identity_id": "id-1", "scan": False}]
    assert catalog.queries == ["Alice", "Bob", "Bob", "Alice"]


def test_cross_identity_explicit_feedback_cannot_trigger_search():
    catalog = PreferenceCatalog()
    with pytest.raises(ValueError, match="invalid_explicit_reading_signal"):
        compute_recommendations(
            ExactPreferenceMetadata(), catalog, "id-1",
            explicit_signals=(ExplicitReadingSignal(
                "id-2", "entry:alice", "liked",
            ),),
        )
    assert catalog.queries == []


def test_saved_preference_revocation_with_no_catalogues_cancels_result():
    class RevokedMetadata(ExactPreferenceMetadata):
        def __init__(self):
            super().__init__()
            self.revision = 1

        def reading_preference_snapshot(self, *, identity_id):
            assert identity_id == "id-1"
            return SimpleNamespace(
                revision=self.revision,
                preferences=(("entry:alice", "liked"),),
            )

    class NoCatalogues:
        def searchable_providers(self):
            metadata.revision = 2  # Revoked after preference snapshot.
            return ()

        def search(self, *args, **kwargs):
            raise AssertionError("catalogue search must not run")

    metadata = RevokedMetadata()
    result = compute_recommendations(
        metadata, NoCatalogues(), "id-1",
        use_saved_explicit_preferences=True,
    )
    assert result.cancelled is True
    assert result.ranked == ()
    assert result.providers == ()


def test_saved_preference_stable_with_no_catalogues_keeps_empty_result():
    class StableMetadata(ExactPreferenceMetadata):
        def reading_preference_snapshot(self, *, identity_id):
            assert identity_id == "id-1"
            return SimpleNamespace(
                revision=1,
                preferences=(("entry:alice", "liked"),),
            )

    class NoCatalogues:
        def searchable_providers(self):
            return ()

    result = compute_recommendations(
        StableMetadata(), NoCatalogues(), "id-1",
        use_saved_explicit_preferences=True,
    )
    assert result.cancelled is False
    assert result.ranked == ()


# P1 #4681: provider diagnostics are untrusted, including exception strings.
def test_progressive_catalogue_warnings_never_publish_private_provider_payloads():
    from types import SimpleNamespace as NS

    secret = "/private/account/reader.acsm?token=DO_NOT_PUBLISH"

    class PrivateWarning:
        def __str__(self):
            raise AssertionError("warning payload must not be stringified")

    class CatalogWithPrivateWarnings(Catalog):
        def search_progressive(self, query, *, on_batch, **kwargs):
            on_batch(NS(
                provider_id="opds", results=(), warnings=(secret, PrivateWarning()),
                error_message=secret, error_code="PRIVATE", cached=False,
            ))
            return NS(warnings=(secret,), cancelled=False)

    result = compute_recommendations(
        Metadata(), CatalogWithPrivateWarnings(), "id-1", max_queries=1,
    )
    assert set(result.warnings) == {
        "catalogue_batch_warning", "catalogue_summary_warning",
        "catalogue_provider_failed",
    }
    assert secret not in repr(result.warnings)
    assert result.catalogue_observations[0].failures == 1


@pytest.mark.parametrize("progressive", [False, True])
def test_catalogue_search_exception_is_a_closed_warning(progressive):
    secret = "https://private.example/receipt?token=NEVER_PUBLIC"

    class FailedCatalog(Catalog):
        def search(self, query, **kwargs):
            raise RuntimeError(secret)

        if progressive:
            def search_progressive(self, query, **kwargs):
                raise RuntimeError(secret)

    result = compute_recommendations(Metadata(), FailedCatalog(), "id-1", max_queries=1)
    assert result.warnings == ("catalogue_search_failed",)
    assert secret not in repr(result.warnings)


def test_explicit_reader_catalogue_facet_is_used_instead_of_unscoped_broker():
    class Broker:
        def __init__(self):
            self.identities = []
            self.scoped = ProgressiveCatalog()

        def for_identity(self, identity_id):
            self.identities.append(identity_id)
            return self.scoped

        def searchable_providers(self):
            pytest.fail("unscoped catalogue inventory")

        def search_progressive(self, *args, **kwargs):
            pytest.fail("unscoped catalogue search")

    broker = Broker()
    result = compute_recommendations(Metadata(), broker, "id-1", max_queries=2)
    assert broker.identities == ["id-1"]
    assert broker.scoped.calls and result.ranked


@pytest.mark.parametrize("progressive", [True, False])
def test_durable_public_c_remains_visible_when_live_supplier_also_replies(progressive):
    """A successful but partial live provider window must not remove local C."""
    known = {
        "title": "Archives de l'histoire", "author": "Alice",
        "metadata": {"subjects": ["histoire"], "notice_c_known": True},
        "source_provider": "bnf", "source_collection": "notice_c_public",
        "source_credential": "", "record_id": "known-1",
        "docbase": "digital-books", "medium": "digital",
    }
    live = {
        "title": "Chroniques de l'histoire", "author": "Alice",
        "metadata": {"subjects": ["histoire"]},
        "source_provider": "paris", "source_credential": "card-alice",
        "record_id": "live-2", "docbase": "digital-books", "medium": "digital",
    }

    class Mixed:
        def searchable_providers(self):
            return (("paris", "Paris"),)

        def known_public_notices(self, query, **kwargs):
            assert query
            assert kwargs["scope"] == "digital"
            assert kwargs["provider_ids"] == ()  # C survives absent BnF session.
            return [known]

        def search(self, query, **kwargs):
            return [live]

    class MixedProgressive(Mixed):
        def search_progressive(self, query, *, on_batch, **kwargs):
            on_batch(SimpleNamespace(
                provider_id="paris", results=(live,), warnings=(),
                error_message="", cached=False,
            ))
            return SimpleNamespace(warnings=(), cancelled=False)

    notices = []
    result = compute_recommendations(
        Metadata(), MixedProgressive() if progressive else Mixed(),
        "id-1", max_queries=1, exploration=0, exclude_owned=False,
        partial=notices.append,
    )
    titles = {row.item["title"] for row in result.ranked}
    assert {"Archives de l'histoire", "Chroniques de l'histoire"} <= titles
    # C is published BEFORE the supplier callback, not substituted for it.
    assert notices and notices[0].provider_done == 0
    assert any(row.item["title"] == "Archives de l'histoire"
               for row in notices[0].ranked)
    if progressive:
        assert result.catalogue_observations[0].results_seen == 1
        assert result.network_batches == 1
        assert result.cache_unknown_calls == 0
    else:
        assert result.cache_unknown_calls == 1
    assert result.cancelled is False


def test_failed_live_supplier_preserves_one_c_batch_not_a_duplicate():
    class Broken:
        def searchable_providers(self):
            return (("paris", "Paris"),)

        def known_public_notices(self, query, **kwargs):
            return [{
                "title": "Archives histoire", "author": "Alice",
                "metadata": {"subjects": ["histoire"], "notice_c_known": True},
                "source_provider": "bnf", "source_collection": "notice_c_public",
                "source_credential": "", "record_id": "known-a",
            }]

        def search(self, query, **kwargs):
            raise RuntimeError("private-provider-diagnostic")

    result = compute_recommendations(
        Metadata(), Broken(), "id-1",
        max_queries=1, exploration=0, exclude_owned=False,
    )
    assert len(result.ranked) == 1
    assert result.ranked[0].item["title"] == "Archives histoire"
    assert result.warnings == ("catalogue_search_failed",)
    assert result.cache_unknown_calls == 0
    assert "private-provider-diagnostic" not in str(result.warnings)


def test_c_first_does_not_alias_distinct_public_source_collections():
    """Two original C branches of one displayed book survive ranking intact."""
    common = {
        "id": "public-c:edition-same", "title": "Archives de l'histoire",
        "author": "Alice", "metadata": {"subjects": ["histoire"]},
        "source_provider": "bnf", "source_credential": "",
        "record_id": "same-record", "docbase": "digital-books",
        "medium": "digital", "revision_id": "2026-11",
    }
    first = {**common, "source_collection": "public-branch-a"}
    second = {**common, "source_collection": "public-branch-b"}

    class OnlyKnownC:
        def searchable_providers(self):
            return []

        def known_public_notices(self, query, **kwargs):
            assert query and kwargs["provider_ids"] == ()
            return [first, second]

        def search(self, *_args, **_kwargs):
            pytest.fail("reading known C must not dispatch a supplier GET")

    intermediate = []
    result = compute_recommendations(
        Metadata(), OnlyKnownC(), "id-1", max_queries=1,
        exploration=0, exclude_owned=False, partial=intermediate.append,
    )
    assert result.providers == () and result.network_batches == 0
    assert result.ranked and intermediate
    for rows in (result.ranked, intermediate[-1].ranked):
        selected = next(
            row for row in rows
            if row.item["id"] == "public-c:edition-same"
        )
        assert {variant.source_collection for variant in selected.notices} == {
            "public-branch-a", "public-branch-b",
        }
        assert len(selected.notices) == 2
        assert all(variant.source_credential == "" for variant in selected.notices)


def test_dispatch_trace_separates_local_c_reads_broker_calls_and_cache_batches(caplog):
    class PublicCAndCatalogue(ProgressiveCatalog):
        def __init__(self):
            super().__init__()
            self.known = []

        def known_public_notices(self, query, **kwargs):
            self.known.append(query)
            return []

    catalog = PublicCAndCatalogue()
    with caplog.at_level(logging.INFO, logger="cifereca.plugin.recommendations"):
        result = compute_recommendations(Metadata(), catalog, "id-1", max_queries=2)
    n = len(result.queries)
    assert len(catalog.calls) == len(catalog.known) == n
    trace, = [r.getMessage() for r in caplog.records
              if "TRACE recommendations catalogue-dispatch" in r.getMessage()]
    assert f"broker_search_calls={n}" in trace
    assert f"known_notice_calls={n}" in trace
    assert f"cached_batches={n}" in trace
    assert f"noncached_batches={n}" in trace
    assert "legacy_observed_calls=0" in trace


@pytest.mark.parametrize("progressive", (False, True))
def test_public_c_group_exact_occurrences_and_legacy_homonyms(monkeypatch, progressive):
    import recommendation_service as service
    monkeypatch.setattr(service, "build_queries", lambda *a, **k: ("histoire", "Alice"))
    known = {"title": "Histoire", "author": "Alice", "source_provider": "public",
             "source_credential": "", "record_id": "one", "docbase": "book",
             "source_collection": "notice_c_public", "metadata": {"subjects": ["histoire"]}}
    live = {**known, "source_credential": "__public__", "source_collection": "public"}
    other = {**live, "record_id": "two"}
    unproven = {**live, "record_id": "three"}
    epochs = {id(known): "edition-one-epoch-1", id(live): "edition-one-epoch-1",
              id(other): "edition-one-epoch-2"}
    reads = []
    class Broker:
        def searchable_providers(self):
            return (("public", "Public"),)
        def known_public_notices(self, query, **kwargs):
            return [known]
        def search(self, query, **kwargs):
            return [live, other, unproven]
        def public_c_ranking_group_key(self, item):
            reads.append(id(item))
            return epochs.get(id(item))
    class Progressive(Broker):
        def search_progressive(self, query, *, on_batch, **kwargs):
            on_batch(SimpleNamespace(provider_id="public", results=self.search(query),
                                     cached=True, warnings=(), error_message=""))
            return SimpleNamespace(cancelled=False, warnings=())
    partials = []
    result = compute_recommendations(Metadata(), Progressive() if progressive else Broker(),
                                     "id-1", max_queries=2, exploration=0, partial=partials.append)
    assert len(result.ranked) == 3
    joined, = [r for r in result.ranked if len(r.notices) == 2]
    assert {id(n.item) for n in joined.notices} == {id(known), id(live)}
    assert joined.query_hits == 2
    assert {id(n.item) for r in result.ranked for n in r.notices} == {
        id(known), id(live), id(other), id(unproven)}
    assert len(reads) == len(set(reads)) == 4
    for partial in partials:
        keys = [r.group_key for r in partial.ranked if r.group_key]
        assert len(keys) == len(set(keys))
    assert any(r.group_key == joined.group_key for p in partials for r in p.ranked)
