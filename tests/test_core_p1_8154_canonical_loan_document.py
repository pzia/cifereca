"""#8154: canonical documentary association is independent of loan receipts."""
from copy import deepcopy

import pytest

from cifereca.core.loan_cover_fallback import (
    canonical_loan_document_matches, canonical_loan_document_proof, loan_local_cover,
)
from tests.test_core_p1_4979_exact_loan_cover import loan, local_row


def canonical_row(current, *, tier="embedded"):
    row = local_row(current, tier=tier)
    row["key"] = "artifact:exact"
    if tier != "embedded":
        url = "https://public.example.org/cover.jpg"
        row["thumbnail_url"] = url
        row["metadata"]["cover_resolution"]["url"] = url
    coordinates = (
        current.identity_id, current.source_provider, current.source_credential,
        current.source_account_id, current.record_id, "loan",
    )
    proof = canonical_loan_document_proof(coordinates, row)
    assert proof is not None
    row["_exact_loan_cover_proofs"] = [proof]
    return row


def test_canonical_edition_survives_loan_renewal_without_transaction_proof():
    current = loan()
    row = canonical_row(current)
    renewed = loan(identifier="renewed-loan")
    original = deepcopy(row)
    assert canonical_loan_document_matches(renewed, row)
    assert loan_local_cover(renewed, (row,)).tier == "embedded"
    assert row == original


@pytest.mark.parametrize("changes", [
    {"identity": "bob"}, {"credential": "other-card"},
    {"account": "other-borrower"}, {"account": None}, {"record": "other-edition"},
])
def test_canonical_document_rejects_other_borrowers_and_editions(changes):
    row = canonical_row(loan())
    current = loan(**changes)
    assert not canonical_loan_document_matches(current, row)
    assert loan_local_cover(current, (row,)).status == "missing"


@pytest.mark.parametrize("field,value", [
    ("placement_id", "other-placement"), ("artifact_id", "other-artifact"),
    ("key", "other-key"), ("local", False), ("_library_view_owner", "bob"),
])
def test_canonical_document_rejects_rebound_or_foreign_rows(field, value):
    current = loan()
    row = canonical_row(current)
    row[field] = value
    assert not canonical_loan_document_matches(current, row)
    assert loan_local_cover(current, (row,)).status == "missing"


@pytest.mark.parametrize("tier", ["origin", "catalog"])
def test_canonical_document_alone_does_not_authorize_merged_remote_url(tier):
    current = loan()
    row = canonical_row(current, tier=tier)
    assert canonical_loan_document_matches(current, row)
    assert loan_local_cover(current, (row,)).status == "missing"


def test_canonical_document_is_independent_of_cached_thumbnail():
    current = loan()
    row = canonical_row(current)
    row["thumbnail_url"] = None
    row["metadata"] = {}
    assert canonical_loan_document_matches(current, row)
    assert loan_local_cover(current, (row,)).status == "missing"
