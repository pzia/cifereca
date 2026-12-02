"""#8564 delegated authorization and exact flow purge routing, synthetic ports."""
import json
from unittest.mock import Mock, patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_delegation as delegation


SHA = "a" * 40


def context():
    policy = {"version": 1, "repository": core.REPO,
              "principal": {"login": "pzia", "id": core.OWNER_ID},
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
        "GITHUB_ACTOR": "pzia", "GITHUB_TRIGGERING_ACTOR": "pzia",
        "GITHUB_ACTOR_ID": str(core.OWNER_ID),
        "BACKLOG_DELEGATED_AUTHORITY": json.dumps(policy),
        "BACKLOG_FLOW_PURGE_ENABLED": "true",
        "BACKLOG_FLOW_REVIEW": json.dumps(review),
    }


@pytest.fixture
def activated(monkeypatch):
    monkeypatch.setattr(delegation, "DELEGATED_REQUESTS_ENABLED", True)
    monkeypatch.setattr(delegation, "DELEGATED_PURGES_ENABLED", True)


def test_runtime_guard_is_closed(monkeypatch):
    monkeypatch.setattr(delegation, "DELEGATED_REQUESTS_ENABLED", False)
    with pytest.raises(core.Refusal, match="not activated"):
        delegation.flow_purge_request(context(), SHA)


def test_exact_delegate_admitted(activated):
    authority, review = delegation.flow_purge_request(context(), SHA)
    assert authority == {"login": "pzia", "id": core.OWNER_ID, "mode": "flow-purge"}
    assert review["number"] == 9000


@pytest.mark.parametrize("key,value", [
    ("GITHUB_ACTOR", "other"), ("GITHUB_ACTOR_ID", "987654"),
    ("GITHUB_TRIGGERING_ACTOR", "other"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_REF", "refs/heads/topic"), ("GITHUB_SHA", "d" * 40),
    ("GITHUB_EVENT_NAME", "issues"), ("GITHUB_REPOSITORY", "other/repo"),
    ("GITHUB_WORKFLOW_REF", "other/workflow"), ("BACKLOG_DELEGATED_AUTHORITY", ""),
    ("BACKLOG_FLOW_PURGE_ENABLED", "false"), ("BACKLOG_UNIT_ENABLED", "true"),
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
    {"login": "other", "id": core.OWNER_ID},
    {"login": "PZIA", "id": 987654},
    {"login": "pzia", "id": 987654},
])
def test_unapproved_principal_cannot_expand_delegation(activated, principal):
    env = context()
    policy = json.loads(env["BACKLOG_DELEGATED_AUTHORITY"])
    policy["principal"] = principal
    env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(policy)
    # Keep the actual actor authenticated as pzia: a request cannot replace
    # the principal in the permanent policy. Actor spoofing is tested separately.
    api, stage = Mock(), Mock()
    with pytest.raises(core.Refusal, match="invalid delegated principal"):
        delegation.run_flow_purge(env, SHA, api=api, stage=stage)
    assert not api.mock_calls and not stage.mock_calls


def test_mode_authority_is_not_transferable(activated):
    with pytest.raises(core.Refusal, match="mode not authorized"):
        delegation.authorize(context(), SHA, "stock-cycle")


@pytest.mark.parametrize("key,value", [
    ("number", 874), ("number", 3205), ("number", 8418),
    ("generation", core.STOCK_CUTOFF), ("main_sha", "invalid"),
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
         patch.object(core, "active_reference_guard") as incoming, \
         patch.object(core, "unit_purge", return_value={"status": "UNIT_PURGED", "number": 9000}) as purge:
        result = delegation.run_flow_purge(env, SHA, api=api, stage=stage)
        guard.assert_called_once_with(api, SHA)
        exclusions.assert_called_once_with(api, stage)
        incoming.assert_called_once_with(api, 9000, reserve=6 * (2 + core.MAX_PAGES))
        purge.assert_called_once_with(api, stage, json.loads(env["BACKLOG_FLOW_REVIEW"]), SHA,
                                      core.STOCK_PROTECTED | {777, 8564})
    assert result["delegated_authority"]["id"] == core.OWNER_ID


def test_dynamic_exclusion_prevents_purge(activated):
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value={9000}), \
         patch.object(core, "unit_purge") as purge:
        with pytest.raises(core.Refusal, match="protected issue"):
            delegation.run_flow_purge(context(), SHA, api=api, stage=stage)
        purge.assert_not_called()


def stock_context():
    env = context()
    policy = json.loads(env["BACKLOG_DELEGATED_AUTHORITY"])
    policy["modes"] = ["stock-cycle", "stock-purge"]
    policy["stock_limits"] = {"max_issues": 1, "categories": ["diffuse"],
                              "cutoff": core.STOCK_CUTOFF}
    env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(policy)
    env["BACKLOG_FLOW_PURGE_ENABLED"] = "false"
    env["BACKLOG_STOCK_ENABLED"] = "true"
    env["BACKLOG_STOCK_POLICY"] = json.dumps({
        "cutoff": core.STOCK_CUTOFF, "category": "diffuse",
        "approvals": [{"number": 1010, "manifest_sha256": "e" * 64, "public_and_inactive": True}],
    })
    return env


@pytest.mark.parametrize("static_gate,runtime_gate", [(False, "true"), (True, "false")])
def test_stock_delegation_retains_static_guard(activated, monkeypatch, static_gate, runtime_gate):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", static_gate)
    env = dict(stock_context(), BACKLOG_STOCK_ENABLED=runtime_gate)
    with pytest.raises(core.Refusal, match="stock switch"):
        delegation.stock_request(env, SHA, "stock-cycle")


def test_stock_delegation_calls_common_campaign(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    env = stock_context()
    with patch.object(core, "main_guard"), patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(core, "unit_cycle", return_value={"status": "STOCK_DONE"}) as cycle:
        result = delegation.run_stock(env, SHA, "stock-cycle", api=api, stage=stage)
        policy = json.loads(env["BACKLOG_STOCK_POLICY"])
        cycle.assert_called_once_with(api, stage, {1010: policy["approvals"][0]}, {8564},
                                      stock=(core.STOCK_CUTOFF, "diffuse", None), current=SHA)
    assert result["status"] == "STOCK_DONE"


@pytest.mark.parametrize("change", ["category", "cohort", "cutoff", "missing_limits"])
def test_stock_limits_refused_before_remote(activated, monkeypatch, change):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    env = stock_context()
    policy = json.loads(env["BACKLOG_STOCK_POLICY"])
    authority = json.loads(env["BACKLOG_DELEGATED_AUTHORITY"])
    if change == "category":
        policy["category"] = "dense"
    elif change == "cohort":
        policy["approvals"].append({"number": 1012, "manifest_sha256": "f" * 64, "public_and_inactive": True})
    elif change == "cutoff":
        authority["stock_limits"]["cutoff"] = "2026-11-01T00:00:00Z"
    else:
        del authority["stock_limits"]
    env["BACKLOG_STOCK_POLICY"] = json.dumps(policy)
    env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(authority)
    api, stage = Mock(), Mock()
    with pytest.raises(core.Refusal):
        delegation.run_stock(env, SHA, "stock-cycle", api=api, stage=stage)
    assert not api.mock_calls and not stage.mock_calls


def comment_event(mode="flow-purge"):
    request = json.loads(context()["BACKLOG_FLOW_REVIEW"]) if mode != "probe" else {}
    user = {"login": "pzia", "id": core.OWNER_ID}
    timestamp = "2026-12-01T08:00:00Z"
    return {"action": "created", "repository": {"full_name": core.REPO},
            "issue": {"number": 8564, "state": "closed"}, "sender": user,
            "comment": {"id": 123456, "user": user, "created_at": timestamp,
                        "updated_at": timestamp,
                        "issue_url": core.API + "/issues/8564",
                        "body": delegation.COMMAND_PREFIX + json.dumps(
                            {"mode": mode, "main_sha": SHA, "request": request})}}


def comment_context(tmp_path, event):
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event), encoding="utf-8")
    return {**context(), "GITHUB_EVENT_NAME": "issue_comment", "GITHUB_EVENT_PATH": str(path)}


def test_comment_ingress_binds_request_and_rereads_exact_comment(tmp_path, activated):
    event = comment_event()
    env = comment_context(tmp_path, event)
    mode, normalized, comment = delegation.comment_request(env, SHA)
    assert mode == "flow-purge"
    assert delegation.flow_purge_request(normalized, SHA)[1] == json.loads(context()["BACKLOG_FLOW_REVIEW"])
    api = Mock()
    api.get.return_value = [event["comment"]]
    delegation.verify_comment(api, comment)
    api.get.assert_called_once_with("/issues/8564/comments?per_page=100&page=1")


@pytest.mark.parametrize("change", ["author", "sender", "edited", "issue", "action", "main", "prefix"])
def test_comment_ingress_refuses_drift(tmp_path, change):
    event = comment_event()
    if change == "author":
        event["comment"]["user"] = {"login": "other", "id": 42}
    elif change == "sender":
        event["sender"] = {"login": "other", "id": 42}
    elif change == "edited":
        event["comment"]["updated_at"] = "2026-12-01T08:01:00Z"
    elif change == "issue":
        event["issue"]["number"] = 874
    elif change == "action":
        event["action"] = "edited"
    elif change == "main":
        event["comment"]["body"] = event["comment"]["body"].replace(SHA, "d" * 40)
    else:
        event["comment"]["body"] = "ordinary comment"
    with pytest.raises(core.Refusal):
        delegation.comment_request(comment_context(tmp_path, event), SHA)


def test_comment_readback_refuses_edit_or_absence():
    comment = comment_event()["comment"]
    api = Mock()
    api.get.return_value = [{**comment, "body": "edited"}]
    with pytest.raises(core.Refusal, match="comment drift"):
        delegation.verify_comment(api, comment)
    api.get.return_value = []
    with pytest.raises(core.Refusal, match="comment missing"):
        delegation.verify_comment(api, comment)


def test_probe_is_read_only_without_activating_delegation(tmp_path, monkeypatch):
    monkeypatch.setattr(delegation, "DELEGATED_REQUESTS_ENABLED", False)
    event = comment_event("probe")
    mode, _, comment = delegation.comment_request(comment_context(tmp_path, event), SHA)
    assert mode == "probe"
    assert delegation.DELEGATED_REQUESTS_ENABLED is False
    api = Mock(spec=core.ReadOnlyAPI)
    api.get.return_value = [event["comment"]]
    with patch.object(core, "main_guard") as guard:
        result = delegation.probe(api, SHA, comment)
    guard.assert_called_once_with(api, SHA)
    assert result["status"] == "DELEGATION_CHANNEL_VERIFIED"
    assert result["destruction_enabled"] is False


def test_flow_purge_authority_coexists_with_stock(activated):
    env = context()
    env.update(BACKLOG_STOCK_ENABLED="true", BACKLOG_STOCK_PURGE_ENABLED="true")
    assert delegation.flow_purge_request(env, SHA)[1]["number"] == 9000


def test_stock_campaign_authority_coexists_with_flow_and_stock_purge(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    env = stock_context()
    env.update(BACKLOG_FLOW_PURGE_ENABLED="true", BACKLOG_STOCK_PURGE_ENABLED="true")
    assert 1010 in delegation.stock_request(env, SHA, "stock-cycle")[1][1]


def test_prior_main_review_is_forwarded_to_common_writer(activated):
    env = context()
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    review["main_sha"] = "d" * 40
    env["BACKLOG_FLOW_REVIEW"] = json.dumps(review)
    assert delegation.flow_purge_request(env, SHA)[1] == review


def test_active_reference_refusal_prevents_flow_purge(activated):
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(core, "active_reference_guard", side_effect=core.Refusal("active incoming reference")), \
         patch.object(core, "unit_purge") as purge:
        with pytest.raises(core.Refusal, match="active incoming reference"):
            delegation.run_flow_purge(context(), SHA, api=api, stage=stage)
        purge.assert_not_called()


@pytest.mark.parametrize("mode", ["flow-purge", "stock-purge"])
@pytest.mark.parametrize("event_name", ["workflow_dispatch", "issue_comment"])
@pytest.mark.parametrize("block", ["static", "authority", "runtime"])
def test_purge_guard_refuses_before_constructing_ports(tmp_path, monkeypatch, mode, event_name, block):
    monkeypatch.setattr(delegation, "DELEGATED_REQUESTS_ENABLED", True)
    monkeypatch.setattr(delegation, "DELEGATED_PURGES_ENABLED", block != "static")
    monkeypatch.setattr(core, "STOCK_PURGE_ENABLED", True)
    env = context()
    policy = json.loads(env["BACKLOG_DELEGATED_AUTHORITY"])
    policy["modes"] = ["flow-purge", "stock-purge"]
    policy["stock_limits"] = {"max_issues": 2, "categories": ["diffuse"],
                              "cutoff": core.STOCK_CUTOFF}
    env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(policy)
    env["BACKLOG_STOCK_PURGE_ENABLED"] = "true"
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    if mode == "stock-purge":
        review.update(number=1010, generation="2026-10-13T03:15:05Z")
    env["BACKLOG_STOCK_REVIEW"] = json.dumps(review)
    selector = mode
    if event_name == "issue_comment":
        payload = comment_event(mode)
        payload["comment"]["body"] = delegation.COMMAND_PREFIX + json.dumps(
            {"mode": mode, "main_sha": SHA, "request": review})
        env.update(comment_context(tmp_path, payload))
        # comment_context supplies defaults; restore the deliberate authority.
        env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(policy)
        env["BACKLOG_STOCK_PURGE_ENABLED"] = "true"
        selector = ""  # workflow_dispatch input is absent on issue_comment
    if block == "authority":
        policy["modes"] = ["stock-cycle"]
        env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(policy)
    if block == "runtime":
        switch = "BACKLOG_FLOW_PURGE_ENABLED" if mode == "flow-purge" else "BACKLOG_STOCK_PURGE_ENABLED"
        env[switch] = "false"
    with patch.dict(delegation.os.environ, env, clear=True), \
         patch.object(delegation.sys, "argv", ["delegation", selector]), \
         patch.object(core, "head", return_value=SHA), \
         patch.object(core, "WriteAPI") as writer, \
         patch.object(core, "ReadOnlyAPI") as reader, \
         patch.object(core, "GitStage") as stage:
        assert delegation.main() == 2
        writer.assert_not_called()
        reader.assert_not_called()
        stage.assert_not_called()


def test_stock_purge_uses_exact_review_and_common_writer(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_PURGE_ENABLED", True)
    env = stock_context()
    review = json.loads(context()["BACKLOG_FLOW_REVIEW"])
    review.update(number=1010, generation="2026-10-13T03:15:05Z")
    env.update(BACKLOG_STOCK_PURGE_ENABLED="true", BACKLOG_STOCK_REVIEW=json.dumps(review))
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value={777}), \
         patch.object(core, "stock_purge", return_value={"status": "UNIT_PURGED", "number": 1010}) as purge:
        result = delegation.run_stock(env, SHA, "stock-purge", api=api, stage=stage)
        purge.assert_called_once_with(api, stage, review, SHA, {777, 8564})
    assert result["status"] == "UNIT_PURGED"
    assert result["delegated_authority"]["mode"] == "stock-purge"



def reviewed_flow_context():
    env = context()
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    evidence = [{"path": "docs/STARTUP.md", "sha256": "e" * 64}]
    review["evidence"] = evidence
    review["reference_review"] = {
        "main_sha": SHA, "reviewed": True, "evidence": evidence,
        "references": [{"number": 1234, "comment_id": 4321, "body_sha256": "f" * 64,
                        "evidence_paths": ["docs/STARTUP.md"]}],
    }
    env["BACKLOG_FLOW_REVIEW"] = json.dumps(review)
    return env


def test_reviewed_flow_routes_exact_guard_then_bound_writer(activated):
    env = reviewed_flow_context()
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    refs = review.pop("reference_review")
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    calls = Mock()
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value={777}), \
         patch.object(core, "active_reference_guard", calls.incoming), \
         patch.object(core, "unit_purge", calls.purge):
        calls.purge.return_value = {"status": "UNIT_PURGED", "number": 9000}
        delegation.run_flow_purge(env, SHA, api=api, stage=stage)
    assert [call[0] for call in calls.mock_calls] == ["incoming", "purge"]
    calls.incoming.assert_called_once_with(api, 9000, reserve=6 * (2 + core.MAX_PAGES),
                                          review=refs, current=SHA)
    calls.purge.assert_called_once_with(api, stage, review, SHA, core.STOCK_PROTECTED | {777, 8564},
                                       reference_review=refs)


@pytest.mark.parametrize("change", ["main", "reviewed", "evidence", "empty", "unknown", "null"])
def test_invalid_reference_binding_refused_before_ports(activated, change):
    env = reviewed_flow_context()
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    refs = review["reference_review"]
    if change == "main":
        refs["main_sha"] = "d" * 40
    elif change == "reviewed":
        refs["reviewed"] = False
    elif change == "evidence":
        refs["evidence"] = []
    elif change == "empty":
        refs["references"] = []
    elif change == "unknown":
        refs["extra"] = True
    else:
        review["reference_review"] = None
    env["BACKLOG_FLOW_REVIEW"] = json.dumps(review)
    api, stage = Mock(), Mock()
    with pytest.raises(core.Refusal):
        delegation.run_flow_purge(env, SHA, api=api, stage=stage)
    assert not api.mock_calls and not stage.mock_calls


@pytest.mark.parametrize("reason", ["active reference evidence drift", "active reference review source drift",
                                    "active reference observation drift", "active incoming reference",
                                    "active reference budget insufficient"])
def test_reviewed_flow_guard_refusal_prevents_writer(activated, reason):
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(core, "active_reference_guard", side_effect=core.Refusal(reason)), \
         patch.object(core, "unit_purge") as purge:
        with pytest.raises(core.Refusal, match=reason):
            delegation.run_flow_purge(reviewed_flow_context(), SHA, api=api, stage=stage)
        purge.assert_not_called()


def test_reference_review_digest_preserves_legacy_and_binds_full_request():
    request = json.loads(reviewed_flow_context()["BACKLOG_FLOW_REVIEW"])
    refs = request["reference_review"]
    base = {k: v for k, v in request.items() if k != "reference_review"}
    assert core.purge_review_digest(base) == core.sha256(core.encode(base))
    digest = core.purge_review_digest(base, refs)
    assert digest == core.sha256(core.encode(request))
    refs["references"][0]["body_sha256"] = "1" * 64
    assert core.purge_review_digest(base, refs) != digest


def test_prior_main_reference_review_revalidates_current_without_rebinding_journal(activated):
    env = reviewed_flow_context()
    review = json.loads(env["BACKLOG_FLOW_REVIEW"])
    review["main_sha"] = review["reference_review"]["main_sha"] = "d" * 40
    env["BACKLOG_FLOW_REVIEW"] = json.dumps(review)
    refs = review.pop("reference_review")
    api, stage = Mock(spec=core.WriteAPI), Mock()
    api.get.return_value = {"full_name": core.REPO, "private": False, "visibility": "public"}
    with patch.object(core, "main_guard"), \
         patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(core, "active_reference_guard") as guard, \
         patch.object(core, "unit_purge", return_value={"status": "UNIT_PURGED", "number": 9000}) as purge:
        delegation.run_flow_purge(env, SHA, api=api, stage=stage)
    guard.assert_called_once_with(api, 9000, reserve=6 * (2 + core.MAX_PAGES),
                                  review={**refs, "main_sha": SHA}, current=SHA)
    purge.assert_called_once_with(api, stage, review, SHA, core.STOCK_PROTECTED | {8564},
                                  reference_review=refs)


def stock_port(available=900):
    port = Mock(spec=core.WriteAPI)
    port.remaining = core.MAX_API_REQUESTS
    port.rate_remaining = available
    port.get.return_value = {"ref": "refs/heads/main", "object": {"sha": SHA}}
    return port


def stock_lot(applied, pending, page=1, done=False, terminal=False, number=1010):
    return {"status": "STOCK_DONE" if terminal else "STOCK_PROGRESS",
            "campaign": "a" * 64, "page": page,
            "next_page": page + int(done), "results": [{
                "number": number, "stage_sha": "b" * 40, "manifest_sha256": "e" * 64,
                "applied": applied, "pending": pending,
                "status": "UNIT_DONE" if done else "UNIT_PARTIAL"}]}


def test_stock_job_revalidates_exact_command_and_stops_at_terminal(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    env, stage, comment = stock_context(), Mock(), comment_event()["comment"]
    ports = [stock_port() for _ in range(3)]
    policy = json.loads(env["BACKLOG_STOCK_POLICY"])
    policy["approvals"].append({"number": 1012, "manifest_sha256": "e" * 64, "public_and_inactive": True})
    env["BACKLOG_STOCK_POLICY"] = json.dumps(policy)
    authority = json.loads(env["BACKLOG_DELEGATED_AUTHORITY"])
    authority["stock_limits"]["max_issues"] = 2
    env["BACKLOG_DELEGATED_AUTHORITY"] = json.dumps(authority)
    receipts = [stock_lot(16, 20), stock_lot(36, 0, done=True),
                stock_lot(16, 0, page=2, done=True, terminal=True, number=1012)]
    with patch.object(core, "WriteAPI", side_effect=ports) as writer, \
         patch.object(core, "main_guard") as guard, \
         patch.object(delegation, "verify_comment") as verify, \
         patch.object(delegation, "run_stock", side_effect=receipts) as run:
        result = delegation.run_stock_campaign(env, SHA, token="synthetic", stage=stage, comment=comment)
    assert result == receipts[-1] and writer.call_count == 3
    for i, port in enumerate(ports):
        assert guard.call_args_list[i].args == (port, SHA)
        assert verify.call_args_list[i].args == (port, comment)
        assert run.call_args_list[i].args == (env, SHA, "stock-cycle")
        assert run.call_args_list[i].kwargs == {"api": port, "stage": stage}


@pytest.mark.parametrize("reason", ["active incoming reference", "main changed", "GitHub request failed; do not retry mutations"])
def test_stock_job_never_retries_refusal(activated, monkeypatch, reason):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    with patch.object(core, "WriteAPI", return_value=stock_port()), \
         patch.object(delegation, "run_stock", side_effect=[stock_lot(16, 20), core.Refusal(reason)]) as run:
        with pytest.raises(core.Refusal, match=reason):
            delegation.run_stock_campaign(stock_context(), SHA, token="synthetic", stage=Mock())
    assert run.call_count == 2


def test_stock_job_lot_limit_and_deadline(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    receipts = [stock_lot(16, 33), stock_lot(32, 17), stock_lot(48, 1)]
    with patch.object(core, "WriteAPI", return_value=stock_port()), \
         patch.object(delegation, "run_stock", side_effect=receipts) as run:
        assert delegation.run_stock_campaign(stock_context(), SHA, token="synthetic", stage=Mock()) == receipts[-1]
    assert run.call_count == delegation.STOCK_JOB_MAX_LOTS == 3
    with patch.object(core, "WriteAPI", return_value=stock_port()), \
         patch.object(delegation.time, "monotonic", side_effect=[0, 721]), \
         patch.object(delegation, "run_stock", return_value=receipts[0]) as run:
        assert delegation.run_stock_campaign(stock_context(), SHA, token="synthetic", stage=Mock()) == receipts[0]
    run.assert_called_once()


def test_stock_job_refuses_stagnation(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    receipt = stock_lot(16, 20)
    with patch.object(core, "WriteAPI", return_value=stock_port()), \
         patch.object(delegation, "run_stock", return_value=receipt) as run:
        with pytest.raises(core.Refusal, match="no verified progress"):
            delegation.run_stock_campaign(stock_context(), SHA, token="synthetic", stage=Mock())
    assert run.call_count == 2


@pytest.mark.parametrize("available", [None, 0, 319])
def test_stock_job_stops_before_mutation_if_rate_quota_insufficient(activated, monkeypatch, available):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    with patch.object(core, "WriteAPI", return_value=stock_port(available)), \
         patch.object(delegation, "run_stock") as run:
        with pytest.raises(core.Refusal, match="rate budget"):
            delegation.run_stock_campaign(stock_context(), SHA, token="synthetic", stage=Mock())
    run.assert_not_called()


def test_stock_job_defers_next_lot_without_losing_receipt(activated, monkeypatch):
    monkeypatch.setattr(core, "STOCK_WRITES_ENABLED", True)
    receipt = stock_lot(16, 20)
    with patch.object(core, "WriteAPI", side_effect=[stock_port(), stock_port(319)]), \
         patch.object(delegation, "run_stock", return_value=receipt) as run:
        result = delegation.run_stock_campaign(stock_context(), SHA, token="synthetic", stage=Mock())
    assert result == {**receipt, "continuation_deferred": "stock rate budget insufficient or unknown"}
    run.assert_called_once()


def test_stock_root_dispatch_reads_immutable_owner_comment(activated):
    env = stock_context()
    env["BACKLOG_STOCK_POLICY"] = ""
    event = comment_event()
    root = event["comment"]
    root["body"] = delegation.ROOT_PREFIX + json.dumps({
        "mode": "stock-cycle", "main_sha": SHA,
        "request": json.loads(stock_context()["BACKLOG_STOCK_POLICY"])})
    env["STOCK_ROOT_COMMENT_ID"] = str(root["id"])
    env["STOCK_ROOT_SHA256"] = core.sha256(root["body"].encode("utf-8"))
    api = Mock()
    api.get.side_effect = [{"number": 8564, "state": "closed"}, [root]]
    with patch.object(core, "main_guard"):
        normalized, comment = delegation.dispatch_root_request(env, SHA, "stock-cycle", api)
    assert comment == root
    assert delegation.stock_request(normalized, SHA, "stock-cycle")[1][1][1010]["number"] == 1010


@pytest.mark.parametrize("change", ["author", "body", "edited", "mode", "main", "prefix"])
def test_stock_root_refuses_invalid_provenance(activated, change):
    env = stock_context()
    request = json.loads(env.pop("BACKLOG_STOCK_POLICY"))
    root = comment_event()["comment"]
    root["body"] = delegation.ROOT_PREFIX + json.dumps({
        "mode": "stock-cycle", "main_sha": SHA, "request": request})
    if change == "mode":
        root["body"] = root["body"].replace("stock-cycle", "stock-purge")
    if change == "main":
        root["body"] = root["body"].replace(SHA, "d" * 40)
    if change == "prefix":
        root["body"] = root["body"].replace(delegation.ROOT_PREFIX, delegation.COMMAND_PREFIX)
    env["STOCK_ROOT_COMMENT_ID"] = str(root["id"])
    env["STOCK_ROOT_SHA256"] = core.sha256(root["body"].encode("utf-8"))
    if change == "author":
        root["user"] = {"login": "other", "id": 42}
    if change == "body":
        root["body"] += " "
    if change == "edited":
        root["updated_at"] = "2026-12-01T08:01:00Z"
    api = Mock()
    api.get.side_effect = [{"number": 8564, "state": "closed"}, [root]]
    with patch.object(core, "main_guard"), pytest.raises(core.Refusal):
        delegation.dispatch_root_request(env, SHA, "stock-cycle", api)


def test_stock_root_known_quota_deferral_is_read_only(activated):
    port = stock_port(100)
    port.rate_reset_at = 3600
    with patch.object(delegation.time, "time", return_value=1000), \
         patch.object(core, "WriteAPI", return_value=port), \
         patch.object(delegation, "run_stock") as run:
        result = delegation.run_stock_campaign(stock_context(), SHA, token="synthetic",
                                               stage=Mock(), rooted=True)
    assert result["status"] == "STOCK_RATE_DEFERRED"
    assert result["rate_reset_at"] == 3600
    run.assert_not_called()


def test_stock_root_unknown_reset_refuses_without_mutation(activated):
    port = stock_port(100)
    port.rate_reset_at = None
    with patch.object(core, "WriteAPI", return_value=port), \
         patch.object(delegation, "run_stock") as run:
        with pytest.raises(core.Refusal, match="rate reset"):
            delegation.run_stock_campaign(stock_context(), SHA, token="synthetic",
                                          stage=Mock(), rooted=True)
    run.assert_not_called()
