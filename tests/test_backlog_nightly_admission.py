"""Nightly admission receipt: deterministic tests; never use live staging."""
import datetime as dt

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_nightly_admission as admission

PILOT = "a" * 40
WINTER = dt.datetime(2026, 12, 4, 2, 7, tzinfo=dt.timezone.utc)
DAY = dt.timedelta(days=1)


class Stage:
    def __init__(self):
        self.revision = None
        self.raw = None
        self.writes = 0
        self.lose_ack = False

    def remote_head(self, key):
        assert key == admission.KEY
        return self.revision

    def read_remote(self, key, revision):
        assert key == admission.KEY and revision == self.revision
        return self.raw

    def replace_nightly_flux_admission(self, previous, raw):
        core.require(previous == self.revision, "cursor ref drift")
        self.writes += 1
        self.revision = "%040x" % self.writes
        self.raw = raw
        if self.lose_ack:
            raise core.Refusal("lost acknowledgement")
        return self.revision


def admit(stage, now, run_id):
    proposal = admission.prepare(stage, PILOT, now, run_id)
    if proposal is not None:
        return admission.commit(stage, PILOT, proposal, lambda: now)[1]
    return None


@pytest.mark.parametrize("now", [WINTER,
    dt.datetime(2026, 7, 4, 1, 7, tzinfo=dt.timezone.utc),
    dt.datetime(2026, 3, 29, 1, 0, tzinfo=dt.timezone.utc),
    dt.datetime(2026, 10, 25, 2, 0, tzinfo=dt.timezone.utc)])
def test_first_night_sealed_then_bounded(now):
    stage = Stage()
    assert admit(stage, now, "1")["sealed"] is True
    assert admit(stage, now, "2") is None
    for number in range(3, 6):
        state = admit(stage, now + DAY, str(number))
        assert state["runs"] == [str(i) for i in range(3, number + 1)]
        assert admit(stage, now + DAY, str(number)) is None
    assert admit(stage, now + DAY, "6") is None
    assert admit(stage, now + 2 * DAY, "7")["runs"] == ["7"]
    assert stage.writes == 5


def test_two_claimants_share_exact_lease():
    stage = Stage()
    admit(stage, WINTER, "1")
    now = WINTER + DAY
    one = admission.prepare(stage, PILOT, now, "2")
    two = admission.prepare(stage, PILOT, now, "3")
    admission.commit(stage, PILOT, one, lambda: now)
    with pytest.raises(core.Refusal, match="cursor ref drift"):
        admission.commit(stage, PILOT, two, lambda: now)
    assert admission.decode(stage.raw, PILOT)["runs"] == ["2"]


def test_lost_ack_does_not_refund():
    stage = Stage()
    admit(stage, WINTER, "1")
    stage.lose_ack = True
    with pytest.raises(core.Refusal, match="lost acknowledgement"):
        admit(stage, WINTER + DAY, "2")
    stage.lose_ack = False
    assert admit(stage, WINTER + DAY, "2") is None
    assert admit(stage, WINTER + DAY, "3")["runs"] == ["2", "3"]


def test_stale_clock_pilot_and_bad_run_refuse():
    stage = Stage()
    admit(stage, WINTER, "1")
    with pytest.raises(core.Refusal, match="clock regressed"):
        admit(stage, WINTER - DAY, "2")
    with pytest.raises(core.Refusal, match="state"):
        admission.prepare(stage, "b" * 40, WINTER + DAY, "2")
    with pytest.raises(core.Refusal, match="identity"):
        admit(stage, WINTER + DAY, "bad")
    assert stage.writes == 1


@pytest.mark.parametrize("offset", [-8, 153])
def test_outside_window(offset):
    stage = Stage()
    with pytest.raises(core.Refusal, match="outside window"):
        admit(stage, WINTER + dt.timedelta(minutes=offset), "1")
    assert stage.writes == 0


def test_window_closes_after_claim_and_slot_stays_consumed():
    stage = Stage()
    admit(stage, WINTER, "1")
    now = WINTER + DAY
    proposal = admission.prepare(stage, PILOT, now, "2")
    moments = iter([now, now + dt.timedelta(hours=3)])
    with pytest.raises(core.Refusal, match="outside window"):
        admission.commit(stage, PILOT, proposal, lambda: next(moments))
    assert admission.decode(stage.raw, PILOT)["runs"] == ["2"]


@pytest.mark.parametrize("cron", [admission.LEGACY_CRON, *admission.EXTRA_CRONS])
def test_schedule_switch_exact(cron, monkeypatch):
    monkeypatch.setattr(admission, "ACTIVATION_ALLOWED", True)
    assert admission.enabled({admission.SWITCH: "true", admission.CRON: cron})
    if cron != admission.LEGACY_CRON:
        with pytest.raises(core.Refusal, match="schedule admission"):
            admission.enabled({admission.CRON: cron})
    else:
        assert not admission.enabled({admission.CRON: cron})


def test_unrecognized_schedule_refused(monkeypatch):
    monkeypatch.setattr(admission, "ACTIVATION_ALLOWED", True)
    assert not admission.enabled({})
    with pytest.raises(core.Refusal, match="schedule admission"):
        admission.enabled({admission.SWITCH: "true", admission.CRON: "* * * * *"})


def test_real_git_lease_race_and_unchanged_pilot(tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in ("remote", "first", "second")}
    for path in paths.values():
        path.mkdir()
    remote, first, second = [core.GitStage(str(paths[name])) for name in paths]
    first.remote = second.remote = str(paths["remote"])
    pilot = remote.make_commit(b'{"pilot":"fixture"}')
    flux = remote.make_commit(b'{"flow":"fixture"}')
    remote.run("update-ref", core.stage_ref("nightly-cursor-v1"), pilot)
    remote.run("update-ref", core.stage_ref("flow-cursor-v1"), flux)
    p = admission.prepare(first, pilot, WINTER, "1")
    admission.commit(first, pilot, p, lambda: WINTER)
    now = WINTER + DAY
    one = admission.prepare(first, pilot, now, "2")
    two = admission.prepare(second, pilot, now, "3")
    original = first.make_commit

    def race(raw):
        admission.commit(second, pilot, two, lambda: now)
        return original(raw)

    monkeypatch.setattr(first, "make_commit", race)
    with pytest.raises(core.Refusal, match="Git staging operation failed"):
        admission.commit(first, pilot, one, lambda: now)
    rev = second.remote_head(admission.KEY)
    assert admission.decode(second.read_remote(admission.KEY, rev), pilot)["runs"] == ["3"]
    assert second.remote_head("nightly-cursor-v1") == pilot
    assert second.remote_head("flow-cursor-v1") == flux


@pytest.mark.parametrize("cron", [None, admission.LEGACY_CRON])
def test_static_lock_overrides_repository_switch(cron):
    assert admission.ACTIVATION_ALLOWED is False
    assert not admission.enabled({admission.SWITCH: "true", admission.CRON: cron})


@pytest.mark.parametrize("cron", admission.EXTRA_CRONS)
def test_static_lock_refuses_extra_schedule(cron):
    assert admission.ACTIVATION_ALLOWED is False
    with pytest.raises(core.Refusal, match="schedule admission"):
        admission.enabled({admission.SWITCH: "true", admission.CRON: cron})
