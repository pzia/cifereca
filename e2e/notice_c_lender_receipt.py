"""Closed public evidence for the synthetic #8668 GTK lender probe.

Never publish a traceback, label, credential, path or arbitrary child output.
The ordinary book-detail verdict remains independent of this receipt.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re

PREFIX = "CIFERECA_GTK_LENDER_MATRIX:"


def _expected():
    return {
        family: {
            "cases": 63,
            "mapped_cta": {surface: 14 for surface in ("search", "recommendations", "online")},
            "cancelled_dialogs": 6,
            "guards": ["stable", "selection", "route", "group", "removed", "disconnect"],
            "simulated_online_responses": 21,
            "supplier_calls": 0,
            "borrow_submissions": 0,
            "xtest_cancellations": {surface: 2 for surface in ("search", "recommendations", "online")},
            "xtest_stable_confirmation_cancelled": True,
        }
        for family in ("two_profiles", "one_profile_two_accounts")
    }


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _source_lines(stderr: str, source: Path) -> list[int]:
    """Publish only reviewed source coordinates, not exception messages."""
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
        permitted = {node.lineno for node in ast.walk(tree)
                     if isinstance(node, (ast.stmt, ast.expr))}
        pattern = r'(?m)^  File "' + re.escape(str(source.resolve())) + r'", line ([0-9]{1,5}), in [^\n]+$'
        lines = [int(value) for value in re.findall(pattern, stderr)]
        return [line for line in lines if line in permitted][-4:]
    except (OSError, ValueError, UnicodeError, RecursionError, SyntaxError):
        return []


def lender_matrix_receipt(stdout: str, stderr: str, sha: str, source: Path) -> dict:
    """Validate complete denominators before reconstructing a public receipt."""
    if type(sha) is not str or re.fullmatch(r"[0-9a-f]{40}", sha) is None:
        raise ValueError("invalid checkout SHA")
    result = {"schema": "cifereca.gtk-lender-matrix/1", "git_sha": sha}
    matches = [line[len(PREFIX):] for line in stdout.splitlines() if line.startswith(PREFIX)]
    expected = _expected()
    if len(matches) == 1 and len(matches[0]) <= 4096:
        try:
            actual = json.loads(matches[0], object_pairs_hook=_unique_object)
            # Canonical JSON also distinguishes boolean/float values from integers.
            if json.dumps(actual, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True):
                return {**result, "status": "PASS", "families": expected}
        except (ValueError, TypeError, RecursionError):
            pass
    return {**result, "status": "FAIL",
            "reason": "missing_receipt" if not matches else "invalid_receipt",
            "source_lines": _source_lines(stderr, source)}

# Process status is independent of the child's claims. A native crash or a
# timeout cannot be mistaken for an assertion, or a stale success receipt.
_STAGES = frozenset({
    "imports", "imports_complete", "application", "seed", "window", "ranking",
    "recommendations_setup", "roster", "search", "recommendations", "online",
    "guard_stable", "guard_selection", "guard_route", "guard_group",
    "guard_removed", "guard_disconnect", "final_checks", "complete",
})


def lender_process_receipt(stdout: str, stderr: str, sha: str, source: Path,
                           returncode: int | None) -> dict:
    receipt = lender_matrix_receipt(stdout, stderr, sha, source)
    stages = [value for value in re.findall(
        r"(?m)^CIFERECA_GTK_LENDER_STAGE:([a-z_]+)$", stdout
    ) if value in _STAGES]
    receipt["last_stage"] = stages[-1] if stages else "not_observed"
    if type(returncode) is int and -255 <= returncode <= 255:
        receipt["process_exit"] = returncode
    else:
        receipt["process_exit"] = None
    if returncode != 0:
        if receipt["status"] == "PASS":
            receipt.pop("families")
            receipt["status"] = "FAIL"
            receipt["reason"] = "nonzero_after_receipt"
            receipt["source_lines"] = []
        receipt["process_failure"] = (
            "timeout" if returncode is None else "nonzero_exit"
        )
    if receipt["status"] == "FAIL":
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"))
            permitted = {n.lineno for n in ast.walk(tree)
                         if isinstance(n, (ast.stmt, ast.expr))}
            marked = [int(value) for value in re.findall(
                r"(?m)^CIFERECA_GTK_LENDER_FAILURE_LINE:([0-9]{1,5})$", stdout
            )]
            lines = [line for line in marked if line in permitted]
            if lines:
                receipt["source_lines"] = lines[-4:]
        except (OSError, ValueError, UnicodeError, RecursionError, SyntaxError):
            pass
    return receipt
