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

    def get(self, path):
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
    assert first["status"] == "STOCK_PREVIEW_PROGRESS"
    assert first["receipt"]["preview"]["number"] == 1010
    second = auto.cycle(api, None, store, SHA, "124", **kwargs)
    assert second["status"] == "STOCK_PREVIEW_DONE"
    assert second["receipt"]["preview"]["number"] == 1012
    count = len(api.calls)
    third = auto.cycle(api, None, store, SHA, "125", **kwargs)
    assert third == {"status": "STOCK_PREVIEW_DONE", "campaign": auto.CAMPAIGN,
                     "received": 2, "new": 0}
    assert calls == ["exclusions", 1010, "exclusions", 1012]
    assert len(api.calls) == count == 4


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
                        preview=lambda *_, **kw: projection(1010, digest="f" * 64))
    assert result["receipt"]["matches_reconstruction"] is False
    assert store.receipts[1010]["preview"]["authorization_verified"] is False
    assert store.receipts[1010]["preview"]["destruction_enabled"] is False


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


def test_preview_context_rejects_mutation_switch_and_non_schedule():
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
           "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA,
           "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "schedule",
           "GITHUB_WORKFLOW_REF": core.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
           "GITHUB_RUN_ID": "123"}
    assert auto.context(env, SHA) == "123"
    for switch in auto.SWITCHES:
        with pytest.raises(core.Refusal, match="conflicting mutation"):
            auto.context({**env, switch: "true"}, SHA)
    with pytest.raises(core.Refusal, match="context"):
        auto.context({**env, "GITHUB_EVENT_NAME": "workflow_dispatch"}, SHA)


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
