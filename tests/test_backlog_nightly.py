"""Nightly orchestration, all ports synthetic; no live corpus writes."""
import datetime as dt
from unittest.mock import Mock

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_delegation as delegation
from scripts import backlog_nightly as nightly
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
            nightly.SWITCH: "true", "BACKLOG_FLOW_CURSOR_ENABLED": "true",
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
