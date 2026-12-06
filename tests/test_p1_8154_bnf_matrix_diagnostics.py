"""Closed diagnostics for the BnF synthetic matrix, not a product receipt."""
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "e2e"))
from bnf_matrix_diagnostics import STAGES, closed_failure, restart_failure
import notice_c_automated_receipt as receipt

SHA = "a" * 40


def test_literal_probe_checkpoints_are_admitted():
    for name in ("bnf_cover_probe.py", "loan_embedded_conflict_contract.py"):
        tree = ast.parse((ROOT / "e2e" / name).read_text(encoding="utf-8"))
        stages = {node.args[0].value for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                  and node.func.id in ("await_condition", "checkpoint", "conflict_checkpoint")
                  and node.args and isinstance(node.args[0], ast.Constant)
                  and type(node.args[0].value) is str}
        assert stages <= STAGES
    assert {"borrower_c_cold_loans_list", "borrower_c_offline_history_detail",
            "borrower_advisory_stale_delivery", "exact_loan_reselection_1"} <= STAGES


@pytest.mark.parametrize("stage", sorted(STAGES))
@pytest.mark.parametrize("status", ["FAIL", "RUNNING"])
def test_closed_checkpoints(stage, status):
    report = dict(git_sha=SHA, status=status, last_stage=stage,
                  bnf_phase="cold", error="PRIVATE_TOKEN")
    assert closed_failure(report, SHA) == dict(
        failed_bnf_stage=stage, failed_bnf_report_status=status,
        failed_bnf_phase="cold")


@pytest.mark.parametrize("bad", [None, [], {}, True, "PRIVATE_TOKEN"])
def test_untrusted_fields_never_exported(bad):
    report = dict(git_sha=SHA, status="FAIL", last_stage=bad,
                  bnf_phase=bad, bnf_failure_reason=bad, bnf_child_exit=bad)
    assert closed_failure(report, SHA) == dict(
        failed_bnf_report_status="FAIL", failed_bnf_reason="checkpoint_unrecognized")
    assert closed_failure(report, "b" * 40) == {
        "failed_bnf_reason": "report_identity_invalid"}


@pytest.mark.parametrize("reason", ["child_exit", "child_timeout", "child_runtime",
                                    "child_receipt_invalid"])
def test_restart_refuses_stale_pass(reason):
    report = dict(git_sha=SHA, status="PASS", last_stage="first_detail")
    second = dict(git_sha=SHA, status="RUNNING", last_stage="borrower_c_cold_loans_list",
                  error="PRIVATE_TOKEN")
    assert restart_failure(report, reason, second, -15) is report
    assert closed_failure(report, SHA) == dict(
        failed_bnf_report_status="FAIL", failed_bnf_stage="borrower_c_cold_loans_list",
        failed_bnf_phase="restart", failed_bnf_reason=reason,
        failed_bnf_child_exit=-15)


def test_missing_or_foreign_restart_report(tmp_path):
    report = dict(git_sha=SHA, status="PASS")
    assert closed_failure(report, SHA) == {"failed_bnf_reason": "report_not_failure"}
    restart_failure(report, "child_timeout",
                    dict(git_sha="b" * 40, status="FAIL", last_stage="first_detail"), True)
    assert closed_failure(report, SHA) == dict(
        failed_bnf_report_status="FAIL", failed_bnf_phase="restart",
        failed_bnf_stage="canonical_epub_interprocess_restart",
        failed_bnf_reason="child_timeout")
    assert receipt.read_title_failure(tmp_path, "bnf-covers-1366", SHA) == {
        "failed_bnf_reason": "report_unavailable"}
    assert receipt.read_title_failure(tmp_path, "book-detail-1366", SHA) == {
        "failed_generic_report_state": "unavailable"}


@pytest.mark.parametrize("reason", ["predicate_timeout", "callback_exception"])
def test_closed_wait_failure(reason):
    report = dict(git_sha=SHA, status="FAIL", last_stage="first_detail",
                  bnf_phase="cold", bnf_wait_failure=reason)
    assert closed_failure(report, SHA)["failed_bnf_wait_failure"] == reason
    restart_failure(report, "child_timeout")
    assert "failed_bnf_wait_failure" not in closed_failure(report, SHA)


@pytest.mark.parametrize("bad", [None, [], {}, True, "PRIVATE_TOKEN"])
def test_wait_failure_rejects_untrusted_values(bad):
    report = dict(git_sha=SHA, status="FAIL", last_stage="first_detail",
                  bnf_wait_failure=bad)
    assert "failed_bnf_wait_failure" not in closed_failure(report, SHA)


@pytest.mark.parametrize("stop", range(6))
def test_first_detail_observation_preserves_short_circuit(stop):
    from bnf_matrix_diagnostics import FIRST_DETAIL_KEYS, observe_first_detail
    calls = []
    def predicate(i):
        calls.append(i)
        return i != stop
    report = dict(git_sha=SHA, status="FAIL", last_stage="first_detail", bnf_phase="cold")
    assert observe_first_detail(report, tuple(lambda i=i: predicate(i) for i in range(5))) is (stop == 5)
    assert calls == list(range(min(stop + 1, 5)))
    expected = {FIRST_DETAIL_KEYS[i]: i != stop for i in calls}
    import json
    report = json.loads(json.dumps(report, sort_keys=True))
    assert closed_failure(report, SHA)["failed_bnf_first_detail_observations"] == expected
    restart_failure(report, "child_timeout")
    assert "failed_bnf_first_detail_observations" not in closed_failure(report, SHA)


@pytest.mark.parametrize("bad", [{"widget": 1}, {"private": True}, {"widget": False, "identity": True}, {"identity": False}])
def test_first_detail_observations_reject_invalid_prefix(bad):
    report = dict(git_sha=SHA, status="FAIL", last_stage="first_detail", bnf_phase="cold", bnf_first_detail_observations=bad)
    assert "failed_bnf_first_detail_observations" not in closed_failure(report, SHA)
