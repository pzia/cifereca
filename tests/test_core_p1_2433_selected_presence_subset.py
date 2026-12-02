"""#2433: selected-offer preflight only hashes its exact candidate subset."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from cifereca.core.canonical_selected_offers import (
    _selected_preflight_candidates, _selected_presence_snapshot,
)
from cifereca.core.source_convergence import SourceKey
from cifereca.plugin_api.provider_rights_observation import ProviderRightsScope


@pytest.fixture
def rows():
    return (
        NS(provider_attested=True, delivery="unknown", edition_id="a", right_id="a", kind="purchase"),
        NS(provider_attested=True, delivery="available", edition_id="b", right_id="b", kind="purchase"),
        NS(provider_attested=False, delivery="unknown", edition_id="c", right_id="c", kind="purchase"),
        NS(provider_attested=True, delivery="unknown", edition_id="d", right_id="d", kind="purchase"),
    )


@pytest.mark.parametrize("consent,indices", [
    (None, (0, 3)), ("empty", ()), ("first", (0,)), ("available", ()),
])
def test_preflight_candidate_scope_and_order(rows, consent, indices):
    scope = ProviderRightsScope(identity_id="identity", provider_id="test",
                                credential_id="card", account_id="reader")
    snapshot = NS(scope=scope, branch="test", rights=rows)
    if consent is not None:
        selected = {"first": rows[:1], "available": rows[1:2], "empty": ()}[consent]
        consent = frozenset(SourceKey(scope, row.edition_id, row.right_id,
                                     row.kind, "test") for row in selected)
    candidates = _selected_preflight_candidates(snapshot, consent)
    assert tuple(i for i, _, _ in candidates) == indices
    assert all(row is rows[i] and key.right_id == row.right_id
               for i, row, key in candidates)


def test_partial_preflight_projection_keeps_full_A_unchanged():
    from tests.test_core_p0_3171_atomic_publication_v14 import new_source
    _, snapshot = new_source("default", provider="test", credential="card",
                             account="reader", branch="test", edition="edition", right="right", kind="loan")
    first = snapshot.rights[0]
    second = replace(first, edition_id="another-edition", right_id="another-right")
    full = replace(snapshot, rights=(first, second))
    key = SourceKey(full.scope, first.edition_id, first.right_id, first.kind, full.branch)
    narrow = _selected_presence_snapshot(full, [(0, first, key)])
    assert narrow.scope == full.scope and narrow.branch == full.branch
    assert narrow.rights == (first,) and full.rights == (first, second)
    assert narrow.status == narrow.coverage == "partial"
    assert narrow.pagination_complete is False
    second_key = SourceKey(full.scope, second.edition_id, second.right_id, second.kind, full.branch)
    assert _selected_presence_snapshot(full, [(0, first, key), (1, second, second_key)]) is full
