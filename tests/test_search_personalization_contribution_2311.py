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


def test_real_bundle_install_disable_enable_revokes_registry_receipt(tmp_path):
    from cifereca.plugins import PackageStore, PluginStateStore
    from cifereca.plugins.manager import PluginManager
    from cifereca.gui.search_personalization_contribution import (
        SearchPersonalizationContribution, personalization_current,
    )
    from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
    from unittest.mock import patch

    root = Path(__file__).resolve().parents[1]
    archive = build_plugin_zip(root / "src/plugins/search-preferences", tmp_path / "dist")
    manager = PluginManager(
        package_store=PackageStore(tmp_path / "packages"),
        state_store=PluginStateStore(tmp_path / "state.json"),
    )
    try:
        manager.install(archive)
        assert contribution_enabled(manager)
        candidate, = [status for status in manager.candidates("meta.bundle")
                      if CAPABILITY in status.descriptor.capabilities]
        assert manager.service(candidate.descriptor.id) is None
        contribution = SearchPersonalizationContribution(None, None, manager)
        contribution.registry_generation = manager.registry_generation
        scope = ConsultationScope(ConsultationKind.PROFILE, "A")
        service = object()
        witness = (service, 1, "A", 2, 3, scope, frozenset({"A"}))
        window = NS(plugin_manager=manager, _search_generation=7,
                    _search_personalization_contribution=contribution,
                    _search_personalization_witness=(witness, 7, contribution))
        with patch("cifereca.gui.library_refresh._library_scope", return_value=witness):
            assert personalization_current(window, contribution)
            initial = manager.registry_generation
            manager.set_enabled(candidate.descriptor.id, False)
            assert manager.registry_generation > initial
            assert not contribution_enabled(manager)
            assert not personalization_current(window, contribution)
            disabled = manager.registry_generation
            manager.set_enabled(candidate.descriptor.id, True)
            assert manager.registry_generation > disabled
            assert contribution_enabled(manager)
            assert not personalization_current(window, contribution)
    finally:
        manager.close()


def test_bounded_search_port_passes_real_window_not_proxy(monkeypatch):
    from cifereca.gui.search_host_port import SearchRunPort
    from cifereca.gui import search_personalization_contribution as module
    window = NS()
    port = SearchRunPort(window)
    token = object()
    calls = []
    def begin(owner):
        calls.append(("begin", owner))
        return token
    def admit(owner, receipt):
        calls.append(("admit", owner, receipt))
    monkeypatch.setattr(module, "begin_personalization", begin)
    monkeypatch.setattr(module, "admit_personalization", admit)
    assert port.begin_search_personalization() is token
    port.admit_search_personalization(token)
    assert calls == [("begin", window), ("admit", window, token)]


def test_strict_toggle_clears_selection_before_render_without_reselecting(monkeypatch):
    from cifereca.gui import search_personalization_contribution as module
    events = []
    selection = NS(set_selected=lambda index: events.append(("selection", index)))
    page = NS(selection=selection)
    contribution = NS(strict=False)
    window = NS(search_page=page,
                _render_search_results=lambda: events.append(("render", contribution.strict)),
                _sync_search_detail_after_results=lambda: events.append(("sync",)))
    monkeypatch.setattr(module, "personalization_current", lambda owner, value: True)
    module.apply_strict_toggle(window, contribution, True)
    module.apply_strict_toggle(window, contribution, False)
    assert events == [
        ("selection", 0xFFFFFFFF), ("render", True), ("sync",),
        ("selection", 0xFFFFFFFF), ("render", False), ("sync",),
    ]


def test_strict_toggle_aborts_after_synchronous_owner_revocation(monkeypatch):
    from cifereca.gui import search_personalization_contribution as module
    live = [True]
    contribution = NS(strict=False)
    def retire(_index):
        live[0] = False
    def forbidden():
        raise AssertionError("retired owner must not render")
    window = NS(search_page=NS(selection=NS(set_selected=retire)),
                _render_search_results=forbidden, _sync_search_detail_after_results=forbidden)
    monkeypatch.setattr(module, "personalization_current", lambda owner, value: live[0])
    module.apply_strict_toggle(window, contribution, True)
    assert contribution.strict is False
