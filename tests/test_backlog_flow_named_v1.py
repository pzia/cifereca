"""Offline named V1 host: no GitHub, no general FLUX, no cursor or purge."""
from unittest.mock import Mock, patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_flow as flow

MAIN = "a" * 40


@pytest.fixture(autouse=True)
def historical_v1_gates(monkeypatch):
    monkeypatch.setattr(flow, "FLOW_CURSOR_WRITES_ENABLED", False)
    monkeypatch.setattr(flow, "FLOW_COMPACTION_ENABLED", False)


def envelope():
    return {"version": 1, "repository": core.REPO, "cutoff": flow.CUTOFF,
            "approvals": [{"number": 8542, "generation": flow.NAMED_V1_GENERATION,
                           "manifest_sha256": flow.NAMED_V1_MANIFEST_SHA256,
                           "public_and_inactive": True,
                           "reference_review": {"main_sha": MAIN, "reviewed": True}}]}


def context(policy=None):
    return {"BACKLOG_FLOW_V1_8542_ENABLED": "true",
            "BACKLOG_FLOW_V1_MODE": "flow-v1-8542",
            "BACKLOG_FLOW_V1_REVIEW": core.encode(policy if policy is not None else envelope()).decode(),
            "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
            "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SHA": MAIN, "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
            "GITHUB_ACTOR": "pzia", "GITHUB_TRIGGERING_ACTOR": "pzia",
            "GITHUB_ACTOR_ID": str(core.OWNER_ID)}


@pytest.mark.parametrize("key,value", [
    ("BACKLOG_FLOW_V1_8542_ENABLED", ""),
    ("GITHUB_EVENT_NAME", "schedule"),
    ("GITHUB_EVENT_NAME", "issues"),
    ("GITHUB_EVENT_NAME", "issue_comment"),
    ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_ACTOR", "other"),
    ("GITHUB_TRIGGERING_ACTOR", "other"),
    ("GITHUB_ACTOR_ID", "1"),
    ("GITHUB_SHA", "b" * 40),
    ("GITHUB_REF", "refs/heads/other"),
    ("GITHUB_WORKFLOW_REF", "other"),
    ("GITHUB_REPOSITORY", "other/repo"),
    ("BACKLOG_FLOW_V1_MODE", "flow-cycle"),
    *((key, "true") for key in flow.NAMED_V1_CONFLICTS),
])
def test_bad_context_denied(key, value):
    env = context()
    env[key] = value
    with pytest.raises(core.Refusal):
        flow.named_v1_policy(env, MAIN, core)


@pytest.mark.parametrize("kind", ["number", "generation", "manifest", "unreviewed",
                                  "main", "additional", "unapproved", "no_review"])
def test_scope_and_exact_review_denied(kind):
    policy = envelope()
    row = policy["approvals"][0]
    if kind == "number":
        row["number"] = 8549
    elif kind == "generation":
        row["generation"] = "2026-12-01T14:19:16Z"
    elif kind == "manifest":
        row["manifest_sha256"] = "b" * 64
    elif kind == "unreviewed":
        row["reference_review"]["reviewed"] = False
    elif kind == "main":
        row["reference_review"]["main_sha"] = "b" * 40
    elif kind == "additional":
        policy["approvals"].append({**row, "number": 8549})
    elif kind == "unapproved":
        row["public_and_inactive"] = False
    elif kind == "no_review":
        del row["reference_review"]
    with pytest.raises(core.Refusal):
        flow.named_v1_policy(context(policy), MAIN, core)


@pytest.mark.parametrize("status", ["UNIT_PARTIAL", "UNIT_DONE"])
def test_direct_common_writer_only(status):
    api = Mock(spec=core.WriteAPI)
    api.remaining = 300
    stage = Mock()
    with patch.object(core, "main_guard") as main, \
         patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(flow, "require_public_repository") as public, \
         patch.object(core, "active_reference_guard") as guard, \
         patch.object(flow, "apply_candidate", return_value={"status": status, "number": 8542}) as writer, \
         patch.object(flow, "load_cursor") as cursor:
        result = flow.run_named_v1(context(), MAIN, engine=core, api=api, stage=stage)
        assert result["status"] == status and result["cursor_written"] is False
        assert api.remaining == 360
        main.assert_called_once_with(api, MAIN)
        public.assert_called_once_with(api, core)
        guard.assert_called_once_with(api, 8542, reserve=198,
                                      review=envelope()["approvals"][0]["reference_review"], current=MAIN)
        assert writer.call_args.args == (8542,)
        cursor.assert_not_called()


@pytest.mark.parametrize("kind", ["protected", "drift"])
def test_stop_before_writer(kind):
    api = Mock(spec=core.WriteAPI)
    api.remaining = 300
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value={8542} if kind == "protected" else set()), \
         patch.object(flow, "require_public_repository"), \
         patch.object(core, "active_reference_guard", side_effect=core.Refusal("active incoming reference")), \
         patch.object(flow, "apply_candidate") as writer:
        with pytest.raises(core.Refusal):
            flow.run_named_v1(context(), MAIN, engine=core, api=api, stage=Mock())
        writer.assert_not_called()
