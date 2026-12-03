"""#4325: documentary cards preserve independent business occurrences."""
from cifereca.gui.consultation_document_groups import documentary_cards, group_occurrences


def test_exact_cohort_one_card_independent_occurrences():
    a = {"identity_id": "a", "key": "a", "placement_id": "pa", "possessions": [{"id": "ra"}]}
    b = {"identity_id": "b", "key": "b", "placement_id": "pb", "possessions": [{"id": "rb"}]}
    rows = group_occurrences([(a, ("exact", 1)), (b, ("exact", 1))])
    card, = documentary_cards(rows)
    assert card == tuple(rows)
    assert card[0]["placement_id"] != card[1]["placement_id"]
    assert card[0]["possessions"] != card[1]["possessions"]
    assert "_consultation_document_group_token" not in a


def test_ambiguous_and_filtered_rows_remain_independent():
    a = {"identity_id": "a", "title": "Same", "isbn": "same"}
    b = {"identity_id": "b", "title": "Same", "isbn": "same"}
    assert len(documentary_cards(group_occurrences([(a, None), (b, None)]))) == 2
    rows = group_occurrences([(a, "exact"), (b, "exact")])
    assert documentary_cards(rows[:1]) == ((rows[0],),)


def test_snapshot_tokens_do_not_join_aba():
    entries = [({"identity_id": "a"}, "exact"), ({"identity_id": "b"}, "exact")]
    first = group_occurrences(entries)
    second = group_occurrences(entries)
    assert len(documentary_cards([first[0], second[1]])) == 2
    assert len(documentary_cards(group_occurrences([(first[0], None), (first[1], None)]))) == 2


def test_large_projection_preserves_every_occurrence():
    entries = [({"identity_id": str(i % 2), "key": str(i)}, i // 2) for i in range(20000)]
    cards = documentary_cards(group_occurrences(entries))
    assert len(cards) == 10000
    assert sum(map(len, cards)) == 20000
