"""#4681: documentary labels participate in the existing thematic signal only."""
import pytest

from recommendation_engine import (
    ExplicitReadingSignal, build_profile, build_queries, candidate_similarity,
    content_score, is_already_present, rank_candidates,
)
from recommendation_engine_fast import rank_candidates_prepared, score_candidate_cached


def test_new_labels_are_equivalent_to_existing_subjects_without_double_weight():
    seed = {"title": "Journal", "author": "Autrice", "metadata": {
        "subjects": ["Astronomie", "Cosmos"],
    }}
    projected = {**seed, "metadata": {
        "keywords": ["Astronomie"], "themes": ["Cosmos"],
        "subjects": ["Astronomie"], "epub_metadata": {"keywords": ["COSMOS"]},
    }}
    profile = build_profile([seed])
    assert build_profile([projected]) == profile
    assert profile.subjects == {"astronomie": 1, "cosmos": 1}
    assert build_queries([projected]) == build_queries([seed])
    subject_candidate = {"title": "Nouvel ouvrage", "metadata": {
        "subjects": ["Astronomie", "Cosmos"],
    }}
    c_candidate = {**subject_candidate, "metadata": {
        "keywords": ["Astronomie"], "themes": ["Cosmos"],
        "subjects": ["Cosmos"],
    }}
    assert content_score(profile, c_candidate) == content_score(profile, subject_candidate)
    assert content_score(profile, c_candidate)[1] == ("thèmes proches : astronomie, cosmos",)
    assert candidate_similarity(c_candidate, seed) == candidate_similarity(subject_candidate, seed)


def test_same_corpus_before_after_rank_diversity_and_possession(monkeypatch):
    import recommendation_engine as engine
    import recommendation_engine_fast as fast

    books = [
        {"title": "Journal", "author": "Autrice", "isbn": "9780306406157",
         "metadata": {"subjects": ["Astronomie", "Cosmos"]}},
    ]
    match = {"title": "Atlas", "author": "Autre", "source_provider": "public",
             "record_id": "atlas", "metadata": {"keywords": ["Astronomie"], "themes": "Cosmos"}}
    equivalent = {"title": "Carte", "author": "Autre", "source_provider": "public",
                  "record_id": "carte", "metadata": {"subjects": ["Astronomie", "Cosmos"]}}
    diverse = {"title": "Biographie", "author": "Autrice", "source_provider": "public",
               "record_id": "bio"}
    owned = {"title": "Atlas possédé", "author": "Autre", "isbn": "9780306406157",
             "metadata": {"keywords": ["Astronomie"], "themes": "Cosmos"}}
    # Same title as the owned book, but a different attested author and ISBN.
    homonym = {"title": "Journal", "author": "Autre", "isbn": "9780140328721",
               "metadata": {"keywords": ["Astronomie"]}}
    batches = [[match, equivalent, diverse, owned, homonym]]
    profile = build_profile(books)

    def legacy_subjects(item):
        return engine.field_values(
            item, "subjects", "subject", "tags", "genres", "genre", "categories",
        )

    with monkeypatch.context() as legacy:
        legacy.setattr(engine, "subject_values", legacy_subjects)
        legacy.setattr(fast, "subject_values", legacy_subjects)
        before = rank_candidates_prepared(profile, batches, exploration=0)
        # The homonym already has a title-based lexical match; its distinct
        # ISBN/author must remain admitted in both arms.
        assert {row.item["title"] for row in before} == {"Carte", "Biographie", "Journal"}
        homonym_before = next(row.score for row in before if row.item is homonym)

    assert is_already_present(profile, owned)
    assert not is_already_present(profile, homonym)
    for exploration in (0, 25, 100):
        after = rank_candidates_prepared(profile, batches, exploration=exploration)
        assert {row.item["title"] for row in after} == {"Atlas", "Carte", "Biographie", "Journal"}
        assert next(row.score for row in after if row.item is homonym) > homonym_before
        assert next(row for row in after if row.item is match).reasons == (
            "thèmes proches : astronomie, cosmos",
        )
        legacy_ranker = rank_candidates(books, batches, exploration=exploration)
        assert [(row.item["title"], row.score) for row in after] == [
            (row.item["title"], row.score) for row in legacy_ranker
        ]
    assert candidate_similarity(match, equivalent) > candidate_similarity(match, diverse)


def test_cache_key_distinguishes_new_label_values_and_profiles():
    profile = build_profile([{"title": "A", "metadata": {"themes": ["Astronomie"]}}])
    other_profile = build_profile([{"title": "B", "metadata": {"themes": ["Cuisine"]}}])
    item = {"title": "Atlas", "metadata": {"keywords": ["Astronomie"]}}
    other = {**item, "metadata": {"keywords": ["Cuisine"]}}
    cache = {}
    assert score_candidate_cached(profile, item, cache)[0] > 0
    assert score_candidate_cached(profile, other, cache) == (0.0, ())
    assert score_candidate_cached(other_profile, item, cache) == (0.0, ())
    assert score_candidate_cached(other_profile, other, cache)[0] > 0
    assert score_candidate_cached(profile, item, cache) == content_score(profile, item)


@pytest.mark.parametrize("bad", [
    {"label": "Astronomie"}, ["Astronomie", {"secret": "Cosmos"}],
    ["Astronomie"] * 33, ["Astronomie" * 1000],
])
def test_new_fields_do_not_recurse_into_unadmitted_shapes_or_alternatives(bad):
    profile = build_profile([{"title": "A", "metadata": {"subjects": ["Astronomie"]}}])
    item = {"title": "Atlas", "metadata": {
        "keywords": bad, "themes": bad, "awards": ["Astronomie"],
        "notice_c_source_alternatives": [{"themes": ["Astronomie"]}],
        "reading_feedback": "liked",
    }}
    assert content_score(profile, item) == (0.0, ())


def test_new_labels_follow_existing_explicit_consent_and_exclusion_weights():
    book = {"title": "Journal", "key": "entry:a", "identity_id": "alice",
            "isbn": "9780306406157", "metadata": {"keywords": ["Astronomie"]}}
    # No actual reading preference can be inferred from supplier provenance.
    remote = {**book, "state": "remote_loan_active", "entitlement_type": "loan"}
    assert build_profile([book]) == build_profile([remote])
    for preference, expected in (("liked", {"astronomie": 2}), ("not_interested", {})):
        weighted = build_profile(
            [remote], identity_id="alice",
            explicit_signals=(ExplicitReadingSignal("alice", "entry:a", preference),),
        )
        assert weighted.subjects == expected
        assert is_already_present(weighted, {"isbn": book["isbn"], "title": "Autre"})
    local_only = build_profile([remote], identity_id="alice",
                               documentary_source_policy="attested_local")
    assert local_only.subjects == {}
    assert local_only.identifiers == build_profile([remote]).identifiers
