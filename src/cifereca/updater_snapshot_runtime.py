"""Explicit runtime smoke for restored #8771 snapshot fixtures."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import json
import os
from pathlib import Path

from .updater_snapshot import (
    _Budget, _absolute, _inventory, _technical_config_row,
    _validate_active_packages, _validate_managed_packages, validate_snapshot,
)


def _restored_rows(core: Path, plugins: Path, manifest: dict, python: Path | None,
                   technical: Path | None = None,
                   technical_file: Path | None = None) -> None:
    budget = _Budget()
    if _inventory(core, core=True, python=python, budget=budget) != manifest["trees"]["core"]:
        raise ValueError("snapshot_restored_core_mismatch")
    rows = _inventory(plugins, budget=budget)
    if rows != manifest["trees"]["plugins"]:
        raise ValueError("snapshot_restored_plugins_mismatch")
    _validate_active_packages(manifest["active_packages"], rows,
                              manifest.get("managed_packages"))
    if "managed_packages" in manifest:
        _validate_managed_packages(manifest["managed_packages"],
                                   manifest["active_packages"], rows)
    if technical is not None and technical_file is not None:
        raise ValueError("snapshot_restored_technical_mismatch")
    state = manifest.get("technical_config")
    if state is not None and state["exists"] is False:
        candidate = technical_file if technical_file is not None else technical
        if candidate is not None:
            try:
                os.stat(candidate, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError:
                raise ValueError("snapshot_restored_technical_mismatch") from None
            else:
                raise ValueError("snapshot_restored_technical_mismatch")
    if "technical" in manifest["trees"]:
        expected = manifest["trees"]["technical"]["plugins-state.json"]
        if technical_file is not None:
            if _technical_config_row(technical_file) != expected:
                raise ValueError("snapshot_restored_technical_mismatch")
        else:
            if technical is None or _inventory(
                    technical, budget=budget) != manifest["trees"]["technical"]:
                raise ValueError("snapshot_restored_technical_mismatch")
            if _technical_config_row(technical / "plugins-state.json") != expected:
                raise ValueError("snapshot_restored_technical_mismatch")


def _smoke_result(value) -> dict:
    if type(value) is not dict or set(value) not in (
            {"core_ready", "plugins_ready"},
            {"core_ready", "plugins_ready", "desktop_ready"}):
        raise ValueError("snapshot_runtime_smoke_result_invalid")
    if (value["core_ready"] is not True or value["plugins_ready"] is not True
            or ("desktop_ready" in value and type(value["desktop_ready"]) is not bool)):
        raise ValueError("snapshot_runtime_smoke_failed")
    return value


def smoke_restored_snapshot(snapshot: Path, core: Path, plugins: Path, *,
                            python: Path | None = None, technical: Path | None = None,
                            technical_file: Path | None = None,
                            smoke: Callable[[Path, Path], Mapping]) -> dict:
    """Smoke exact restored trees and return bounded evidence, never raw output.

    The caller supplies an isolated, time-bounded callback and owns its side effects.
    """
    if not callable(smoke):
        raise ValueError("snapshot_runtime_smoke_required")
    snapshot, core, plugins = (_absolute(path) for path in (snapshot, core, plugins))
    if technical is not None:
        technical = _absolute(technical)
    if technical_file is not None:
        technical_file = _absolute(technical_file)
    manifest = validate_snapshot(snapshot, python=python)
    qualification = manifest.get("qualification")
    if (not isinstance(qualification, dict) or qualification.get("mode") != "static"
            or type(qualification.get("enabled")) is not list
            or "active_packages" not in manifest):
        raise ValueError("snapshot_qualification_required")
    _restored_rows(core, plugins, manifest, python, technical, technical_file)
    try:
        raw_result = smoke(core, plugins)
    except Exception:
        raise ValueError("snapshot_runtime_smoke_failed") from None
    result = _smoke_result(raw_result)
    try:
        if validate_snapshot(snapshot, python=python) != manifest:
            raise ValueError("snapshot_runtime_mutation")
        _restored_rows(core, plugins, manifest, python, technical, technical_file)
    except ValueError:
        raise ValueError("snapshot_runtime_mutation") from None
    encoded = json.dumps(qualification, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    evidence = {
        "schema": 1,
        "snapshot": manifest["id"],
        "qualification_sha256": hashlib.sha256(encoded).hexdigest(),
        "enabled": list(qualification["enabled"]),
        "core_ready": True,
        "plugins_ready": True,
    }
    if "desktop_ready" in result:
        evidence["desktop_ready"] = result["desktop_ready"]
    return evidence
