#!/usr/bin/env python3
"""Refuse direct Storage mutations from GTK/CoreUI production code."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re

_WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+[A-Z]+\s+)?INTO|UPDATE\s+[A-Za-z_][A-Za-z0-9_]*"
    r"|DELETE\s+FROM|REPLACE\s+INTO|DROP\s+(?:TABLE|INDEX)|ALTER\s+TABLE)\b",
    re.IGNORECASE,
)


def _methods(tree: ast.AST) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    storage = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "Storage"
    )
    return {
        node.name: node for node in storage.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not (node.name.startswith("__") and node.name.endswith("__"))
    }


def _contains_write_sql(method: ast.AST) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _WRITE_SQL.search(node.value):
                return True
    return False


def storage_writer_names(storage_path: Path) -> frozenset[str]:
    tree = ast.parse(storage_path.read_text(encoding="utf-8"), filename=str(storage_path))
    methods = _methods(tree)
    writers = {name for name, method in methods.items() if _contains_write_sql(method)}
    changed = True
    while changed:
        changed = False
        for name, method in methods.items():
            if name in writers:
                continue
            for node in ast.walk(method):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "self"
                        and node.func.attr in writers):
                    writers.add(name)
                    changed = True
                    break
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "getattr"
                        and len(node.args) >= 2
                        and isinstance(node.args[0], ast.Name)
                        and node.args[0].id == "self"
                        and isinstance(node.args[1], ast.Constant)
                        and node.args[1].value in writers):
                    writers.add(name)
                    changed = True
                    break
    return frozenset(writers)


def _storage_reference(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in {"storage", "db", "sqlite", "connection"}
    if isinstance(node, ast.Attribute):
        return node.attr == "storage"
    if isinstance(node, ast.Subscript):
        return isinstance(node.value, ast.Name) and node.value.id == "scope"
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "getattr" and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)):
        return node.args[1].value == "storage"
    return False


def find_coreui_writes(root: Path, *, storage_path: Path | None = None) -> list[dict[str, object]]:
    storage_path = storage_path or root / "src/cifereca/storage.py"
    writers = storage_writer_names(storage_path)
    findings: set[tuple[str, int, str, str]] = set()
    for prefix in ("src/cifereca/gui", "src/cifereca/builtin_ui"):
        for path in sorted((root / prefix).rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (OSError, UnicodeError, SyntaxError) as exc:
                findings.add((relative, 0, "parse_error", type(exc).__name__))
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                function = node.func
                if isinstance(function, ast.Attribute):
                    if function.attr in writers:
                        findings.add((relative, node.lineno, "direct_storage_write", function.attr))
                    if function.attr == "_connect":
                        findings.add((relative, node.lineno, "private_storage_connection", function.attr))
                    if function.attr == "Storage":
                        findings.add((relative, node.lineno, "storage_instantiation", function.attr))
                    if function.attr in {"execute", "executescript"} and node.args:
                        sql = node.args[0]
                        if (isinstance(sql, ast.Constant) and isinstance(sql.value, str)
                                and _WRITE_SQL.search(sql.value)):
                            findings.add((relative, node.lineno, "direct_sql_write", function.attr))
                elif isinstance(function, ast.Name):
                    if function.id == "Storage":
                        findings.add((relative, node.lineno, "storage_instantiation", function.id))
                    if function.id == "getattr" and len(node.args) >= 2:
                        target, method = node.args[:2]
                        if isinstance(method, ast.Constant) and method.value in writers:
                            findings.add((relative, node.lineno, "direct_storage_write", str(method.value)))
                        elif not isinstance(method, ast.Constant) and _storage_reference(target):
                            findings.add((relative, node.lineno, "dynamic_storage_access", "getattr"))
    return [
        {"path": path, "line": line, "kind": kind, "method": method}
        for path, line, kind, method in sorted(findings)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        findings = find_coreui_writes(args.root)
    except (OSError, UnicodeError, SyntaxError, StopIteration) as exc:
        findings = [{"path": "src/cifereca/storage.py", "line": 0,
                     "kind": "inventory_error", "method": type(exc).__name__}]
    if args.json:
        print(json.dumps({"pass": not findings, "findings": findings}, ensure_ascii=False, sort_keys=True))
    else:
        for finding in findings:
            print(f"{finding['path']}:{finding['line']}: {finding['kind']}: {finding['method']}")
        print(f"CoreUI Storage boundary: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
