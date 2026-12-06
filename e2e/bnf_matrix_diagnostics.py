"""Closed synthetic BnF diagnostic vocabulary; no GTK or private payloads."""

STAGES = frozenset({
    "startup", "global_button_visible", "search_results",
    "two_distinct_list_covers", "first_detail", "second_detail",
    "missing_placeholder", "search_late_detail_rebind",
    "search_cover_other_selection", "search_exact_cover_after_return",
    "two_exact_loan_list_covers", "first_loan_detail_cover",
    "second_loan_detail_cover", "loan_missing_cover_placeholder",
    "remote_loan_image_without_source_thumbnail", "remote_loan_detail_cover",
    "embedded_loan_list_over_remote", "embedded_loan_detail_over_remote",
    "embedded_loan_list_over_supplier", "embedded_loan_detail_over_supplier",
    "late_library_loan_list_cover", "late_library_loan_detail_cover",
    "exact_loan_reselection_0", "exact_loan_reselection_1",
    "embedded_conflict_setup", "embedded_conflict_initial_paint",
    "embedded_conflict_publish", "embedded_conflict_placeholder",
    "embedded_conflict_validate", "embedded_conflict_restore",
    "embedded_conflict_recovered", "embedded_conflict_validate_recovery",
    "canonical_loan_document_publish", "canonical_loan_document_painted",
    "canonical_epub_fixture", "canonical_epub_publish_cold",
    "canonical_epub_cold_painted", "canonical_epub_verify_pixels",
    "canonical_epub_revoked", "canonical_loan_document_restored",
    "canonical_epub_interprocess_restart", "borrower_c_setup",
    "borrower_c_seed", "borrower_c_complete",
    *(f"borrower_c_{phase}_{stage}" for phase in ("cold", "offline")
      for stage in ("project", "publish", "loans_list", "loans_detail",
                    "history_list", "history_detail")),
    *(f"borrower_advisory_{phase}_{stage}" for phase in ("normal", "stale")
      for stage in ("setup", "render", "map", "click", "delivery", "result", "complete")),
})
REASONS = ("child_exit", "child_timeout", "child_runtime", "child_receipt_invalid")


FIRST_DETAIL_KEYS = ("widget", "identity", "mapped", "source", "paintable")


def observe_first_detail(report, predicates):
    observations = {}
    report["bnf_first_detail_observations"] = observations
    for key, predicate in zip(FIRST_DETAIL_KEYS, predicates, strict=True):
        observations[key] = bool(predicate())
        if not observations[key]:
            return False
    return True


def closed_stage(value):
    return value if type(value) is str and value in STAGES else None


def closed_exit(value):
    return value if type(value) is int and -255 <= value <= 255 and value else None


def restart_failure(report, reason, restarted=None, returncode=None):
    """Retain the first receipt privately, but never leave a stale PASS."""
    if reason not in REASONS:
        raise ValueError("invalid restart reason")
    report["status"] = "FAIL"
    report["bnf_phase"] = "restart"
    report["bnf_failure_reason"] = reason
    report["last_stage"] = "canonical_epub_interprocess_restart"
    report.pop("synthetic_title_failure", None)
    report.pop("bnf_wait_failure", None)
    report.pop("bnf_first_detail_observations", None)
    if (type(restarted) is dict and restarted.get("git_sha") == report.get("git_sha")
            and restarted.get("status") in ("FAIL", "RUNNING")):
        stage = closed_stage(restarted.get("last_stage"))
        if stage is not None:
            report["last_stage"] = stage
    code = closed_exit(returncode)
    if code is not None:
        report["bnf_child_exit"] = code
    else:
        report.pop("bnf_child_exit", None)
    return report


def closed_failure(report, sha):
    """Publish only fixed labels, exact-SHA status and bounded exit codes."""
    if type(report) is not dict or report.get("git_sha") != sha:
        return {"failed_bnf_reason": "report_identity_invalid"}
    status = report.get("status")
    if status not in ("FAIL", "RUNNING"):
        return {"failed_bnf_reason": "report_not_failure"}
    result = {"failed_bnf_report_status": status}
    stage = closed_stage(report.get("last_stage"))
    if stage is None:
        result["failed_bnf_reason"] = "checkpoint_unrecognized"
    else:
        result["failed_bnf_stage"] = stage
    phase = report.get("bnf_phase")
    if phase in ("cold", "restart"):
        result["failed_bnf_phase"] = phase
    reason = report.get("bnf_failure_reason")
    if reason in REASONS:
        result["failed_bnf_reason"] = reason
    observations = report.get("bnf_first_detail_observations")
    if stage == "first_detail" and phase == "cold" and type(observations) is dict:
        keys = FIRST_DETAIL_KEYS[:len(observations)]
        if (keys and set(observations) == set(keys)
                and all(type(observations[key]) is bool for key in keys)
                and all(observations[key] for key in keys[:-1])):
            result["failed_bnf_first_detail_observations"] = {key: observations[key] for key in keys}
    wait_failure = report.get("bnf_wait_failure")
    if type(wait_failure) is str and wait_failure in ("predicate_timeout", "callback_exception"):
        result["failed_bnf_wait_failure"] = wait_failure
    code = closed_exit(report.get("bnf_child_exit"))
    if code is not None:
        result["failed_bnf_child_exit"] = code
    return result
