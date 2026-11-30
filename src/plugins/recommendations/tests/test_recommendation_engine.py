from recommendation_engine import (
    build_profile,
    build_queries,
    candidate_key,
    identifier_values,
    is_already_present,
    rank_candidates,
)


def test_rank_excludes_existing_and_prefers_matching_author_subject():
    books = [
        {"title": "La ville invisible", "author": "Alice Martin", "metadata": {"subjects": ["urbanisme", "mémoire"]}, "isbn": "1111111111"},
        {"title": "Mémoire des rues", "author": "Alice Martin", "metadata": {"subjects": ["ville", "histoire"]}},
        {"title": "Océan noir", "author": "Bob Durand", "metadata": {"subjects": ["mer", "aventure"]}},
    ]
    batches = [[
        {"title": "Autres villes", "author": "Alice Martin", "metadata": {"subjects": ["urbanisme", "histoire"]}, "source_provider": "p1"},
        {"title": "La ville invisible", "author": "Alice Martin", "isbn": "1111111111", "source_provider": "p1"},
        {"title": "Cuisine rapide", "author": "C. Chef", "metadata": {"subjects": ["cuisine"]}, "source_provider": "p1"},
    ]]
    ranked = rank_candidates(books, batches)
    assert ranked[0].item["title"] == "Autres villes"
    assert all(row.item["title"] != "La ville invisible" for row in ranked)
    assert ranked[0].score >= 15


def test_rrf_rewards_candidate_found_by_multiple_profile_signals():
    books = [
        {"title": "Un", "author": "Alice Martin", "metadata": {"subjects": ["histoire"]}},
        {"title": "Deux", "author": "Alice Martin", "metadata": {"subjects": ["mémoire"]}},
    ]
    common = {"title": "Candidat", "author": "Alice Martin", "metadata": {"subjects": ["histoire"]}, "source_provider": "p1"}
    other = {"title": "Autre", "author": "Alice Martin", "source_provider": "p1"}
    ranked = rank_candidates(books, [[common, other], [common]])
    assert ranked[0].item["title"] == "Candidat"
    assert ranked[0].query_hits == 2


def test_dedup_keeps_multiple_sources():
    books = [{"title": "Seed", "author": "A. Auteur", "metadata": {"subjects": ["science"]}}]
    one = {"title": "Candidate", "author": "A. Auteur", "isbn": "9780306406157", "source_provider": "p1"}
    two = {"title": "Candidate", "author": "A. Auteur", "isbn": "9780306406157", "source_provider": "p2"}
    ranked = rank_candidates(books, [[one], [two]])
    assert len(ranked) == 1
    assert set(ranked[0].sources) == {"p1", "p2"}


def test_notice_variants_keep_credentials_and_records_without_inventing_provenance():
    from recommendation_engine_fast import rank_candidates_prepared

    books = [{"title": "Seed", "author": "Alice", "metadata": {"subjects": ["histoire"]}}]
    base = {
        "title": "Candidate",
        "author": "Alice",
        "isbn": "9780306406157",
        "metadata": {"subjects": ["histoire"]},
        "source_provider": "provider",
        "docbase": "BOOKS",
        "source_collection": "digital",
    }
    account_a = {**base, "source_credential": "account-a", "record_id": "record-1"}
    account_b = {**base, "source_credential": "account-b", "record_id": "record-1"}
    other_record = {**base, "source_credential": "account-a", "record_id": "record-2"}
    unresolved = {**base, "record_id": "record-3"}
    batches = [[account_a, account_b], [dict(account_a), other_record, unresolved]]

    for ranked in (
        rank_candidates(books, batches, exploration=0),
        rank_candidates_prepared(build_profile(books), batches, exploration=0),
    ):
        assert len(ranked) == 1
        candidate = ranked[0]
        assert candidate.sources == ("provider",)
        assert len(candidate.notices) == 4  # repeated same account + record is folded
        assert candidate.notices[0].item is account_a
        assert [
            (n.source_credential, n.record_id, n.isbn)
            for n in candidate.notices
        ] == [
            ("account-a", "record-1", "9780306406157"),
            ("account-b", "record-1", "9780306406157"),
            ("account-a", "record-2", "9780306406157"),
            ("", "record-3", "9780306406157"),
        ]
        assert [n.has_source_coordinates for n in candidate.notices] == [
            True, True, True, False
        ]


def test_different_attested_isbns_stay_separate_editions():
    books = [{"title": "Seed", "author": "Alice", "metadata": {"subjects": ["histoire"]}}]
    editions = [
        {
            "title": "Candidate", "author": "Alice", "isbn": isbn,
            "source_provider": "p", "source_credential": "account",
            "record_id": str(index), "metadata": {"subjects": ["histoire"]},
        }
        for index, isbn in enumerate(("9780306406157", "9780140328721"), 1)
    ]
    ranked = rank_candidates(books, [editions], exploration=0)
    assert len(ranked) == 2
    assert {row.notices[0].isbn for row in ranked} == {
        "9780306406157", "9780140328721"
    }


def test_queries_start_with_repeated_author():
    books = [
        {"title": "Un", "author": "Alice Martin", "metadata": {"subjects": ["histoire"]}},
        {"title": "Deux", "author": "Alice Martin", "metadata": {"subjects": ["mémoire"]}},
        {"title": "Trois", "author": "Bob Durand", "metadata": {"subjects": ["voyage"]}},
    ]
    queries = build_queries(books)
    assert queries[0] == "Alice Martin"
    assert "Bob Durand" in queries


def test_duplicate_projections_of_one_book_do_not_amplify_reading_signals():
    book = {
        "title": "Mémoire des rues", "author": "Alice Martin",
        "series": "Archives", "subjects": ["mémoire", "histoire"],
        "description": "MÉMOIRE urbaine",
    }
    repeated = {
        **book,
        "metadata": {
            "authors": ["ALICE MARTIN"],
            "genres": ["Histoire et mémoire"],
            "collection": "ARCHIVES",
            "epub_metadata": {"subjects": ["Mémoire"], "series": "Archives"},
        },
        "provider_id": "paris", "state": "remote_loan_active",
    }
    other = {"title": "Chronique", "subjects": ["Histoire"]}

    profile = build_profile([repeated, other])
    assert profile == build_profile([book, other])
    assert profile.authors == {"alice martin": 1}
    assert profile.subjects == {"histoire": 2, "memoire": 1}
    assert profile.series == {"archives": 1}
    assert profile.title_terms["memoire"] == profile.description_terms["memoire"] == 1
    assert profile.lexical_terms["memoire"] == 1
    assert build_queries([repeated, other]) == build_queries([book, other])


def test_mmr_increases_author_diversity():
    books = [
        {"title": "A", "author": "Alice", "metadata": {"subjects": ["science fiction"]}},
        {"title": "B", "author": "Bob", "metadata": {"subjects": ["science fiction"]}},
    ]
    batch = [
        {"title": "A1", "author": "Alice", "metadata": {"subjects": ["science fiction"]}, "source_provider": "p"},
        {"title": "A2", "author": "Alice", "metadata": {"subjects": ["science fiction"]}, "source_provider": "p"},
        {"title": "B1", "author": "Bob", "metadata": {"subjects": ["science fiction"]}, "source_provider": "p"},
    ]
    ranked = rank_candidates(books, [batch], exploration=100, limit=3)
    assert ranked[0].item["author"] == "Alice"
    assert ranked[1].item["author"] == "Bob"


def test_owned_filter_uses_explicit_identifier_before_title_author_fallback():
    books = [
        {"title": "Même titre", "author": "Alice", "isbn": "9780306406157"},
    ]
    other_edition = {
        "title": "Même titre",
        "author": "Alice",
        "isbn": "9780140328721",
        "metadata": {"subjects": ["histoire"]},
        "source_provider": "p1",
    }
    ranked = rank_candidates(books, [[other_edition]], exclude_owned=True)
    assert [row.item["isbn"] for row in ranked] == ["9780140328721"]


def test_owned_filter_can_be_disabled_explicitly():
    books = [
        {"title": "Possédé", "author": "Alice", "isbn": "9781111111111", "metadata": {"subjects": ["histoire"]}},
        {"title": "Autre", "author": "Alice", "metadata": {"subjects": ["histoire"]}},
    ]
    owned = {
        "title": "Possédé",
        "author": "Alice",
        "isbn": "9781111111111",
        "metadata": {"subjects": ["histoire"]},
        "source_provider": "p1",
    }
    assert rank_candidates(books, [[owned]], exclude_owned=True) == []
    shown = rank_candidates(books, [[owned]], exclude_owned=False)
    assert len(shown) == 1
    assert shown[0].item["title"] == "Possédé"



def test_identifier_values_namespace_provider_and_source_item_together():
    left = {
        "title": "A",
        "identifiers": {"provider": "kobo", "source_item_id": "42"},
    }
    right = {
        "title": "B",
        "identifiers": {"provider": "paris", "source_item_id": "42"},
    }
    other = {
        "title": "C",
        "identifiers": {"provider": "kobo", "source_item_id": "43"},
    }

    assert identifier_values(left) == {"source:kobo:42"}
    assert identifier_values(right) == {"source:paris:42"}
    assert identifier_values(other) == {"source:kobo:43"}
    assert candidate_key(left) != candidate_key(right)
    assert candidate_key(left) != candidate_key(other)


def test_provider_name_alone_is_not_a_strong_identifier():
    item = {
        "title": "Livre",
        "author": "Autrice",
        "identifiers": {"provider": "kobo"},
    }
    assert identifier_values(item) == set()
    assert candidate_key(item).startswith("ta:")


def test_isbn10_and_isbn13_are_checksum_validated_and_canonicalized():
    isbn10 = {"title": "A", "isbn10": "0-306-40615-2"}
    isbn13 = {"title": "B", "identifiers": {"isbn13": "9780306406157"}}
    assert identifier_values(isbn10) == {"isbn:9780306406157"}
    assert identifier_values(isbn13) == {"isbn:9780306406157"}
    assert candidate_key(isbn10) == candidate_key(isbn13)


def test_invalid_isbn_is_not_a_strong_identifier():
    item = {
        "title": "Livre",
        "author": "Autrice",
        "identifiers": {"isbn13": "9780000000000"},
    }
    assert identifier_values(item) == set()
    assert candidate_key(item).startswith("ta:")


def test_different_identifier_schemes_cannot_collide_on_same_raw_value():
    doi = {"title": "A", "identifiers": {"doi": "10.1000/xyz"}}
    ark = {"title": "B", "identifiers": {"ark": "10.1000/xyz"}}
    assert identifier_values(doi) == {"doi:10.1000/xyz"}
    assert identifier_values(ark) == {"ark:10.1000/xyz"}
    assert candidate_key(doi) != candidate_key(ark)


def test_owned_detection_does_not_match_provider_or_source_item_individually():
    profile = build_profile([
        {
            "title": "Possédé",
            "author": "Alice",
            "identifiers": {"provider": "kobo", "source_item_id": "42"},
        }
    ])
    same_provider_other_item = {
        "title": "Autre",
        "author": "Alice",
        "identifiers": {"provider": "kobo", "source_item_id": "43"},
    }
    other_provider_same_item = {
        "title": "Autre 2",
        "author": "Alice",
        "identifiers": {"provider": "paris", "source_item_id": "42"},
    }
    exact = {
        "title": "Autre titre",
        "author": "Bob",
        "identifiers": {"provider": "kobo", "source_item_id": "42"},
    }

    assert not is_already_present(profile, same_provider_other_item)
    assert not is_already_present(profile, other_provider_same_item)
    assert is_already_present(profile, exact)


def test_owned_detection_matches_canonical_isbn_across_10_and_13_forms():
    profile = build_profile([
        {"title": "Possédé", "author": "Alice", "isbn10": "0306406152"}
    ])
    candidate = {
        "title": "Autre titre",
        "author": "Bob",
        "isbn13": "9780306406157",
    }
    assert is_already_present(profile, candidate)



def test_owned_fallback_never_matches_on_title_alone_without_author():
    profile = build_profile([
        {"title": "Titre générique", "author": ""},
    ])
    candidate = {"title": "Titre générique", "author": ""}
    assert not is_already_present(profile, candidate)


def test_owned_fallback_still_matches_exact_title_and_author_when_no_ids_exist():
    profile = build_profile([
        {"title": "Titre précis", "author": "Alice Auteur"},
    ])
    candidate = {"title": " titre précis ", "author": "ALICE AUTEUR"}
    assert is_already_present(profile, candidate)



def test_identifier_punctuation_is_preserved_to_avoid_false_collisions():
    dashed = {"title": "A", "identifiers": {"doi": "ab-c"}}
    compact = {"title": "B", "identifiers": {"doi": "abc"}}
    assert identifier_values(dashed) == {"doi:ab-c"}
    assert identifier_values(compact) == {"doi:abc"}
    assert candidate_key(dashed) != candidate_key(compact)


def test_partial_nested_source_coordinates_cannot_forge_cross_projection_identity():
    source = {
        "title": "No exact source witness",
        "source_provider": "paris", "record_id": "record-one",
        "identifiers": {"provider": "kobo"},
    }
    # A partial nested provider cannot re-label the top-level item.
    assert identifier_values(source) == {"source:paris:record-one"}
    other = {"source_provider": "kobo", "record_id": "record-one"}
    assert not identifier_values(source).intersection(identifier_values(other))


def test_conflicting_complete_legacy_source_pairs_fail_closed():
    row = {
        "source_provider": "paris", "record_id": "record-one",
        "identifiers": {"provider": "kobo", "source_item_id": "record-two"},
    }
    assert identifier_values(row) == set()
    assert candidate_key(row).startswith("ta:")


def test_non_string_source_coordinates_cannot_enter_recommendation_identity():
    row = {
        "title": "Opaque",
        "source_provider": {"token": "private"},
        "record_id": "record-one",
        "identifiers": {"provider": {"secret": "private"},
                        "source_item_id": "record-one"},
    }
    assert identifier_values(row) == set()
    assert "private" not in candidate_key(row)


def test_equal_weight_signals_have_stable_query_budget_under_reordering():
    books = [
        {"title": "Titre " + name, "author": name, "metadata": {"subjects": [theme]}}
        for name, theme in (("Zoé", "voyage"), ("Bob", "histoire"), ("Alice", "science"),
                            ("Denis", "nature"), ("Claire", "culture"))
    ]
    baseline = build_queries(books, max_queries=3)
    assert baseline == ("Alice", "Bob", "Claire")
    assert build_queries(list(reversed(books)), max_queries=3) == baseline


def test_query_labels_keep_fact_precedence_and_stable_observed_spelling():
    first = {"title": "Premier", "author": "Alice Martin", "series": "Archives",
             "metadata": {"authors": ["ALICE MARTIN"], "collection": "ARCHIVES"}}
    second = {"title": "Second", "author": "ALICE MARTIN", "series": "ARCHIVES"}
    expected = build_profile([first, second])
    assert expected.author_labels == {"alice martin": "Alice Martin"}
    assert expected.series_labels == {"archives": "Archives"}
    assert expected.authors == {"alice martin": 2}
    assert expected.series == {"archives": 2}
    assert build_profile([second, first]) == expected
    assert build_queries([first, second]) == build_queries([second, first])
