#!/usr/bin/env python3
"""Synthetic-only GTK evidence. Never generates a human review verdict."""
import argparse
import ast
import hashlib
from io import BytesIO
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

import bnf_private_review as bnf
import notice_c_private_review as generic
from notice_c_private_capture import CaptureError, MATRIX, ROOT, clean_head
from notice_c_private_final_receipt import native_aba_report
from notice_c_native_readability import FAILURE_CODES


class MatrixFailure(CaptureError):
    """Only internal fixed matrix labels may be exposed."""

    def __init__(self, case, diagnostic=None):
        super().__init__(case)
        self.diagnostic = diagnostic or {}


def pixel_digest(raw, expected_sha):
    """Hash decoded RGB samples, never PNG metadata or compression."""
    from PIL import Image
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise CaptureError("capture changed after validation")
    try:
        with Image.open(BytesIO(raw)) as image:
            image.load()
            return hashlib.sha256(image.convert("RGB").tobytes()).hexdigest()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise CaptureError("invalid decoded capture") from exc


def capture_pixel_digest(root, row, family):
    mode, width, stage = row["appearance"], row["width"], row["stage"]
    if mode not in ("light", "dark") or width not in ("1366", "1600"):
        raise CaptureError("invalid capture identity")
    if family == "generic" and stage in generic.STAGES:
        path = root / mode / f"book-detail-{width}" / (stage + ".png")
        raw = generic.read_regular(path, 16 * 1024 * 1024)
    elif family == "bnf" and stage in bnf.STAGES:
        path = bnf.capture_folder(root, mode, int(width)) / (stage + ".png")
        raw = bnf.read_regular(path, 16 * 1024 * 1024)
    else:
        raise CaptureError("invalid capture stage")
    return pixel_digest(raw, row["sha256"])


def verify_theme_pairs(rows, root, family):
    """Reject identical light/dark pixels for the same stage and geometry."""
    pairs = {}
    for row in rows:
        key = (row["width"], row["stage"])
        mode = row["appearance"]
        file_digest = row["sha256"]
        if mode not in ("light", "dark") or not re.fullmatch("[0-9a-f]{64}", file_digest):
            raise CaptureError("invalid capture identity")
        pair = pairs.setdefault(key, {})
        if mode in pair:
            raise CaptureError("duplicate capture identity")
        pair[mode] = capture_pixel_digest(root, row, family)
    if not pairs or any(set(pair) != {"light", "dark"} or
                        pair["light"] == pair["dark"] for pair in pairs.values()):
        raise CaptureError("missing or identical theme pair")


def route_title_keys():
    return tuple(f"synthetic_title_00-notice-c-{route}-{variant}-{phase}"
                 for phase in ("cold", "offline") for route in generic.ROUTES
                 for variant in ("list", "detail"))


def borrower_title_keys():
    return tuple(f"synthetic_title_12-c-{route}-{variant}-{phase}"
                 for phase in ("cold", "offline") for route in ("loans", "history")
                 for variant in ("list", "detail"))


def closed_title_failure(report, sha):
    """Never relay arbitrary report text, exception text, or paths."""
    if (type(report) is not dict or report.get("git_sha") != sha
            or report.get("status") != "FAIL"):
        return {}
    failure = report.get("synthetic_title_failure")
    if type(failure) is not dict or set(failure) != {"stage", "code"}:
        return {}
    stage, code = failure["stage"], failure["code"]
    stages = {"00-search-detail-closed", *(
        key.removeprefix("synthetic_title_") for key in (*route_title_keys(), *borrower_title_keys()))}
    codes = {*FAILURE_CODES.values(), "other_assertion", "runtime"}
    if type(stage) is not str or type(code) is not str or stage not in stages or code not in codes:
        return {}
    return {"failed_title_stage": stage, "failed_title_code": code}


def closed_local_c_failure(report, sha):
    """Fixed synthetic phase and AST assertion coordinate; no raw diagnostics."""
    if (type(report) is not dict or report.get("git_sha") != sha
            or report.get("status") != "FAIL"):
        return {}
    stages = {
        "setup", "seed", "complete", "warm_n2_cold_n3", "distinct_c_shared_n3",
        "invalidated_n2_warm_n3", "epub_priority_cold", "epub_priority_warm",
        "epub_qualified_fallback", "catalogue_http_fallback", "postcommit_rebind",
        "preview_decode_repair", "native_epub_foreign", "native_epub_exact_setup",
        "native_epub_exact_search", "native_epub_exact_history",
        "native_epub_exact_search_list_late_aba",
        "native_epub_exact_search_detail_late_aba",
        "cold_project", "offline_project",
    }
    routes = ("library", "recent", "search", "loans", "history", "recommendations")
    stages.update(f"{phase}_{route}_{step}"
                  for phase in ("cold", "offline") for route in routes
                  for step in ("route", "list", "detail"))
    stages.update(f"offline_{route}_{variant}_late_aba" for route in routes
                  for variant in ("list", "detail"))
    stages.update(f"native_epub_{phase}_{route}" for phase in ("cold", "warm")
                  for route in ("library", "recent", "search"))
    stage = report.get("local_c_stage")
    if type(stage) is not str or stage not in stages:
        return {}
    result = {"failed_local_c_stage": stage}
    if stage == "native_epub_exact_search_detail_late_aba":
        observations = report.get("local_c_search_aba_observations")
        if type(observations) is dict:
            closed = {
                name: observations[name] for name in (
                    "holdings_success_before_replay",
                    "holdings_error_before_replay",
                    "holdings_success_late_replay",
                    "holdings_error_late_replay",
                    "holdings_replaced_header_during_replay",
                    "holdings_replaced_header_same_context",
                    "holdings_replaced_expected_header",
                    "header_same_before_replay",
                    "header_same_after_missing",
                    "header_same_after_source",
                    "mapped_header_same_after_idle",
                    "row_same_after_idle",
                    "restored_lease_same_after_idle",
                    "restored_lease_current_after_idle",
                    "retired_lease_current_after_idle",
                    "texture_same_after_idle",
                ) if type(observations.get(name)) is bool
            }
            if closed:
                result["failed_local_c_search_aba_observations"] = closed
    code = report.get("local_c_failure_code")
    if type(code) is not str or code not in {"assertion", "runtime"}:
        return result
    result["failed_local_c_code"] = code
    line = report.get("local_c_assertion_line")
    if code == "assertion" and type(line) is int:
        try:
            tree = ast.parse((ROOT / "e2e/notice_c_local_views_contract.py").read_text(
                encoding="utf-8"))
            permitted = {node.lineno for node in ast.walk(tree)
                         if isinstance(node, ast.Assert)}
            if line in permitted:
                result["failed_local_c_assertion_line"] = line
        except (OSError, ValueError, SyntaxError):
            pass
    return result


from bnf_matrix_diagnostics import closed_failure as closed_bnf_failure, closed_exit


def closed_generic_probe_failure(report, sha, scenario):
    """Classify an exact synthetic report, without copying its payload."""
    if scenario not in ("book-detail-1366", "book-detail-1600"):
        return {}
    width = int(scenario.rsplit("-", 1)[1])
    if (type(report) is not dict or report.get("git_sha") != sha
            or report.get("scenario") != "book-detail-gtk"
            or type(report.get("width")) is not int or report["width"] != width):
        return {"failed_generic_report_state": "identity_invalid"}
    status = report.get("status")
    if type(status) is not str or status not in ("FAIL", "RUNNING", "PASS"):
        return {"failed_generic_report_state": "status_invalid"}
    result = {"failed_generic_report_state": status}
    # A PASS report does not override the failed runner. It may indicate a
    # failure after capture; do not attach an old checkpoint to it.
    if status == "PASS":
        return result
    capture = report.get("capture_failure_phase")
    if type(capture) is str and capture in ("imagegrab", "display_geometry", "png_write"):
        result["failed_generic_capture_phase"] = capture
    try:
        tree = ast.parse((ROOT / "e2e/book_detail_probe.py").read_text(encoding="utf-8"))
        # Reuse the producer's reviewed literal vocabulary without importing GTK.
        for node in tree.body:
            if (isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "_PUBLIC_STAGE_CODES" for t in node.targets)
                    and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name) and node.value.func.id == "frozenset"
                    and len(node.value.args) == 1 and not node.value.keywords):
                allowed = ast.literal_eval(node.value.args[0])
                stage = report.get("public_stage")
                if type(allowed) in (list, tuple, set) and type(stage) is str and stage in allowed:
                    result["failed_generic_public_stage"] = stage
                break
        lines = {node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "later"}
        line = report.get("callback_line")
        if type(line) is int and line in lines:
            result["failed_generic_callback_line"] = line
    except (OSError, ValueError, SyntaxError, TypeError, RecursionError):
        pass
    return result


def closed_generic_runner_failure(target, scenario, returncode):
    """Separate the wrapper exit from the probe's already recorded exit."""
    if scenario not in ("book-detail-1366", "book-detail-1600"):
        return {}
    result = {"failed_generic_runner_summary": "unavailable"}
    code = closed_exit(returncode)
    if code is not None:
        result["failed_generic_runner_exit"] = code
    try:
        if target.is_symlink():
            return result
        rows = json.loads(generic.read_regular(target / "summary.json", 1024 * 1024))
    except (generic.ReviewError, OSError, ValueError, RecursionError):
        return result
    result["failed_generic_runner_summary"] = "invalid"
    if (type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict
            or rows[0].get("scenario") != scenario):
        return result
    # Zero is not evidence of a failed probe. Keep the wrapper exit and
    # distinguish an inconsistent summary instead of guessing at its cause.
    code = closed_exit(rows[0].get("returncode"))
    if code is not None:
        result.update(failed_generic_runner_summary="observed", failed_generic_probe_exit=code)
    return result


def read_title_failure(target, scenario, sha):
    try:
        report = json.loads(generic.read_regular(target / scenario / "screen.json", 8 * 1024 * 1024))
        result = closed_title_failure(report, sha)
        if scenario.startswith("book-detail-"):
            result.update(closed_generic_probe_failure(report, sha, scenario))
            result.update(closed_local_c_failure(report, sha))
        elif scenario == "bnf-covers-1366":
            result.update(closed_bnf_failure(report, sha))
        return result
    except (generic.ReviewError, OSError, ValueError, RecursionError):
        if scenario == "bnf-covers-1366":
            return {"failed_bnf_reason": "report_unavailable"}
        if scenario in ("book-detail-1366", "book-detail-1600"):
            return {"failed_generic_report_state": "unavailable"}
        return {}


def verify_native_titles(root, sha):
    for theme, width in MATRIX:
        for folder, reader, keys in (
            (root / "generic" / theme / f"book-detail-{width}", generic.read_regular,
             ("synthetic_native_title_readable", *route_title_keys())),
            (bnf.capture_folder(root / "bnf", theme, width), bnf.read_regular,
             ("synthetic_native_title_0", "synthetic_native_title_1", *borrower_title_keys())),
        ):
            report = json.loads(reader(folder / "screen.json", 8 * 1024 * 1024))
            if (type(report) is not dict or report.get("git_sha") != sha
                    or report.get("status") != "PASS"
                    or type(report.get("checks")) is not dict
                    or not all(report["checks"].get(key) is True for key in keys)):
                raise CaptureError("missing native title witness")


def verify(root, sha):
    first, gf = generic.verify_captures(root / "generic", sha)
    second, bf = bnf.inventory(root / "bnf", sha)
    for theme, width in MATRIX:
        native_aba_report(root / "generic" / theme /
                          f"book-detail-{width}" / "screen.json", sha=sha)
    if len(first) != 128 or len(second) != 96 or clean_head() != sha:
        raise CaptureError("incomplete synthetic matrix")
    if not all(type(value) is str and re.fullmatch("[0-9a-f]{64}", value)
               for value in (gf, bf)):
        raise CaptureError("invalid matrix fingerprint")
    verify_native_titles(root, sha)
    verify_theme_pairs(first, root / "generic", "generic")
    verify_theme_pairs(second, root / "bnf", "bnf")
    return dict(status="SYNTHETIC_GTK_MATRIX_VERIFIED", git_sha=sha,
                capture_count=224, native_aba_surfaces_per_configuration=12,
                generic_fingerprint=gf, bnf_fingerprint=bf,
                human_visual_review=False)


def run(python, expected_sha):
    sha = clean_head()
    if sha != expected_sha:
        raise CaptureError("wrong expected checkout")
    old = os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix="synthetic-4980-") as tmp:
            root = Path(tmp)
            for theme, width in MATRIX:
                for family, scenario, extra, target in (
                    ("generic", f"book-detail-{width}", ["--synthetic-matrix"],
                     root / "generic" / theme),
                    ("bnf", "bnf-covers-1366", ["--bnf-width", str(width), "--synthetic-matrix"],
                     root / "bnf" / theme / str(width)),
                ):
                    target.mkdir(parents=True, exist_ok=True)
                    if clean_head() != sha:
                        raise CaptureError("checkout changed")
                    result = subprocess.run(
                        [python, str(ROOT / "e2e/run.py"), "--scenario", scenario,
                         "--appearance", theme, "--out", str(target),
                         "--python", python, *extra],
                        cwd=ROOT, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, timeout=180, check=False)
                    if result.returncode:
                        diagnostic = read_title_failure(target, scenario, sha)
                        diagnostic.update(closed_generic_runner_failure(target, scenario, result.returncode))
                        raise MatrixFailure(f"{family}_{theme}_{width}", diagnostic)
            return verify(root, sha)
    finally:
        os.umask(old)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--expected-sha", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.python, args.expected_sha)))
    except MatrixFailure as exc:
        allowed = {f"{family}_{theme}_{width}" for theme, width in MATRIX
                   for family in ("generic", "bnf")}
        code = str(exc) if str(exc) in allowed else "unknown"
        print(json.dumps(dict(status="SYNTHETIC_GTK_MATRIX_REFUSED", failed_case=code,
                              **exc.diagnostic)))
        return 1
    except (CaptureError, generic.ReviewError, OSError, ValueError,
            subprocess.SubprocessError):
        print('{"status":"SYNTHETIC_GTK_MATRIX_REFUSED"}')
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
