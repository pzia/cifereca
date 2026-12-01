"""Bounded extra REST headroom for one named V1 reference review."""
from types import SimpleNamespace
import pytest
from scripts import backlog_compaction as core
from scripts import backlog_flow as flow


def test_review_budget_once_and_no_reset():
    api = SimpleNamespace(remaining=300)
    policy = {8542: ("generation", {}, {})}
    flow.grant_reference_review_budget(policy, core, api)
    assert api.remaining == 360
    api.remaining = 300
    flow.grant_reference_review_budget(policy, core, api)
    assert api.remaining == 300


@pytest.mark.parametrize("policy", [{"standing": {}}, {8542: ("generation", {})}])
def test_normal_budget_unchanged(policy):
    api = SimpleNamespace(remaining=300)
    flow.grant_reference_review_budget(policy, core, api)
    assert api.remaining == 300


def test_review_budget_refuses_multiple_or_used_port():
    api = SimpleNamespace(remaining=300)
    with pytest.raises(core.Refusal, match="one named generation"):
        flow.grant_reference_review_budget({8542: ("g", {}, {}), 8549: ("g", {})}, core, api)
    api.remaining = 299
    with pytest.raises(core.Refusal, match="fresh API budget"):
        flow.grant_reference_review_budget({8542: ("g", {}, {})}, core, api)
    assert api.remaining == 299
