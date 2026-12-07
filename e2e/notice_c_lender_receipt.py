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
