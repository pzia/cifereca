from pathlib import Path
from types import SimpleNamespace as NS
from zipfile import ZipFile
import json

from cifereca.gui.search_personalization_contribution import contribution_enabled
from cifereca.plugin_api.contracts import capability_name_valid
from cifereca.plugin_api.search_preferences import SEARCH_PREFERENCES_CAPABILITY as CAPABILITY
from scripts.plugin_packaging import build_plugin_zip


def test_declarative_contribution_requires_unique_ready_enabled_capability():
    descriptor = NS(id="independent", package_id="independent.package",
                    entrypoint=None, capabilities=(CAPABILITY,))
    status = NS(state="ready", enabled=True, descriptor=descriptor)
    candidates = [status]
    manager = NS(candidates=lambda category: candidates if category == "meta.bundle" else [])
    assert contribution_enabled(manager)
    for field, rejected in (("enabled", False), ("state", "degraded")):
        old = getattr(status, field)
        setattr(status, field, rejected)
        assert not contribution_enabled(manager)
        setattr(status, field, old)
    for field, rejected in (("entrypoint", "unsafe:PLUGIN"), ("capabilities", ())):
        old = getattr(descriptor, field)
        setattr(descriptor, field, rejected)
        assert not contribution_enabled(manager)
        setattr(descriptor, field, old)
    candidates.append(status)
    assert not contribution_enabled(manager)
    assert not contribution_enabled(None)


def test_source_package_uses_public_canonical_capability_and_inventory(tmp_path):
    root = Path(__file__).resolve().parents[1]
    package = root / "src/plugins/search-preferences"
    manifest = json.loads((package / "cifereca-plugin.json").read_text())
    descriptor, = manifest["plugins"]
    assert capability_name_valid(CAPABILITY)
    assert descriptor["capabilities"] == [CAPABILITY]
    assert descriptor["type"] == "meta.bundle"
    assert "entrypoint" not in descriptor
    inventory = json.loads((root / "src/cifereca/plugin-release.json").read_text())
    assert inventory["packages"][manifest["package"]["id"]]["version"] == manifest["package"]["version"]
    archive = build_plugin_zip(package, tmp_path / "dist")
    with ZipFile(archive) as zipped:
        assert any(name.endswith("cifereca-plugin.json") for name in zipped.namelist())
