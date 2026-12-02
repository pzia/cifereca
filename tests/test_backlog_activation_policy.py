"""Permanent V2 / STOCK cycle admission; no live GitHub ports."""
import pytest
from scripts import backlog_compaction as core
from scripts import backlog_flow as flow
from scripts import backlog_delegation as delegation


def policy(**changes):
    p = {"version": 2, "repository": core.REPO, "cutoff": flow.CUTOFF,
         "scope": "owner-public-quiescent", "public_and_inactive": True,
         "quiet_hours": 24, "allowed_labels": ["P1", "P2", "P3"]}
    p.update(changes)
    return {"BACKLOG_FLOW_COMPACTION_ENABLED": "true",
            "BACKLOG_FLOW_APPROVALS": core.encode(p).decode()}


def test_nominal_v2_p1_only_with_explicit_policy():
    assert flow.nominal_policy(policy(), core)["standing"]["allowed_labels"] == ["P1", "P2", "P3"]
    with pytest.raises(core.Refusal):
        flow.nominal_policy(policy(allowed_labels=["P1", "PU"]), core)
    with pytest.raises(core.Refusal):
        flow.nominal_policy(dict(policy(), BACKLOG_FLOW_COMPACTION_ENABLED="false"), core)


def test_nominal_rejects_v1_exception(monkeypatch):
    monkeypatch.setattr(flow, "flow_policy", lambda *_: {8542: ()})
    with pytest.raises(core.Refusal, match="nominal V2"):
        flow.nominal_policy({}, core)


@pytest.mark.parametrize("mode", ["flow-purge", "stock-purge"])
def test_delegated_purge_stays_closed_without_static_gate(mode, monkeypatch):
    monkeypatch.setattr(delegation, "DELEGATED_PURGES_ENABLED", False)
    with pytest.raises(core.Refusal, match="delegated purges not activated"):
        delegation.authorize({}, "a" * 40, mode)


def test_purge_static_gates_enabled_without_unfreezing_legacy():
    assert delegation.DELEGATED_PURGES_ENABLED is True
    assert core.STOCK_PURGE_ENABLED is True
    assert core.UNIT_WRITES_ENABLED is False
    assert core.LEGACY_3205_PURGE_ENABLED is False
