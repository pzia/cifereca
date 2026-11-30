"""Retirement is a runtime policy, not deletion of historical package bytes."""
import json
import zipfile

import pytest

from cifereca.plugins import PackageStore, PluginStateStore
from cifereca.plugins.manager import PluginManager
from cifereca.plugins.packages import package_is_retired

PACKAGE_ID = "org.cifereca.dev-updater"

# Representative historical manifest, retained only as a regression fixture.
MANIFEST = json.loads("{\n  \"manifest\": 1,\n  \"package\": {\n    \"id\": \"org.cifereca.dev-updater\",\n    \"version\": \"0.1.1\",\n    \"name\": \"Releases développeur (consultation)\",\n    \"publisher\": \"CIFERECA\",\n    \"plugin_api\": \">=1.4.1,<2\"\n  },\n  \"plugins\": [\n    {\n      \"id\": \"ui.page.dev-updater\",\n      \"type\": \"ui.page\",\n      \"version\": \"0.1.1\",\n      \"entrypoint\": \"dev_updater_page:PLUGIN\",\n      \"display_name\": \"Releases développeur\",\n      \"description\": \"Consultation manuelle et en lecture seule des releases GitHub du dépôt configuré.\",\n      \"help_text\": \"Plugin désactivé par défaut : chaque vérification est une action explicite. Consulte les métadonnées publiques GitHub et présente le canal, le tag, les notes, les ZIP et leurs noms de preuves sans télécharger, vérifier, appliquer ou redémarrer. Pas de jeton géré, pas de réseau à l'ouverture de page. L'application et la vérification cryptographique relèvent d'un futur contrat public Core sécurisé.\",\n      \"enabled_by_default\": false,\n      \"priority\": -90,\n      \"instantiation\": \"singleton_public\",\n      \"capabilities\": [\n        \"ui.dev-updater.releases.readonly\"\n      ],\n      \"requires\": [],\n      \"recommends\": [],\n      \"requires_brokers\": [\n        \"tasks\",\n        \"httpx\"\n      ],\n      \"requires_contracts\": [],\n      \"system_requires\": [],\n      \"config_schema\": {\n        \"type\": \"object\",\n        \"x-cifereca-scope\": \"plugin\",\n        \"additionalProperties\": false,\n        \"properties\": {\n          \"repository\": {\n            \"type\": \"string\",\n            \"minLength\": 3,\n            \"maxLength\": 201,\n            \"pattern\": \"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$\",\n            \"default\": \"pzia/cifereca\",\n            \"title\": \"Dépôt GitHub public\"\n          },\n          \"channel\": {\n            \"type\": \"string\",\n            \"enum\": [\n              \"stable\",\n              \"prerelease\",\n              \"dev\"\n            ],\n            \"default\": \"stable\",\n            \"title\": \"Canal de releases\"\n          }\n        }\n      }\n    }\n  ]\n}\n")


def test_retired_package_cannot_load_activate_or_supply_dependencies(tmp_path, monkeypatch):
    assert package_is_retired(PACKAGE_ID)
    assert not package_is_retired("org.example.active")
    store = PackageStore(tmp_path / "packages")
    for version in ("0.1.0", "0.1.1"):
        root = store.version_root(PACKAGE_ID, version)
        root.mkdir(parents=True)
        manifest = json.loads(json.dumps(MANIFEST))
        manifest["package"]["version"] = version
        (root / "cifereca-plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        (root / "dev_updater_page.py").write_text("raise AssertionError('retired code loaded')", encoding="utf-8")
        store.set_active(PACKAGE_ID, version)
    state = PluginStateStore(tmp_path / "state.json")
    manager = PluginManager(package_store=store, state_store=state)
    try:
        before = {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
        original_load = store.load

        def guarded_load(package_id, *args, **kwargs):
            assert package_id != PACKAGE_ID, "retired manifest reached runtime"
            return original_load(package_id, *args, **kwargs)

        monkeypatch.setattr(store, "load", guarded_load)
        manager.refresh()
        assert not store.active_packages()
        assert manager._active_manifests_with() == ([], [])
        assert not any(row["package_id"] == PACKAGE_ID for row in manager.package_inventory(include_expected=True))
        assert not any(row["package_id"] == PACKAGE_ID for row in manager.diagnostic())
        with pytest.raises(ValueError, match="retired update interface"):
            manager.rollback(PACKAGE_ID)
        with pytest.raises(ValueError, match="retired update interface"):
            manager.set_active_package_version(PACKAGE_ID, "0.1.0")
        assert store.active_version(PACKAGE_ID) == "0.1.1"
        assert store.pointer(PACKAGE_ID)["previous"] == "0.1.0"
        assert before == {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    finally:
        manager.close()


def test_retired_package_install_refused_before_mutation(tmp_path):
    store = PackageStore(tmp_path / "packages")
    archive = tmp_path / "retired.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("cifereca-plugin.json", json.dumps(MANIFEST))
        bundle.writestr("dev_updater_page.py", "raise AssertionError('retired code loaded')")
    manager = PluginManager(package_store=store, state_store=PluginStateStore(tmp_path / "state.json"))
    try:
        with pytest.raises(ValueError, match="retired update interface"):
            manager.install(archive)
        assert PACKAGE_ID not in store.all_packages()
    finally:
        manager.close()
