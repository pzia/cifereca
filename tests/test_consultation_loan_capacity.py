from dataclasses import replace

import pytest

from cifereca.core.consultation_loan_capacity import (
    DigitalCapacityObservation as Observation, aggregate_digital_capacity as aggregate,
)


def row(owner="a", credential="c", borrower="", ceiling=4, keys=None, provider="paris"):
    return Observation(owner, provider, credential, borrower, ceiling, keys)


def reduce(*rows, members=frozenset({"a", "b"}), unavailable=frozenset()):
    return aggregate(members=members, observations=rows, unavailable_profiles=unavailable)


def test_exact_shared_account_and_loan_union():
    first = row(keys=frozenset({("dilicom", "one", "r"), ("dilicom", "two", "r")}))
    second = replace(first, owner="b", positive_keys=frozenset({("dilicom", "two", "r"), ("other", "two", "r")}))
    result = reduce(first, first, second)
    assert len(result.accounts) == 1
    assert result.accounts[0].owners == {"a", "b"}
    assert (result.personal_ceiling, result.observed_loans) == (4, 3)
    assert result.coverage == "partial"
    assert result.attested_remaining is result.theoretical_remaining is None


def test_independent_credentials_and_borrowers_and_zero_limit():
    keys = frozenset({("digital", "one", None)})
    result = reduce(row(ceiling=0, keys=keys), row(borrower="linked", ceiling=99, keys=keys),
                    row(owner="b", credential="d", keys=keys))
    assert len(result.accounts) == 3
    assert (result.personal_ceiling, result.observed_loans) == (103, 3)
    assert result.ceiling_accounts == result.observation_accounts == 3
    zero = reduce(row(ceiling=0))
    assert zero.personal_ceiling == 0 and zero.observed_loans is None


def test_ambiguous_connection_excluded_once_and_conflict_unknown():
    uncertain = row(owner="b", borrower=None, ceiling=None, provider="PARIS")
    result = reduce(row(keys=frozenset({("backend", "one", None)})), uncertain, uncertain,
                    row(credential="other"), row(owner="b", credential="other", ceiling=99))
    assert result.unresolved_connections == 1
    assert len(result.accounts) == 1 and result.accounts[0].personal_ceiling is None
    assert result.personal_ceiling is result.observed_loans is None


def test_empty_and_unavailable_are_not_zero():
    result = reduce(members=frozenset())
    assert not result.members and not result.accounts
    assert result.personal_ceiling is result.observed_loans is None
    result = reduce(row(keys=frozenset()), unavailable=frozenset({"b"}))
    assert result.unavailable_profiles == {"b"}
    assert result.observed_loans is None and result.coverage == "unknown"


def test_scope_and_malformed_facts_fail_closed():
    with pytest.raises(ValueError):
        reduce(row(owner="foreign"))
    with pytest.raises(ValueError):
        reduce(row(), unavailable=frozenset({"a"}))
    with pytest.raises(ValueError):
        row(ceiling=True)
    forged = row()
    object.__setattr__(forged, "credential", [])
    with pytest.raises(ValueError):
        reduce(forged)
