"""The synthetic GTK probe's public receipt is complete and closed."""
import json

import pytest

from e2e.notice_c_lender_receipt import PREFIX, _expected, lender_matrix_receipt

SHA = "a" * 40


def test_exact_receipt(tmp_path):
    receipt = lender_matrix_receipt(PREFIX + json.dumps(_expected()), "private", SHA, tmp_path / "probe.py")
    assert receipt == {"schema": "cifereca.gtk-lender-matrix/1", "git_sha": SHA,
                       "status": "PASS", "families": _expected()}


@pytest.mark.parametrize("mutation", ["missing", "bool", "float", "short", "extra", "duplicate", "guards", "calls", "xtest", "xtest_stable"])
def test_reject_incomplete_or_untrusted_receipt(tmp_path, mutation):
    value = _expected()
    family = value["two_profiles"]
    if mutation == "missing":
        value.pop("one_profile_two_accounts")
    elif mutation == "bool":
        family["supplier_calls"] = False
    elif mutation == "float":
        family["cases"] = 63.0
    elif mutation == "short":
        family["mapped_cta"]["online"] = 13
    elif mutation == "extra":
        family["private"] = "secret"
    elif mutation == "guards":
        family["guards"].pop()
    elif mutation == "calls":
        family["borrow_submissions"] = 1
    elif mutation == "xtest":
        family["xtest_cancellations"]["recommendations"] = 1
    elif mutation == "xtest_stable":
        family["xtest_stable_confirmation_cancelled"] = False
    line = PREFIX + json.dumps(value)
    if mutation == "duplicate":
        line += "\n" + line
    receipt = lender_matrix_receipt(line, "private secret", SHA, tmp_path / "probe.py")
    assert receipt == {"schema": "cifereca.gtk-lender-matrix/1", "git_sha": SHA,
                       "status": "FAIL", "reason": "invalid_receipt", "source_lines": []}


def test_failure_exposes_only_exact_source_coordinates(tmp_path):
    source = tmp_path / "probe.py"
    source.write_text("def run():\n    assert False\n", encoding="utf-8")
    stderr = (f'  File "{source}", line 2, in run\n    private account\n'
              f'  File "{source}", line 999, in run\n'
              '  File "/private/probe.py", line 1, in secret\nAssertionError: private value')
    assert lender_matrix_receipt("", stderr, SHA, source) == {
        "schema": "cifereca.gtk-lender-matrix/1", "git_sha": SHA,
        "status": "FAIL", "reason": "missing_receipt", "source_lines": [2]}


def test_reject_duplicate_json_keys(tmp_path):
    raw = json.dumps(_expected()).replace('"cases": 63', '"cases": 62, "cases": 63', 1)
    assert lender_matrix_receipt(PREFIX + raw, "", SHA, tmp_path / "probe.py")["status"] == "FAIL"


def test_reject_invalid_checkout(tmp_path):
    with pytest.raises(ValueError):
        lender_matrix_receipt(PREFIX + json.dumps(_expected()), "", "bad", tmp_path / "probe.py")

@pytest.mark.parametrize("exit_code", [1, 139, -11, None])
def test_process_failure_overrides_complete_child_receipt(tmp_path, exit_code):
    from e2e.notice_c_lender_receipt import lender_process_receipt
    raw = PREFIX + json.dumps(_expected()) + "\nCIFERECA_GTK_LENDER_STAGE:complete"
    result = lender_process_receipt(raw, "", SHA, tmp_path / "probe.py", exit_code)
    assert result["status"] == "FAIL"
    assert result["process_exit"] == exit_code
    assert result["last_stage"] == "complete"
    assert result["reason"] == "nonzero_after_receipt"
    assert "families" not in result


def test_process_checkpoints_and_lines_are_closed(tmp_path):
    from e2e.notice_c_lender_receipt import lender_process_receipt
    source = tmp_path / "probe.py"
    source.write_text("def run():\n    assert False\n", encoding="utf-8")
    raw = ("CIFERECA_GTK_LENDER_STAGE:window\n"
           "CIFERECA_GTK_LENDER_STAGE:private_value\n"
           "CIFERECA_GTK_LENDER_FAILURE_LINE:2\n"
           "CIFERECA_GTK_LENDER_FAILURE_LINE:999")
    result = lender_process_receipt(raw, "private text", SHA, source, 1)
    assert result["status"] == "FAIL"
    assert result["last_stage"] == "window"
    assert result["source_lines"] == [2]
    assert result["process_exit"] == 1
    assert "private" not in json.dumps(result)


def test_process_success_requires_complete_receipt(tmp_path):
    from e2e.notice_c_lender_receipt import lender_process_receipt
    source = tmp_path / "probe.py"
    assert lender_process_receipt("", "", SHA, source, 0)["status"] == "FAIL"
    result = lender_process_receipt(PREFIX + json.dumps(_expected()), "", SHA, source, 0)
    assert result["status"] == "PASS"
    assert result["families"] == _expected()
