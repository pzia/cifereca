"""#8564 delegated authorization and exact flow purge routing, synthetic ports."""
import json
from unittest.mock import Mock, patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_delegation as delegation


SHA = "a" * 40


def context():
    policy = {"version": 1, "repository": core.REPO,
              "principal": {"login": "backlog-delegate", "id": 987654},
              "modes": ["flow-purge"]}
    review = {"action": "purge", "number": 9000,
              "generation": "2026-12-01T01:00:00Z",
              "stage_sha": "b" * 40, "manifest_sha256": "c" * 64,
              "main_sha": SHA, "reviewed": True, "reason": "No new knowledge after review",
              "evidence": []}
    return {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA,
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
        "GITHUB_ACTOR": "backlog-delegate", "GITHUB_TRIGGERING_ACTOR": "backlog-delegate",
        "GITHUB_ACTOR_ID": "987654",
        "BACKLOG_DELEGATED_AUTHORITY": json.dumps(policy),
        "BACKLOG_FLOW_PURGE_ENABLED": "true",
        "BACKLOG_FLOW_REVIEW": json.dumps(review),
    }


@pytest.fixture
def activated(monkeypatch):
    monkeypatch.setattr(delegation, "DELEGATED_REQUESTS_ENABLED", True)


def test_runtime_guard_is_closed():
    assert delegation.DELEGATED_REQUESTS_ENABLED is False
    with pytest.raises(core.Refusal, match="not activated"):
        delegation.flow_purge_request(context(), SHA)


def test_exact_delegate_admitted(activated):
    authority, review = delegation.flow_purge_request(context(), SHA)
    assert authority == {"login": "backlog-delegate", "id": 987654, "mode": "flow-purge"}
    assert review["number"] == 9000


@pytest.mark.parametrize("key,value", [
    ("GITHUB_ACTOR", "pzia"), ("GITHUB_ACTOR_ID", str(core.OWNER_ID)),
    ("GITHUB_TRIGGERING_ACTOR", "pzia"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_REF", "refs/heads/topic"), ("GITHUB_SHA", "d" * 40),
    ("GITHUB_EVENT_NAME", "issues"), ("GITHUB_REPOSITORY", "other/repo"),
    ("GITHUB_WORKFLOW_REF", "other/workflow"), ("BACKLOG_DELEGATED_AUTHORITY", ""),
    ("BACKLOG_FLOW_PURGE_ENABLED", "false"), ("BACKLOG_STOCK_ENABLED", "true"),
    ("BACKLOG_STOCK_PURGE_ENABLED", "true"), ("BACKLOG_UNIT_ENABLED", "true"),
    ("BACKLOG_LEGACY_3205_ENABLED", "true"),
])
def test_context_refusals_precede_remote_access(activated, key, value):
    env = context()
    env[key] = value
    api, stage = Mock(), Mock()
    with pytest.raises(core.Refusal):
        delegation.run_flow_purge(env, SHA, api=api, stage=stage)
    assert not api.mock_calls and not stage.mock_calls


@pytest.mark.parametrize("principal", [
    {"login": "pzia", "id": core.OWNER_ID},
    {"login": "PZIA", "id": 987654},
    {"login": "backlog-delegate", "id": core.OWNER_ID},
])
def test_owner_identity_cannot_be_designated_delegate(activated, principal):
    env = context()
    policy = json.loads(env["BACKLOG_DELEGATED_AUTHORITY"])
    policy["principal"] = principal
    env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(policy)
    env.update(GITHUB_ACTOR=principal["login"], GITHUB_TRIGGERING_ACTOR=principal["login"],
               GITHUB_ACTOR_ID=str(principal["id"]))
    with pytest.raises(core.Refusal, match="owner is not"):
        delegation.flow_purge_request(env, SHA)


def test_mode_authority_is_not_transferable(activated):
    with pytest.raises(core.Refusal, match="mode not authorized"):
        delegation.authorize(context(), SHA, "stock-cycle")


@pytest.mark.parametrize("key,value", [
    ("number", 874), ("number", 3205), ("number", 8418),
    ("generation", core.STOCK_CUTOFF), ("main_sha", "d" * 40),
    ("reviewed", False), ("action", "restore"),
])
def test_review_envelope_refused_before_remote_access(activated, key, value):
    env = context()
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    review[key] = value
    env["BACKLOG_FLOW_REVIEW"] = json.dumps(review)
    api, stage = Mock(), Mock()
    with pytest.raises(core.Refusal):
        delegation.run_flow_purge(env, SHA, api=api, stage=stage)
    assert not api.mock_calls and not stage.mock_calls


def test_reuses_writer_after_protected_inventory(activated):
    env = context()
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard") as guard, \
         patch.object(core, "stock_exclusions", return_value={777}) as exclusions, \
         patch.object(core, "unit_purge", return_value={"status": "UNIT_PURGED", "number": 9000}) as purge:
        result = delegation.run_flow_purge(env, SHA, api=api, stage=stage)
        guard.assert_called_once_with(api, SHA)
        exclusions.assert_called_once_with(api, stage)
        purge.assert_called_once_with(api, stage, json.loads(env["BACKLOG_FLOW_REVIEW"]), SHA,
                                      core.STOCK_PROTECTED | {777})
    assert result["delegated_authority"]["id"] == 987654


def test_dynamic_exclusion_prevents_purge(activated):
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value={9000}), \
         patch.object(core, "unit_purge") as purge:
        with pytest.raises(core.Refusal, match="protected issue"):
            delegation.run_flow_purge(context(), SHA, api=api, stage=stage)
        purge.assert_not_called()
