"""#8776: shipped canonical cleanup is enabled with operation-level guards."""
from __future__ import annotations

import json
from pathlib import Path

from cifereca.plugins.manager import _MAINTENANCE_SAFETY_HOLDS


_MANIFEST = Path(__file__).resolve().parents[1] / "cifereca-plugin.json"


def _plugins():
    return {
        row["id"]: row
        for row in json.loads(_MANIFEST.read_text(encoding="utf-8"))["plugins"]
    }


def test_destructive_duplicate_cleanup_is_enabled_in_shipped_package():
    plugins = _plugins()
    cleanup = plugins["maintenance.cleanup.duplicates"]
    recovery = plugins["maintenance.cleanup.duplicates.recover"]

    assert cleanup["enabled_by_default"] is True
    assert cleanup["type"] == "maintenance.tool"
    assert "#8776" in cleanup["help_text"]
    assert "confirmation explicite" in cleanup["help_text"]
    assert "Suspendu" not in cleanup["help_text"]
    assert "#4496" not in cleanup["help_text"]
    assert recovery["enabled_by_default"] is True
    assert recovery["entrypoint"] != cleanup["entrypoint"]


def test_canonical_cleanup_is_not_manager_held_and_legacy_holds_remain():
    plugins = _plugins()
    cleanup_id = "maintenance.cleanup.duplicates"
    recovery_id = "maintenance.cleanup.duplicates.recover"
    assert cleanup_id not in _MAINTENANCE_SAFETY_HOLDS
    assert recovery_id not in _MAINTENANCE_SAFETY_HOLDS
    assert plugins[cleanup_id]["enabled_by_default"] is True
    assert _MAINTENANCE_SAFETY_HOLDS["maintenance.repair.naming"] == "#3185"
    assert _MAINTENANCE_SAFETY_HOLDS["core.maintenance.cache"] == "#3996"
