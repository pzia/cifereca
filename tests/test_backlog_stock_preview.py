"""Scheduled stock receipts: no issue writes, exact finite cursor and creation-only refs."""
import copy

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_stock_preview as auto


SHA = "a" * 40


def projection(n, *, digest=None):
    _, generation, reconstruction = auto.candidate(n)
    return {"status": "UNIT_READ_ONLY_PREVIEW", "number": n,
            "manifest_sha256": digest or reconstruction,
            "before": {"bytes": 4000, "characters": 3900, "tokens_estimated": 1000},
            "after": {"bytes": 1000, "characters": 980, "tokens_estimated": 250},
            "pending": 15, "applied": 0, "stage_bytes": 5000,
            "destruction_enabled": False, "authorization_verified": False,
            "stock_cutoff": core.STOCK_CUTOFF, "stock_category": "diffuse",
            "generation": generation}


def receipt(n):
    return {"version": 1, "repository": core.REPO, "campaign": auto.CAMPAIGN,
            "source_sha": SHA, "run_id": "123", "matches_reconstruction": True,
            "preview": projection(n)}


class API:
    def __init__(self):
        self.calls = []
        self.sha = SHA
        self.remaining = core.MAX_API_REQUESTS

    def get(self, path):
        assert self.remaining > 0
        self.remaining -= 1
        self.calls.append(path)
        assert path == "/git/ref/heads/main"
        return {"ref": "refs/heads/main", "object": {"sha": self.sha}}


class Store:
    def __init__(self):
        self.receipts = {}

    def read(self, n):
        return self.receipts.get(n)

    def publish(self, n, value):
        assert n not in self.receipts
        self.receipts[n] = copy.deepcopy(value)


def test_preview_cursor_is_finite_and_reuses_receipts_without_rescan():
    api, store, calls = API(), Store(), []

    def exclusions(_api, _stage):
        calls.append("exclusions")
        return {874, 3205, 8418}

    def preview(_api, n, excluded, *, stock):
        assert excluded == {874, 3205, 8418}
        assert stock == (core.STOCK_CUTOFF, "diffuse")
        calls.append(n)
        return projection(n)

    kwargs = {"exclusions": exclusions, "preview": preview}
    first = auto.cycle(api, None, store, SHA, "123", **kwargs)
    assert first["status"] == "STOCK_PREVIEW_DONE"
    assert first["new"] == first["received"] == 2
    assert [r["preview"]["number"] for r in first["receipts"]] == [1010, 1012]
    count = len(api.calls)
    second = auto.cycle(api, None, store, SHA, "124", **kwargs)
    assert second == {"status": "STOCK_PREVIEW_DONE", "campaign": auto.CAMPAIGN,
                      "received": 2, "new": 0}
    assert calls == ["exclusions", 1010, 1012]
    assert len(api.calls) == count == 4


def test_adaptive_preview_reserves_full_scan_cost_and_resumes():
    api, store, calls = API(), Store(), []
    api.remaining = auto.PREVIEW_REST_COST + 1

    def exclusions(_api, _stage):
        calls.append("exclusions")
        _api.remaining -= 1
        return set()

    def preview(_api, n, excluded, *, stock):
        calls.append(n)
        _api.remaining -= auto.PREVIEW_REST_COST - 2
        assert _api.remaining == 1
        return projection(n)

    kwargs = {"exclusions": exclusions, "preview": preview}
    first = auto.cycle(api, None, store, SHA, "123", **kwargs)
    assert first["status"] == "STOCK_PREVIEW_PROGRESS"
    assert first["new"] == first["received"] == 1
    assert api.remaining == 0
    assert set(store.receipts) == {1010}
    api.remaining = auto.PREVIEW_REST_COST + 1
    second = auto.cycle(api, None, store, SHA, "124", **kwargs)
    assert second["status"] == "STOCK_PREVIEW_DONE"
    assert second["new"] == 1 and second["received"] == 2
    assert api.remaining == 0
    assert calls == ["exclusions", 1010, "exclusions", 1012]
    assert store.receipts[1010]["run_id"] == "123"
    assert store.receipts[1012]["run_id"] == "124"


@pytest.mark.parametrize("before_exclusions", [True, False])
def test_adaptive_preview_never_starts_an_unfunded_candidate(before_exclusions):
    api, store, calls = API(), Store(), []
    api.remaining = auto.PREVIEW_REST_COST - int(before_exclusions)

    def exclusions(_api, _stage):
        calls.append("exclusions")
        _api.remaining -= 1
        return set()

    def forbidden(*args, **kwargs):
        pytest.fail("unfunded preview")

    result = auto.cycle(api, None, store, SHA, "123", exclusions=exclusions,
                        preview=forbidden)
    assert result["status"] == "STOCK_PREVIEW_PROGRESS"
    assert result["received"] == result["new"] == 0
    assert calls == ([] if before_exclusions else ["exclusions"])
    assert not api.calls and not store.receipts


def test_adaptive_preview_retains_first_receipt_on_second_refusal():
    api, store, calls = API(), Store(), []

    def interrupted(_api, n, excluded, *, stock):
        calls.append(n)
        if n == 1012:
            raise core.Refusal("second candidate refused")
        return projection(n)

    with pytest.raises(core.Refusal, match="second candidate refused"):
        auto.cycle(api, None, store, SHA, "123", exclusions=lambda *_: set(),
                   preview=interrupted)
    first = copy.deepcopy(store.receipts[1010])
    assert set(store.receipts) == {1010}
    api.remaining = core.MAX_API_REQUESTS

    def resumed(_api, n, excluded, *, stock):
        calls.append(n)
        return projection(n)

    result = auto.cycle(api, None, store, SHA, "124", exclusions=lambda *_: set(),
                        preview=resumed)
    assert result["status"] == "STOCK_PREVIEW_DONE"
    assert result["new"] == 1 and result["received"] == 2
    assert calls == [1010, 1012, 1012]
    assert store.receipts[1010] == first


def test_preview_refuses_cursor_hole_before_api_access():
    api, store = API(), Store()
    store.receipts[1012] = receipt(1012)
    with pytest.raises(core.Refusal, match="cursor hole"):
        auto.cycle(api, None, store, SHA, "123")
    assert not api.calls
    assert set(store.receipts) == {1012}


def test_preview_records_digest_mismatch_without_authorizing_mutation():
    api, store = API(), Store()
    result = auto.cycle(api, None, store, SHA, "123",
                        exclusions=lambda *_: set(),
                        preview=lambda _api, n, excluded, *, stock:
                        projection(n, digest="f" * 64 if n == 1010 else None))
    assert result["status"] == "STOCK_PREVIEW_DONE"
    assert result["new"] == result["received"] == 2
    assert [r["preview"]["number"] for r in result["receipts"]] == [1010, 1012]
    assert result["receipts"][0]["matches_reconstruction"] is False
    assert result["receipts"][1]["matches_reconstruction"] is True
    for n in (1010, 1012):
        assert store.receipts[n]["preview"]["authorization_verified"] is False
        assert store.receipts[n]["preview"]["destruction_enabled"] is False


@pytest.mark.parametrize("field,value", [
    ("authorization_verified", True), ("destruction_enabled", True),
    ("generation", "2026-10-14T00:00:00Z"), ("number", 874),
    ("stock_category", "dense"), ("applied", 1),
])
def test_preview_receipt_rejects_mutation_and_scope_drift(field, value):
    data = receipt(1010)
    data["preview"][field] = value
    with pytest.raises(core.Refusal):
        auto.validate_receipt(data, 1010)


def test_preview_refuses_main_drift_after_observation_without_receipt():
    api, store = API(), Store()

    def preview(*args, **kwargs):
        api.sha = "b" * 40
        return projection(1010)

    with pytest.raises(core.Refusal, match="main drift"):
        auto.cycle(api, None, store, SHA, "123", exclusions=lambda *_: set(),
                   preview=preview)
    assert not store.receipts
    assert len(api.calls) == 2


@pytest.mark.parametrize("event", ["push", "schedule"])
def test_preview_context_accepts_only_main_push_or_schedule(event):
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
           "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA,
           "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": event,
           "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
           "GITHUB_RUN_ID": "123"}
    assert auto.context(env, SHA) == "123"
    for switch in auto.SWITCHES:
        with pytest.raises(core.Refusal, match="conflicting mutation"):
            auto.context({**env, switch: "true"}, SHA)
    for rejected in ("workflow_dispatch", "issues", "pull_request"):
        with pytest.raises(core.Refusal, match="event"):
            auto.context({**env, "GITHUB_EVENT_NAME": rejected}, SHA)
    for key, value in (("GITHUB_REF", "refs/heads/topic"),
                       ("GITHUB_RUN_ATTEMPT", "2"),
                       ("GITHUB_REPOSITORY", "other/repo"),
                       ("GITHUB_SHA", "b" * 40)):
        with pytest.raises(core.Refusal, match="context"):
            auto.context({**env, key: value}, SHA)


def test_preview_receipt_is_creation_only_on_real_bare_git(tmp_path):
    remote_dir, local_dir = tmp_path / "remote", tmp_path / "local"
    remote_dir.mkdir()
    local_dir.mkdir()
    remote = core.GitStage(str(remote_dir))
    stage = core.GitStage(str(local_dir))
    stage.remote = str(remote_dir)
    store = auto.ReceiptStore(stage)
    assert store.read(1010) is None
    store.publish(1010, receipt(1010))
    assert store.read(1010) == receipt(1010)
    before = store.remote_head(1010)
    with pytest.raises(core.Refusal, match="already exists"):
        store.publish(1010, receipt(1010))
    assert store.remote_head(1010) == before
    for n in (874, 3205, 8418):
        with pytest.raises(core.Refusal, match="outside preview cohort"):
            store.remote_head(n)
    refs = remote.run("for-each-ref", "--format=%(refname)").decode().splitlines()
    assert refs == [auto.receipt_ref(1010)]
