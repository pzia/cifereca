"""Nightly orchestration, all ports synthetic; no live corpus writes."""
import datetime as dt
from unittest.mock import Mock

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_delegation as delegation
from scripts import backlog_nightly as nightly
from scripts import backlog_nightly_admission as admission
from scripts import backlog_flow as flow

SHA = "a" * 40
WINTER = dt.datetime(2026, 12, 4, 2, 24, tzinfo=dt.timezone.utc)
SUMMER = dt.datetime(2026, 7, 4, 1, 24, tzinfo=dt.timezone.utc)


def env():
    standing = {"version": 2, "repository": core.REPO, "cutoff": flow.CUTOFF,
                "scope": "owner-public-quiescent", "public_and_inactive": True,
                "quiet_hours": 24, "allowed_labels": ["P2"]}
    authority = {"version": 1, "repository": core.REPO,
                 "principal": {"login": "pzia", "id": core.OWNER_ID},
                 "modes": ["stock-cycle", "stock-purge", "flow-purge"],
                 "stock_limits": {"max_issues": 20, "categories": ["diffuse"],
                                  "cutoff": core.STOCK_CUTOFF}}
    return {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
            "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA,
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "schedule",
            "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
            "GITHUB_ACTOR": "scheduler", "GITHUB_TRIGGERING_ACTOR": "scheduler",
            nightly.SWITCH: "true", nightly.MODE: "queue", "BACKLOG_FLOW_CURSOR_ENABLED": "true",
            "BACKLOG_FLOW_COMPACTION_ENABLED": "true",
            "BACKLOG_FLOW_APPROVALS": core.encode(standing).decode(),
            "BACKLOG_DELEGATED_AUTHORITY": core.encode(authority).decode(),
            "BACKLOG_STOCK_ENABLED": "true", "BACKLOG_STOCK_PURGE_ENABLED": "true",
            "BACKLOG_FLOW_PURGE_ENABLED": "true"}


def cycle():
    return {"mode": "stock-cycle", "main_sha": SHA,
            "request": {"cutoff": core.STOCK_CUTOFF, "category": "diffuse",
                        "approvals": [{"number": 1234, "manifest_sha256": "b" * 64,
                                       "public_and_inactive": True}]}}


def purge(n=1234):
    return {"mode": "stock-purge", "main_sha": SHA,
            "request": {"action": "purge", "number": n,
                        "generation": "2026-11-20T00:00:00Z",
                        "stage_sha": "c" * 40, "manifest_sha256": "b" * 64,
                        "main_sha": SHA, "reviewed": True, "reason": "Revue exacte",
                        "evidence": []}}


def plan(commands=None, *, id=9876, previous=None, main=SHA):
    value = {"main_sha": main, "predecessor": previous,
             "commands": [cycle(), purge()] if commands is None else commands}
    return {"id": id, "body": nightly.PREFIX + core.encode(value).decode(),
            "issue_url": core.API + "/issues/8564", "author_association": "OWNER",
            "user": {"login": "pzia", "id": core.OWNER_ID},
            "created_at": "2026-12-03T00:00:00Z", "updated_at": "2026-12-03T00:00:00Z"}


@pytest.mark.parametrize("now", [WINTER, SUMMER,
    dt.datetime(2026, 3, 29, 1, 0, tzinfo=dt.timezone.utc),
    dt.datetime(2026, 10, 25, 2, 0, tzinfo=dt.timezone.utc)])
def test_paris_window_including_dst(now):
    assert nightly.in_window(now)


@pytest.mark.parametrize("now", [WINTER - dt.timedelta(hours=1),
    SUMMER - dt.timedelta(hours=1), WINTER + dt.timedelta(hours=3),
    dt.datetime(2026, 10, 25, 1, 24, tzinfo=dt.timezone.utc)])
def test_outside_window(now):
    assert not nightly.in_window(now)


@pytest.mark.parametrize("key,value", [(nightly.SWITCH, "false"),
    ("GITHUB_EVENT_NAME", "workflow_dispatch"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_SHA", "d" * 40), ("GITHUB_REPOSITORY", "other/repo"),
    ("GITHUB_WORKFLOW_REF", "other/workflow"), ("GITHUB_REF", "refs/heads/topic"),
    ("BACKLOG_UNIT_ENABLED", "true"), ("BACKLOG_LEGACY_3205_ENABLED", "true"),
    ("BACKLOG_FLOW_V1_8542_ENABLED", "true")])
def test_context_fail_closed(key, value):
    with pytest.raises(core.Refusal):
        nightly.context(dict(env(), **{key: value}), SHA)


@pytest.mark.parametrize("patch", [{"author_association": "MEMBER"},
    {"user": {"login": "pzia", "id": 7}},
    {"updated_at": "2026-12-03T01:00:00Z"},
    {"issue_url": core.API + "/issues/123"}])
def test_plan_provenance(patch):
    with pytest.raises(core.Refusal):
        nightly.parse_plan(dict(plan(), **patch))


@pytest.mark.parametrize("commands", [[purge(), cycle()], [cycle(), cycle()],
    [purge(), purge()], [], [purge(n) for n in range(1000, 1021)]])
def test_plan_order_and_limits(commands):
    with pytest.raises(core.Refusal):
        nightly.parse_plan(plan(commands))


def test_scheduled_authority_is_distinct_and_exact(monkeypatch):
    monkeypatch.setattr(nightly, "in_window", lambda _: True)
    comment = plan()
    command = cycle()
    _, normalized = delegation.normalize_command(env(), SHA,
        delegation.ROOT_PREFIX + core.encode(command).decode(), delegation.ROOT_PREFIX)
    with pytest.raises(core.Refusal, match="invalid delegated workflow context"):
        delegation.stock_request(normalized, SHA, "stock-cycle")
    authority, (_, approvals) = delegation.stock_request(normalized, SHA, "stock-cycle",
                                                          scheduled=(comment, 0))
    assert authority["id"] == core.OWNER_ID and set(approvals) == {1234}
    with pytest.raises(core.Refusal, match="binding drift"):
        delegation.stock_request(normalized, SHA, "stock-cycle", scheduled=(comment, 1))
    with pytest.raises(core.Refusal, match="binding drift"):
        delegation.stock_request(dict(normalized, BACKLOG_STOCK_POLICY="{}"), SHA,
                                 "stock-cycle", scheduled=(comment, 0))
    with pytest.raises(core.Refusal, match="stock switch"):
        delegation.stock_request(dict(normalized, BACKLOG_STOCK_ENABLED="false"), SHA,
                                 "stock-cycle", scheduled=(comment, 0))
    monkeypatch.setattr(nightly, "in_window", lambda _: False)
    with pytest.raises(core.Refusal, match="outside nightly"):
        delegation.stock_request(normalized, SHA, "stock-cycle", scheduled=(comment, 0))


class Stage:
    def __init__(self):
        self.revision = None
        self.raw = None
        self.writes = []
    def remote_head(self, key):
        if key == admission.KEY:
            return None
        assert key == nightly.CURSOR
        return self.revision
    def read_remote(self, key, revision):
        assert key == nightly.CURSOR and revision == self.revision
        return self.raw
    def replace_nightly_cursor(self, previous, raw):
        assert previous == self.revision
        self.writes.append(nightly.decode_state(raw))
        self.raw = raw
        self.revision = "%040x" % len(self.writes)
        return self.revision


def selected(comment):
    value, digest = nightly.parse_plan(comment)
    return comment, value, digest


def test_adopt_exact_predecessor_and_running_refusal():
    stage = Stage()
    initial = selected(plan())
    revision, state = nightly.adopt(stage, initial, SHA)
    assert state["index"] == 0 and state["phase"] == "ready"
    assert nightly.adopt(stage, initial, SHA) == (revision, state)
    with pytest.raises(core.Refusal, match="unfinished queue"):
        nightly.adopt(stage, selected(plan(id=9877, previous=revision)), SHA)
    revision = nightly.save(stage, revision, dict(state, phase="running", attempts=1))
    assert nightly.adopt(stage, initial, SHA)[1]["phase"] == "running"
    with pytest.raises(core.Refusal, match="predecessor"):
        nightly.adopt(stage, selected(plan(id=9877)), SHA)
    new_rev, new = nightly.adopt(stage, selected(plan(id=9877, previous=revision)), SHA)
    assert new["plan_id"] == 9877 and new_rev != revision
    assert nightly.adopt(stage, initial, "d" * 40)[1] is None


def ports(monkeypatch, comment=None, available=1000):
    read = Mock(remaining=300, rate_remaining=available, rate_reset_at=0)
    writer = Mock(remaining=300, rate_remaining=available, rate_reset_at=0)
    monkeypatch.setattr(core, "ReadOnlyAPI", Mock(return_value=read))
    monkeypatch.setattr(core, "WriteAPI", Mock(return_value=writer))
    monkeypatch.setattr(core, "main_guard", Mock())
    monkeypatch.setattr(delegation, "public_repository", Mock())
    monkeypatch.setattr(delegation, "verify_comment", Mock())
    monkeypatch.setattr(nightly, "latest_plan", Mock(return_value=selected(comment or plan())))
    order = []
    def run_flow(*args, **kwargs):
        order.append("flow")
        return {"status": "FLOW_CURSOR_PROPOSAL", "results": []}
    monkeypatch.setattr(flow, "run_flow", run_flow)
    monkeypatch.setattr(nightly, "in_window", lambda _: True)
    return order


def test_serialized_queue_native_receipts_and_terminal_no_replay(monkeypatch):
    order = ports(monkeypatch)
    def stock(*args, **kwargs):
        mode = args[2]
        order.append(mode)
        if mode == "stock-cycle":
            policy = cycle()["request"]
            campaign = core.sha256(core.encode({"cutoff": policy["cutoff"],
                "category": policy["category"], "predecessor": None, "approvals": policy["approvals"]}))
            return {"status": "STOCK_DONE", "campaign": campaign, "next_page": 2}
        return {"status": "UNIT_PURGED", "number": 1234, "physical_erasure_proven": False}
    monkeypatch.setattr(delegation, "run_stock", stock)
    stage = Stage()
    nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert order == ["flow", "stock-cycle", "stock-purge"]
    assert stage.writes[-1]["phase"] == "done"
    assert [s["phase"] for s in stage.writes] == ["ready", "running", "ready", "running", "done"]
    nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert order == ["flow", "stock-cycle", "stock-purge", "flow"]


def test_bounded_inventory_deferrals_then_stop(monkeypatch):
    ports(monkeypatch)
    writer = Mock(side_effect=core.Refusal("active reference pagination drift"))
    monkeypatch.setattr(delegation, "run_stock", writer)
    stage = Stage()
    for _ in range(4):
        nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert writer.call_count == nightly.MAX_ATTEMPTS
    assert stage.writes[-1]["phase"] == "blocked"


def test_uncertain_mutation_is_not_retried(monkeypatch):
    ports(monkeypatch)
    writer = Mock(side_effect=core.Refusal("GitHub request failed; do not retry mutations"))
    monkeypatch.setattr(delegation, "run_stock", writer)
    stage = Stage()
    for _ in range(2):
        nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert writer.call_count == 1
    assert stage.writes[-1]["phase"] == "blocked"


def test_quota_deferral_precedes_writer(monkeypatch):
    order = ports(monkeypatch, available=100)
    stage = Stage()
    nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert not order and not stage.writes


def test_outside_window_precedes_remote_ports(monkeypatch):
    api = Mock()
    monkeypatch.setattr(core, "ReadOnlyAPI", api)
    nightly.run(env(), SHA, token="fake", stage=Stage(), clock=lambda: WINTER - dt.timedelta(hours=1))
    api.assert_not_called()


def test_stock_progress_persisted_and_stagnation_blocks(monkeypatch):
    ports(monkeypatch, comment=plan([cycle()]))
    policy = cycle()["request"]
    campaign = core.sha256(core.encode({"cutoff": policy["cutoff"], "category": policy["category"],
        "predecessor": None, "approvals": policy["approvals"]}))
    partial = {"status": "STOCK_PROGRESS", "campaign": campaign, "page": 1, "next_page": 1,
               "results": [{"number": 1234, "manifest_sha256": "b" * 64, "applied": 17,
                            "pending": 10, "stage_sha": "c" * 40, "status": "UNIT_PARTIAL"}]}
    writer = Mock(return_value=partial)
    monkeypatch.setattr(delegation, "run_stock", writer)
    stage = Stage()
    nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert writer.call_count == 2
    assert stage.writes[-1]["phase"] == "blocked"
    assert stage.writes[-1]["last"]["receipt"] == partial
    assert stage.writes[-1]["reason"] == "no verified progress across runs"


@pytest.mark.parametrize("when, expected_writes", [(1, 0), (2, 1)])
def test_latest_plan_drift_refuses_before_next_queue_mutation(monkeypatch, when, expected_writes):
    ports(monkeypatch)
    first = selected(plan())
    newer = selected(plan(id=9877))
    monkeypatch.setattr(nightly, "latest_plan", Mock(side_effect=[first] * when + [newer]))
    writer = Mock()
    monkeypatch.setattr(delegation, "run_stock", writer)
    stage = Stage()
    with pytest.raises(core.Refusal, match="nightly plan selection drift"):
        nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    writer.assert_not_called()
    assert len(stage.writes) == expected_writes


def probe_env():
    return dict(env(), **{nightly.SWITCH: "false", nightly.PROBE_SWITCH: "true"})


def probe_comment(**changes):
    return dict(plan(), body=nightly.PROBE_PREFIX + core.encode({"main_sha": SHA}).decode(), **changes)


def test_real_probe_is_read_only_and_exact(monkeypatch, capsys):
    read = Mock(remaining=290, rate_remaining=900, rate_reset_at=123)
    monkeypatch.setattr(core, "ReadOnlyAPI", Mock(return_value=read))
    writer, git_stage = Mock(), Mock()
    monkeypatch.setattr(core, "WriteAPI", writer)
    monkeypatch.setattr(core, "GitStage", git_stage)
    monkeypatch.setattr(core, "main_guard", Mock())
    monkeypatch.setattr(delegation, "public_repository", Mock())
    monkeypatch.setattr(delegation, "verify_comment", Mock())
    comment = probe_comment()
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [comment]}))
    nightly.probe(probe_env(), SHA, token="fake", clock=lambda: WINTER)
    receipt = core.strict_json(capsys.readouterr().out)
    assert receipt["status"] == "NIGHTLY_READ_ONLY_PROBE"
    assert receipt["main_sha"] == SHA and receipt["comment_id"] == comment["id"]
    assert receipt["comment_sha256"] == core.sha256(comment["body"].encode())
    assert receipt["local_time"] == "2026-12-04T03:24:00+01:00"
    assert receipt["authorization_verified"] is False and receipt["destruction_enabled"] is False
    assert receipt["api_requests"] == 10
    assert core.snapshot.call_count == 2 and core.main_guard.call_count == 2
    delegation.verify_comment.assert_called_once_with(read, comment)
    writer.assert_not_called()
    git_stage.assert_not_called()


def test_probe_and_writer_switches_are_exclusive(monkeypatch):
    api = Mock()
    monkeypatch.setattr(core, "ReadOnlyAPI", api)
    both = dict(probe_env(), **{nightly.SWITCH: "true"})
    with pytest.raises(core.Refusal, match="writer active"):
        nightly.probe(both, SHA, token="fake", clock=lambda: WINTER)
    with pytest.raises(core.Refusal, match="probe active"):
        nightly.context(both, SHA)
    api.assert_not_called()


def test_probe_outside_window_no_remote_access(monkeypatch, capsys):
    api = Mock()
    monkeypatch.setattr(core, "ReadOnlyAPI", api)
    nightly.probe(probe_env(), SHA, token="fake", clock=lambda: WINTER - dt.timedelta(hours=1))
    assert core.strict_json(capsys.readouterr().out)["status"] == "NIGHTLY_PROBE_OUTSIDE_WINDOW"
    api.assert_not_called()


@pytest.mark.parametrize("change", [{"updated_at": "2026-12-03T01:00:00Z"},
    {"author_association": "MEMBER"}, {"body": nightly.PROBE_PREFIX + '{"main_sha":"' + "d" * 40 + '"}'}])
def test_probe_rejects_modified_or_stale_owner_comment(monkeypatch, change):
    comment = dict(probe_comment(), **change)
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [comment]}))
    with pytest.raises(core.Refusal):
        nightly.latest_probe(Mock(), SHA)


def test_probe_refuses_newer_owner_comment_between_reads(monkeypatch):
    read = Mock()
    monkeypatch.setattr(core, "ReadOnlyAPI", Mock(return_value=read))
    monkeypatch.setattr(core, "main_guard", Mock())
    monkeypatch.setattr(delegation, "public_repository", Mock())
    monkeypatch.setattr(delegation, "verify_comment", Mock())
    first = probe_comment()
    later = dict(first, id=first["id"] + 1)
    monkeypatch.setattr(core, "snapshot", Mock(side_effect=[
        {"comments": [first]}, {"comments": [first, later]}]))
    with pytest.raises(core.Refusal, match="nightly probe selection drift"):
        nightly.probe(probe_env(), SHA, token="fake", clock=lambda: WINTER)
    delegation.verify_comment.assert_not_called()


def probe_v2(**changes):
    return dict(probe_comment(), **{
        "body": nightly.PROBE_V2_PREFIX + core.encode({"scope": "read-only-current-main"}).decode(),
        **changes})


def test_v2_owner_probe_survives_main_advances_without_authorizing_writes(monkeypatch, capsys):
    read = Mock(remaining=290, rate_remaining=900, rate_reset_at=123)
    monkeypatch.setattr(core, "ReadOnlyAPI", Mock(return_value=read))
    writer, git_stage = Mock(), Mock()
    monkeypatch.setattr(core, "WriteAPI", writer)
    monkeypatch.setattr(core, "GitStage", git_stage)
    guard = Mock()
    monkeypatch.setattr(core, "main_guard", guard)
    monkeypatch.setattr(delegation, "public_repository", Mock())
    monkeypatch.setattr(delegation, "verify_comment", Mock())
    comment = probe_v2(id=9877)
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [probe_comment(), comment]}))
    for main in (SHA, "d" * 40):
        nightly.probe(dict(probe_env(), GITHUB_SHA=main), main, token="fake", clock=lambda: WINTER)
        receipt = core.strict_json(capsys.readouterr().out)
        assert receipt["main_sha"] == main and receipt["probe_version"] == 2
        assert receipt["comment_id"] == comment["id"]
        assert receipt["comment_sha256"] == core.sha256(comment["body"].encode())
        assert receipt["authorization_verified"] is False
        assert receipt["destruction_enabled"] is False
    assert [call.args[1] for call in guard.call_args_list] == [SHA, SHA, "d" * 40, "d" * 40]
    writer.assert_not_called()
    git_stage.assert_not_called()
    with pytest.raises(core.Refusal):
        nightly.parse_plan(comment)


@pytest.mark.parametrize("scope_payload", [
    {}, {"scope": "writer"}, {"scope": "read-only-current-main", "main_sha": SHA},
])
def test_probe_v2_rejects_invalid_latest_scope_without_fallback(monkeypatch, scope_payload):
    old = probe_v2(id=9876)
    latest = probe_v2(id=9877, body=nightly.PROBE_V2_PREFIX + core.encode(scope_payload).decode())
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [old, latest]}))
    with pytest.raises(core.Refusal):
        nightly.latest_probe(Mock(), SHA)


def test_newer_stale_v1_refuses_even_with_older_valid_v2(monkeypatch):
    old = probe_v2(id=9876)
    latest = probe_comment(id=9877)
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [old, latest]}))
    with pytest.raises(core.Refusal, match="nightly probe main drift"):
        nightly.latest_probe(Mock(), "d" * 40)


def test_v2_still_refuses_main_change_during_observation(monkeypatch, capsys):
    monkeypatch.setattr(core, "ReadOnlyAPI", Mock())
    monkeypatch.setattr(core, "main_guard", Mock(side_effect=[None, core.Refusal("main drift")]))
    monkeypatch.setattr(delegation, "public_repository", Mock())
    monkeypatch.setattr(delegation, "verify_comment", Mock())
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [probe_v2()]}))
    writer, stage = Mock(), Mock()
    monkeypatch.setattr(core, "WriteAPI", writer)
    monkeypatch.setattr(core, "GitStage", stage)
    with pytest.raises(core.Refusal, match="main drift"):
        nightly.probe(probe_env(), SHA, token="fake", clock=lambda: WINTER)
    assert capsys.readouterr().out == ""
    writer.assert_not_called()
    stage.assert_not_called()


def pilot_env():
    return dict(env(), **{nightly.MODE: "pilot", **{k: "false" for k in nightly.PILOT_FORBIDDEN}})


def pilot_comment(day="2026-12-04", main=SHA):
    return dict(plan(), body=nightly.PILOT_PREFIX + core.encode({"main_sha": main, "date": day}).decode())


def pilot_ports(monkeypatch, comment=None, available=1000):
    read = Mock(remaining=290, rate_remaining=available, rate_reset_at=123)
    writer = Mock(remaining=350, rate_remaining=available, rate_reset_at=123)
    monkeypatch.setattr(core, "ReadOnlyAPI", Mock(return_value=read))
    monkeypatch.setattr(core, "WriteAPI", Mock(return_value=writer))
    monkeypatch.setattr(core, "main_guard", Mock())
    monkeypatch.setattr(delegation, "public_repository", Mock())
    monkeypatch.setattr(delegation, "verify_comment", Mock())
    monkeypatch.setattr(core, "snapshot", Mock(return_value={"comments": [comment or pilot_comment()]}))
    native = Mock(return_value={"status": "FLOW_CURSOR_PROPOSAL", "results": [],
                                "destruction_enabled": False})
    monkeypatch.setattr(flow, "run_flow", native)
    monkeypatch.setattr(delegation, "run_stock", Mock())
    monkeypatch.setattr(delegation, "run_flow_purge", Mock())
    return native


def test_pilot_claim_precedes_writer_and_never_replays(monkeypatch):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    def flow_once(*args, **kwargs):
        assert stage.writes[-1]["phase"] == "running"
        assert stage.writes[-1]["reason"] == nightly.PILOT_REASON
        return {"status": "FLOW_CURSOR_PROPOSAL", "results": [], "destruction_enabled": False}
    native.side_effect = flow_once
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert native.call_count == 1
    assert [s["phase"] for s in stage.writes] == ["running", "done"]
    assert core.WriteAPI.call_count == 1
    delegation.run_stock.assert_not_called()
    delegation.run_flow_purge.assert_not_called()
    with pytest.raises(core.Refusal, match="explicit reconciliation"):
        nightly.run(env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert native.call_count == 1


def reconciled_queue(stage, **changes):
    comment = pilot_comment()
    state = {"version": 1, "repository": core.REPO, "plan_id": comment["id"],
             "plan_sha256": core.sha256(comment["body"].encode()), "main_sha": SHA,
             "index": 1, "attempts": 0, "phase": "done", "last": None,
             "reason": nightly.PILOT_REASON}
    revision = nightly.save(stage, None, dict(state, **changes))
    return dict(pilot_env(), **{nightly.MODE: "queue", nightly.RECONCILED_PILOT_SHA: revision})


@pytest.mark.parametrize("flow_status", ["FLOW_CURSOR_PROPOSAL", "FLOW_BUDGET_DEFERRED"])
def test_reconciled_pilot_runs_only_flux_across_ticks_and_main_changes(monkeypatch, capsys, flow_status):
    native = pilot_ports(monkeypatch)
    native.return_value["status"] = flow_status
    latest_plan = Mock(side_effect=AssertionError("unexpected delegated plan lookup"))
    monkeypatch.setattr(nightly, "latest_plan", latest_plan)
    stage = Stage()
    config = reconciled_queue(stage)
    receipt = stage.revision, stage.raw
    for current, now in [(SHA, WINTER), ("b" * 40, WINTER + dt.timedelta(days=1))]:
        nightly.run(dict(config, GITHUB_SHA=current), current, token="fake", stage=stage, clock=lambda: now)
        assert native.call_args.args[1] == current
        assert (stage.revision, stage.raw) == receipt
    assert native.call_count == 2 and len(stage.writes) == 1
    latest_plan.assert_not_called()
    delegation.run_stock.assert_not_called()
    delegation.run_flow_purge.assert_not_called()
    assert capsys.readouterr().out.count("NIGHTLY_RECONCILED_PILOT_VERIFIED") == 2


@pytest.mark.parametrize("changes", [{"phase": "running", "index": 0, "attempts": 1},
    {"reason": None}, {"index": 0}, {"attempts": 1}])
def test_reconciliation_accepts_only_the_terminal_pilot_shape(monkeypatch, changes):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    config = reconciled_queue(stage, **changes)
    with pytest.raises(core.Refusal, match="requires a completed nightly pilot"):
        nightly.run(config, SHA, token="fake", stage=stage, clock=lambda: WINTER)
    core.WriteAPI.assert_not_called()
    native.assert_not_called()
    assert len(stage.writes) == 1


@pytest.mark.parametrize("expected", ["invalid", "b" * 40, ""])
def test_reconciliation_refuses_invalid_or_unbound_sha(monkeypatch, expected):
    pilot_ports(monkeypatch)
    stage = Stage()
    config = reconciled_queue(stage)
    config[nightly.RECONCILED_PILOT_SHA] = expected
    with pytest.raises(core.Refusal, match="invalid Git SHA|cursor drift|explicit reconciliation"):
        nightly.run(config, SHA, token="fake", stage=stage, clock=lambda: WINTER)
    core.WriteAPI.assert_not_called()


@pytest.mark.parametrize("key", nightly.PILOT_FORBIDDEN)
def test_reconciled_pilot_requires_explicitly_closed_destructive_switches(monkeypatch, key):
    pilot_ports(monkeypatch)
    stage = Stage()
    config = reconciled_queue(stage)
    del config[key]
    with pytest.raises(core.Refusal, match="requires purge and stock switches false"):
        nightly.run(config, SHA, token="fake", stage=stage, clock=lambda: WINTER)
    core.WriteAPI.assert_not_called()


@pytest.mark.parametrize("comments,reason", [
    ([pilot_comment(), dict(plan(id=9877), body=nightly.PREFIX + "{")], "conflicts with plan"),
    ([pilot_comment(day="2026-12-05")], "receipt drift"),
])
def test_reconciled_pilot_refuses_changed_owner_authority(monkeypatch, comments, reason):
    pilot_ports(monkeypatch)
    core.snapshot.return_value = {"comments": comments}
    stage = Stage()
    config = reconciled_queue(stage)
    with pytest.raises(core.Refusal, match=reason):
        nightly.run(config, SHA, token="fake", stage=stage, clock=lambda: WINTER)
    core.WriteAPI.assert_not_called()


@pytest.mark.parametrize("drift", ["missing", "ref", "window"])
def test_reconciled_pilot_checks_exact_ref_and_window_before_writer(monkeypatch, drift):
    pilot_ports(monkeypatch)
    stage = Stage()
    config = reconciled_queue(stage)
    refs = {"missing": [None], "ref": [stage.revision, "b" * 40],
            "window": [stage.revision, stage.revision]}
    stage.remote_head = Mock(side_effect=refs[drift])
    monkeypatch.setattr(nightly, "in_window", lambda moment: moment == WINTER)
    moments = iter([WINTER, WINTER + dt.timedelta(hours=3)])
    with pytest.raises(core.Refusal, match="cursor drift|window elapsed"):
        nightly.run(config, SHA, token="fake", stage=stage, clock=lambda: next(moments))
    core.WriteAPI.assert_not_called()


def test_pilot_uncertain_native_result_is_consumed(monkeypatch):
    native = pilot_ports(monkeypatch)
    native.side_effect = core.Refusal("uncertain native mutation")
    stage = Stage()
    with pytest.raises(core.Refusal, match="uncertain native"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert native.call_count == 1 and stage.writes[-1]["phase"] == "running"


def test_pilot_lost_claim_ack_never_starts_writer(monkeypatch):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    replace = stage.replace_nightly_cursor
    def lost(previous, raw):
        replace(previous, raw)
        raise core.Refusal("lost acknowledgement")
    stage.replace_nightly_cursor = lost
    with pytest.raises(core.Refusal, match="lost acknowledgement"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    native.assert_not_called()
    core.WriteAPI.assert_not_called()


@pytest.mark.parametrize("day", ["2026-12-03", "2026-12-05"])
def test_pilot_date_expired_or_future(monkeypatch, day):
    native = pilot_ports(monkeypatch, pilot_comment(day=day))
    stage = Stage()
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert not stage.writes
    native.assert_not_called()
    core.WriteAPI.assert_not_called()


@pytest.mark.parametrize("key", nightly.PILOT_FORBIDDEN)
def test_pilot_forbidden_switch(monkeypatch, key):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    with pytest.raises(core.Refusal, match="purge and stock"):
        nightly.run(dict(pilot_env(), **{key: "true"}), SHA, token="fake",
                    stage=stage, clock=lambda: WINTER)
    assert not stage.writes
    native.assert_not_called()


def test_pilot_refuses_stale_main_and_plan(monkeypatch):
    native = pilot_ports(monkeypatch, pilot_comment(main="d" * 40))
    stage = Stage()
    with pytest.raises(core.Refusal, match="pilot main drift"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    core.snapshot.return_value = {"comments": [pilot_comment(), plan()]}
    with pytest.raises(core.Refusal, match="conflicts with plan"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert not stage.writes
    native.assert_not_called()


def test_pilot_window_elapsed_after_claim_consumes_without_writer(monkeypatch):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    clock = Mock(side_effect=[WINTER, WINTER, WINTER + dt.timedelta(hours=3)])
    with pytest.raises(core.Refusal, match="pilot window elapsed"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=clock)
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert stage.writes[-1]["phase"] == "running"
    native.assert_not_called()


def test_pilot_last_remote_head_crosses_closing_boundary(monkeypatch):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    before = dt.datetime(2026, 12, 4, 4, 39, 59, tzinfo=dt.timezone.utc)
    after = before + dt.timedelta(seconds=1)
    moment = before
    original = stage.remote_head

    def late_remote_head(key):
        nonlocal moment
        revision = original(key)
        if revision is not None:
            moment = after
        return revision

    stage.remote_head = late_remote_head
    with pytest.raises(core.Refusal, match="pilot window elapsed"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: moment)
    assert [s["phase"] for s in stage.writes] == ["running"]
    core.WriteAPI.assert_not_called()
    native.assert_not_called()
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert len(stage.writes) == 1
    core.WriteAPI.assert_not_called()
    native.assert_not_called()


def test_pilot_rechecks_window_immediately_before_native_flow(monkeypatch):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    before = dt.datetime(2026, 12, 4, 4, 39, 59, tzinfo=dt.timezone.utc)
    after = before + dt.timedelta(seconds=1)
    clock = Mock(side_effect=[before, before, before, before, after])
    with pytest.raises(core.Refusal, match="pilot window elapsed"):
        nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=clock)
    assert [s["phase"] for s in stage.writes] == ["running"]
    core.WriteAPI.assert_called_once()
    native.assert_not_called()
    nightly.run(pilot_env(), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    assert len(stage.writes) == 1
    native.assert_not_called()


def test_missing_nightly_mode_never_defaults_to_general_writer(monkeypatch):
    native = pilot_ports(monkeypatch)
    stage = Stage()
    with pytest.raises(core.Refusal, match="explicit nightly mode"):
        nightly.run(dict(env(), **{nightly.MODE: ""}), SHA, token="fake", stage=stage,
                    clock=lambda: WINTER)
    native.assert_not_called()
    assert not stage.writes


class AdmissionStage(Stage):
    def __init__(self):
        super().__init__()
        self.admission_revision = None
        self.admission_raw = None
        self.admission_writes = 0

    def remote_head(self, key):
        if key == admission.KEY:
            return self.admission_revision
        return super().remote_head(key)

    def read_remote(self, key, revision):
        if key == admission.KEY:
            assert revision == self.admission_revision
            return self.admission_raw
        return super().read_remote(key, revision)

    def replace_nightly_flux_admission(self, previous, raw):
        core.require(previous == self.admission_revision, "cursor ref drift")
        self.admission_writes += 1
        self.admission_revision = "%040x" % (100 + self.admission_writes)
        self.admission_raw = raw
        return self.admission_revision


@pytest.mark.parametrize("flow_status", ["FLOW_CURSOR_PROPOSAL", "FLOW_BUDGET_DEFERRED"])
def test_redundant_reconciled_only_and_sticky_quota(monkeypatch, capsys, flow_status):
    monkeypatch.setattr(admission, "ACTIVATION_ALLOWED", True)
    native = pilot_ports(monkeypatch)
    native.return_value["status"] = flow_status
    stage = AdmissionStage()
    config = reconciled_queue(stage)
    pilot = stage.revision, stage.raw
    latest_plan = Mock(side_effect=AssertionError("unexpected delegated plan lookup"))
    monkeypatch.setattr(nightly, "latest_plan", latest_plan)

    def tick(n, now, cron=admission.LEGACY_CRON, switch="true", current=SHA):
        nightly.run(dict(config, GITHUB_SHA=current, GITHUB_RUN_ID=str(n),
                         **{admission.SWITCH: switch, admission.CRON: cron}),
                    current, token="fake", stage=stage, clock=lambda: now)

    tick(1, WINTER, admission.EXTRA_CRONS[0])
    tick(2, WINTER, switch="false")
    native.assert_not_called()
    assert admission.decode(stage.admission_raw, pilot[0])["sealed"] is True
    now = WINTER + dt.timedelta(days=1)
    tick(3, now, admission.EXTRA_CRONS[0])
    tick(3, now)
    tick(4, now, switch="false")
    tick(5, now, admission.EXTRA_CRONS[1], current="b" * 40)
    tick(6, now, switch="false")
    assert native.call_count == 3
    assert admission.decode(stage.admission_raw, pilot[0])["runs"] == ["3", "4", "5"]
    tick(7, now + dt.timedelta(days=1), switch="false")
    assert native.call_count == 4 and stage.admission_writes == 5
    assert (stage.revision, stage.raw) == pilot and len(stage.writes) == 1
    latest_plan.assert_not_called()
    delegation.run_stock.assert_not_called()
    delegation.run_flow_purge.assert_not_called()
    output = capsys.readouterr().out
    assert output.count("NIGHTLY_ADMISSION_SEALED") == 1
    assert output.count("NIGHTLY_ADMISSION_CLAIMED") == 4
    assert output.count("NIGHTLY_ADMISSION_DEFERRED") == 3


@pytest.mark.parametrize("mode", ["pilot", "queue"])
def test_extra_tick_cannot_admit_unreconciled_mode(monkeypatch, mode):
    monkeypatch.setattr(admission, "ACTIVATION_ALLOWED", True)
    native = pilot_ports(monkeypatch)
    config = dict(pilot_env() if mode == "pilot" else env(), **{
        nightly.MODE: mode, admission.SWITCH: "true", admission.CRON: admission.EXTRA_CRONS[0]})
    stage = AdmissionStage()
    with pytest.raises(core.Refusal, match="extra tick requires reconciled"):
        nightly.run(config, SHA, token="fake", stage=stage, clock=lambda: WINTER)
    native.assert_not_called()
    core.WriteAPI.assert_not_called()
    assert not stage.writes and not stage.admission_writes


def test_extra_tick_cannot_admit_probe(monkeypatch):
    with pytest.raises(core.Refusal, match="invalid nightly probe schedule"):
        nightly.probe(dict(probe_env(), **{admission.CRON: admission.EXTRA_CRONS[0]}),
                      SHA, token="fake", clock=lambda: WINTER)


def test_native_failure_consumes_slot_without_replay(monkeypatch):
    monkeypatch.setattr(admission, "ACTIVATION_ALLOWED", True)
    native = pilot_ports(monkeypatch)
    stage = AdmissionStage()
    config = dict(reconciled_queue(stage), **{
        admission.SWITCH: "true", admission.CRON: admission.LEGACY_CRON})
    nightly.run(dict(config, GITHUB_RUN_ID="1"), SHA, token="fake", stage=stage, clock=lambda: WINTER)
    now = WINTER + dt.timedelta(days=1)
    native.side_effect = core.Refusal("uncertain native mutation")
    with pytest.raises(core.Refusal, match="uncertain native mutation"):
        nightly.run(dict(config, GITHUB_RUN_ID="2"), SHA, token="fake", stage=stage, clock=lambda: now)
    nightly.run(dict(config, GITHUB_RUN_ID="2"), SHA, token="fake", stage=stage, clock=lambda: now)
    assert native.call_count == 1
    assert admission.decode(stage.admission_raw, stage.revision)["runs"] == ["2"]


def test_workflow_schedule_matches_static_activation_lock():
    from pathlib import Path
    import re
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/backlog-compaction.yml").read_text()
    assert "cron: '24 * * * *'" in workflow
    if admission.ACTIVATION_ALLOWED is not True:
        # The delivery must preserve the historic trigger, including preview pushes.
        # No added schedule event and no push caused by a workflow-only change here.
        assert re.findall(r"^\s*- cron: '([^']+)'", workflow, re.M) == [admission.LEGACY_CRON]
        assert admission.SWITCH not in workflow
        assert admission.CRON not in workflow
        assert "      - 'scripts/backlog_stock_preview.py'" in workflow
        assert "      - '.github/workflows/backlog-compaction.yml'" in workflow
        return
    for cron in admission.EXTRA_CRONS:
        assert f"cron: '{cron}'\n      timezone: 'Europe/Paris'" in workflow
    chunks = re.split(r"^  ([a-z][a-z-]+):\n", workflow.split("jobs:\n", 1)[1], flags=re.M)
    jobs = dict(zip(chunks[1::2], chunks[2::2]))
    for name in ("stock-preview-scheduled", "flow", "flow-compact", "nightly-probe"):
        assert "github.event.schedule == '24 * * * *'" in jobs[name]
        assert admission.SWITCH not in jobs[name]
    host = jobs["nightly"]
    assert "github.event.schedule == '24 * * * *' ||" in host
    assert "vars.BACKLOG_NIGHTLY_REDUNDANT_ENABLED == 'true'" in host
    assert "vars.BACKLOG_NIGHTLY_MODE == 'queue'" in host
    assert "vars.BACKLOG_NIGHTLY_RECONCILED_PILOT_SHA != ''" in host
    for name in nightly.PILOT_FORBIDDEN:
        assert f"vars.{name} == 'false'" in host
    assert "group: backlog-compaction\n      cancel-in-progress: false" in host
    assert "permissions:\n      contents: write\n      issues: write" in host


@pytest.mark.parametrize("cron", [None, admission.LEGACY_CRON])
def test_closed_activation_preserves_reconciled_legacy_tick(monkeypatch, cron):
    assert admission.ACTIVATION_ALLOWED is False
    native = pilot_ports(monkeypatch)
    stage = AdmissionStage()
    config = reconciled_queue(stage)
    before = stage.revision, stage.raw
    nightly.run(dict(config, GITHUB_RUN_ID="1",
                     **{admission.SWITCH: "true", admission.CRON: cron}),
                SHA, token="fake", stage=stage, clock=lambda: WINTER)
    native.assert_called_once()
    assert (stage.revision, stage.raw) == before
    assert stage.admission_writes == 0 and stage.admission_revision is None
    delegation.run_stock.assert_not_called()
    delegation.run_flow_purge.assert_not_called()


@pytest.mark.parametrize("cron", admission.EXTRA_CRONS)
def test_closed_activation_rejects_extra_tick_even_if_switch_true(monkeypatch, cron):
    assert admission.ACTIVATION_ALLOWED is False
    native = pilot_ports(monkeypatch)
    stage = AdmissionStage()
    config = reconciled_queue(stage)
    with pytest.raises(core.Refusal, match="invalid nightly schedule admission"):
        nightly.run(dict(config, GITHUB_RUN_ID="1",
                         **{admission.SWITCH: "true", admission.CRON: cron}),
                    SHA, token="fake", stage=stage, clock=lambda: WINTER)
    native.assert_not_called()
    core.ReadOnlyAPI.assert_not_called()
    core.WriteAPI.assert_not_called()
    assert stage.admission_writes == 0


def test_closed_activation_never_bypasses_existing_admission_receipt(monkeypatch):
    assert admission.ACTIVATION_ALLOWED is False
    native = pilot_ports(monkeypatch)
    stage = AdmissionStage()
    config = reconciled_queue(stage)
    proposal = admission.prepare(stage, stage.revision, WINTER, "1")
    admission.commit(stage, stage.revision, proposal, lambda: WINTER)
    receipt = stage.admission_revision, stage.admission_raw
    with pytest.raises(core.Refusal, match="admission exists while activation locked"):
        nightly.run(dict(config, GITHUB_RUN_ID="2", **{admission.SWITCH: "true"}),
                    SHA, token="fake", stage=stage, clock=lambda: WINTER)
    native.assert_not_called()
    core.WriteAPI.assert_not_called()
    assert (stage.admission_revision, stage.admission_raw) == receipt
    assert stage.admission_writes == 1
