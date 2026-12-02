"""Synthetic tests for the owner-side STOCK controller; no remote transport."""
from unittest.mock import patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_stock_controller as c

SHA = "a" * 40


def root(mode="stock-cycle"):
    return {"id": 123, "digest": "b" * 64, "main": SHA, "mode": mode,
            "campaign": "d" * 64, "request": {"approvals": [
                {"number": 1010, "manifest_sha256": "e" * 64}]}}


def receipt(applied=16, done=False):
    return {"status": "STOCK_DONE" if done else "STOCK_PROGRESS", "campaign": "d" * 64,
            "page": 1, "next_page": 2 if done else 1, "results": [{
                "number": 1010, "manifest_sha256": "e" * 64, "stage_sha": "f" * 40,
                "applied": applied, "pending": 0 if done else 20,
                "status": "UNIT_DONE" if done else "UNIT_PARTIAL"}]}


def test_controller_requires_exact_dispatch_response():
    r = root()
    with patch.object(c, "owner_guard"), patch.object(c, "main_guard"), \
         patch.object(c, "root_comment", return_value=r), \
         patch.object(c, "api", return_value={"workflow_run_id": 456,
                     "run_url": core.API + "/actions/runs/456"}) as api:
        assert c.dispatch(r) == 456
    assert api.call_args.args[1] == {"ref": "main", "inputs": {
        "mode": "stock-cycle", "stock_root_comment_id": "123", "stock_root_sha256": "b" * 64}}


def test_controller_refuses_root_drift_before_dispatch():
    r = root()
    with patch.object(c, "owner_guard"), patch.object(c, "main_guard"), \
         patch.object(c, "root_comment", return_value={**r, "digest": "c" * 64}), \
         patch.object(c, "api") as api, pytest.raises(core.Refusal, match="root command drift"):
        c.dispatch(r)
    api.assert_not_called()


def test_controller_chains_only_verified_progress():
    with patch.object(c, "dispatch", side_effect=[456, 457]) as dispatch, \
         patch.object(c, "receive", side_effect=[receipt(), receipt(36, True)]) as receive:
        assert c.execute(root())["status"] == "STOCK_DONE"
    assert dispatch.call_count == receive.call_count == 2


def test_controller_refuses_stagnation():
    with patch.object(c, "dispatch", side_effect=[456, 457]) as dispatch, \
         patch.object(c, "receive", return_value=receipt()), \
         pytest.raises(core.Refusal, match="no verified progress"):
        c.execute(root())
    assert dispatch.call_count == 2


def test_controller_waits_only_for_known_reset():
    deferred = {"status": "STOCK_RATE_DEFERRED", "rate_reset_at": 2000}
    with patch.object(c, "dispatch", side_effect=[456, 457]), \
         patch.object(c, "receive", side_effect=[deferred, receipt(36, True)]), \
         patch.object(c.time, "time", return_value=1000), \
         patch.object(c.time, "sleep") as sleep:
        assert c.execute(root())["status"] == "STOCK_DONE"
    sleep.assert_called_once_with(1005)


def test_controller_no_retry_on_failed_run():
    with patch.object(c, "dispatch", return_value=456) as dispatch, \
         patch.object(c, "receive", side_effect=core.Refusal("writer not successful")), \
         pytest.raises(core.Refusal, match="writer not successful"):
        c.execute(root())
    dispatch.assert_called_once()


def test_controller_accepts_done_journal_only_progress():
    previous = receipt(36)
    previous["results"][0]["pending"] = 0
    c.progress(receipt(36, True), root(), previous)


def test_controller_receipt_binds_root_authority():
    r = root()
    row = {**receipt(), "root_comment_id": r["id"], "root_sha256": r["digest"],
           "main_sha": r["main"], "delegated_authority": {
               "id": core.OWNER_ID, "login": "pzia", "mode": r["mode"]}}
    import json
    log = "delegated\\t" + c.STEP + "\\t2026-12-02T00:00:00Z " + json.dumps(row)
    assert c.receive_log(log, r) == row
    with pytest.raises(core.Refusal, match="root receipt drift"):
        c.receive_log(log, {**r, "digest": "0" * 64})
