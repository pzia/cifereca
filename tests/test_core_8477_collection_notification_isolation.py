"""#8477: real manager publication -> Core collection worker, offline.

This test is independent of the GUI reload fix: it qualifies the indirect
notification path that could otherwise mask an unexpected provider reconnect.
"""
from cifereca import services
from cifereca.config import Config
from cifereca.diagnostics import Diagnostics
from cifereca.services import LibraryService
from cifereca.storage import Storage
from tests.test_core040_contract_negotiation import _manager, _package
from tests.test_core_0968_provider_collection_registry import PARENT, child, snapshot


def test_unrelated_maintenance_publications_do_not_wake_collection_worker(
    tmp_path, monkeypatch,
):
    packages = tmp_path / "plugins"
    _package(packages, PARENT, [
        {"id": PARENT, "type": "provider.collection", "version": "1.0.0",
         "entrypoint": "collection:PLUGIN"},
    ], {
        "collection.py": (
            "from tests.test_core_0968_provider_collection_registry import "
            "Collection, snapshot, child\n"
            "PLUGIN = Collection(snapshot(child('alpha')))\n"
        ),
    })
    tools = [f"maintenance.fixture8477.tool{i}" for i in range(8)]
    _package(packages, "org.test.fixture8477.tools", [
        {"id": key, "type": "maintenance.tool", "version": "1.0.0",
         "entrypoint": "tool:Tool", "enabled_by_default": False}
        for key in tools
    ], {
        "tool.py": (
            "class Tool:\n"
            " def activate(self, context): return self\n"
            " def describe(self): raise AssertionError('unexpected describe')\n"
            " def plan(self, context): raise AssertionError('unexpected plan')\n"
            " def run(self, plan, control): raise AssertionError('unexpected run')\n"
        ),
    })
    manager = _manager(packages)
    service = LibraryService(
        Config(tmp_path / "core.json"),
        Storage(tmp_path / "cache.sqlite3"), Diagnostics(),
    )
    queued = []

    class ManualExecutor:
        def submit(self, callback):
            queued.append(callback)

    monkeypatch.setattr(services, "_SEARCH_EXECUTOR", ManualExecutor())
    try:
        manager.activate()
        collection = manager.service(PARENT)
        assert collection is not None
        assert not manager.services("maintenance.tool")
        assert service.attach_plugin_manager(manager) == ["cifericaopds.alpha"]
        service.connect_configured()
        original = service._sessions["cifericaopds.alpha::__public__"]
        adapter = service.registry.get("cifericaopds.alpha")
        assert original.connected and len(collection.callbacks) == 1
        assert queued == []
        collection_calls = list(collection.calls)

        # These are genuine lifecycle mutations, not duplicate notifications
        # injected into a fake manager. The global publication generation must
        # advance for each newly enabled tool without waking provider.collection.
        for key in tools:
            before = manager.registry_generation
            manager.set_enabled(key, True)
            assert manager.service(key) is not None
            assert manager.registry_generation > before
            assert manager.service(PARENT) is collection
            assert queued == []
            assert collection.calls == collection_calls
            assert service.registry.get("cifericaopds.alpha") is adapter
            assert service._sessions["cifericaopds.alpha::__public__"] is original
            assert original.connected

        before = manager.registry_generation
        manager.activate()
        assert manager.registry_generation == before
        assert len(manager.services("maintenance.tool")) == 8
        assert queued == []
        assert collection.calls == collection_calls

        # Positive control: the same Core subscription must still admit a
        # real cached inventory update and connect only the new child.
        collection.value = snapshot(child("alpha"), child("beta"), generation=2)
        collection.notify()
        collection.notify()
        assert len(queued) == 1
        queued.pop()()
        assert queued == []
        assert service._sessions["cifericaopds.alpha::__public__"] is original
        assert original.connected
        beta = service._sessions["cifericaopds.beta::__public__"]
        assert beta.connected
        assert service.registry.get("cifericaopds.alpha") is adapter

        # Positive control for the manager's category-publication subscriber:
        # removal must really retire the collection and close both sessions.
        manager.set_enabled(PARENT, False)
        assert len(queued) == 1
        queued.pop()()
        assert queued == []
        assert not original.connected and not beta.connected
        assert service.registry.maybe_get("cifericaopds.alpha") is None
        assert service.registry.maybe_get("cifericaopds.beta") is None
    finally:
        service.close()
        manager.close()
