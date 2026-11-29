"""#8477: a plugin shell refresh must not admit unrelated provider work."""
from types import SimpleNamespace as NS

import pytest

from cifereca.gui import plugin_reload_controller, startup_coordinator
from tests.test_core_ui_1130_plugin_reload_controller import _window


def _published(category, plugin_id, service=None):
    return NS(
        descriptor=NS(
            id=plugin_id, type=category, version="1", package_id=plugin_id,
            package_version="1", capabilities=("synthetic",),
        ),
        state="ready", effective_priority=10,
        service=object() if service is None else service,
    )


def _rig():
    window, calls, _, _ = _window()
    manager = window.plugin_manager
    provider = _published("provider.library", "provider-fixture")
    collection = _published("provider.collection", "collection-fixture")
    published = {
        provider.descriptor.id: provider,
        collection.descriptor.id: collection,
    }
    manager.candidates = lambda category: [
        row for row in published.values() if row.descriptor.type == category
    ]
    manager.service = lambda key: published[key].service
    submitted, invoked, posted = [], [], []

    def connect(*, caller_category):
        invoked.append(caller_category)
        return {"connected": [], "errors": {}}

    window.service.connect_configured = lambda: connect(caller_category="legacy")
    window.service.connect_configured_with_caller = connect
    window.runner = NS(submit=lambda *a, **kw: submitted.append((a, kw)))
    window._connect_sources_if_open = lambda: startup_coordinator.connect_configured_sources(
        window, idle_add=posted.append,
    )
    # Real startup calls the reload controller before its own connection.
    plugin_reload_controller.plugins_changed(window)
    assert submitted == []
    assert calls.count(("attach", manager)) == 1
    window._source_inventory_startup_connection_seen = True
    calls.clear()
    return window, calls, published, submitted, invoked, posted


def test_eight_maintenance_activations_and_reload_never_admit_provider_work():
    window, calls, published, submitted, invoked, posted = _rig()
    for i in range(8):
        tool = _published("maintenance.tool", f"tool-{i}")
        published[tool.descriptor.id] = tool
        plugin_reload_controller.plugins_changed(window)
    # Repeated unchanged publication also stays local.
    plugin_reload_controller.plugins_changed(window)
    assert submitted == invoked == posted == []
    assert not any(row[0] == "attach" for row in calls)
    for operation in ("header", "menu", "pages", "accounts", "subscribe"):
        assert calls.count((operation,)) == 9
    # Explicit refresh is still admitted, with its genuine caller.
    window._connect_sources_if_open()
    assert len(submitted) == 1
    assert submitted[0][1]["kind"] == "provider-connect"
    assert submitted[0][0][1]() == {"connected": [], "errors": {}}
    assert invoked == ["explicit_refresh"]


@pytest.mark.parametrize("change", [
    "add", "remove", "replace", "state", "priority", "collection", "transport",
])
def test_actual_connection_relevant_delta_preserves_reconnect_and_provenance(change):
    window, calls, published, submitted, invoked, posted = _rig()
    provider = published["provider-fixture"]
    if change == "add":
        published["new"] = _published("provider.library", "new")
    elif change == "remove":
        del published["provider-fixture"]
    elif change == "replace":
        provider.service = object()
    elif change == "state":
        provider.state = "degraded"
    elif change == "priority":
        provider.effective_priority += 1
    elif change == "collection":
        published["collection-fixture"].service = object()
    elif change == "transport":
        published["transport"] = _published("transport", "transport")
    plugin_reload_controller.plugins_changed(window)
    assert calls.count(("attach", window.plugin_manager)) == 1
    assert len(submitted) == 1
    assert submitted[0][1]["kind"] == "provider-connect"
    assert submitted[0][1]["origin"] == "automatic"
    assert invoked == posted == []
    submitted[0][0][1]()
    assert invoked == ["plugin_activation"]
    assert getattr(window, "_provider_connect_caller_hint", None) is None
    plugin_reload_controller.plugins_changed(window)
    assert len(submitted) == 1
    assert calls.count(("attach", window.plugin_manager)) == 1


def test_attachment_failure_keeps_shell_usable_and_retries_same_delta():
    window, calls, published, submitted, invoked, posted = _rig()
    published["provider-fixture"].service = object()
    original = window.service.attach_plugin_manager

    def reject(_manager):
        raise RuntimeError("synthetic rejected attachment")

    window.service.attach_plugin_manager = reject
    plugin_reload_controller.plugins_changed(window)
    assert submitted == invoked == posted == []
    assert calls[0][0] == "diagnostic"
    assert ("pages",) in calls
    assert window._provider_reload_snapshot is None
    window.service.attach_plugin_manager = original
    plugin_reload_controller.plugins_changed(window)
    assert len(submitted) == 1
    assert submitted[0][1]["kind"] == "provider-connect"


def test_replacement_uses_identity_not_plugin_equality():
    class NeverCompare:
        def __eq__(self, _other):
            raise AssertionError("plugin-defined equality must not be invoked")

    window, _, published, submitted, _, _ = _rig()
    provider = published["provider-fixture"]
    provider.service = NeverCompare()
    plugin_reload_controller.plugins_changed(window)
    plugin_reload_controller.plugins_changed(window)
    assert len(submitted) == 1
    provider.service = NeverCompare()
    plugin_reload_controller.plugins_changed(window)
    assert len(submitted) == 2


def test_unknown_discovery_does_not_claim_unchanged_services():
    window, calls, published, submitted, _, _ = _rig()

    def unavailable(_category):
        raise RuntimeError("synthetic unavailable discovery")

    window.plugin_manager.candidates = unavailable
    plugin_reload_controller.plugins_changed(window)
    assert calls.count(("attach", window.plugin_manager)) == 1
    assert len(submitted) == 1
    assert window._provider_reload_snapshot is None
