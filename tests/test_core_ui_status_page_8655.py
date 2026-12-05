"""The shell owns explicit consent and rejects abandoned Status views."""
import os
from types import SimpleNamespace

import pytest

from cifereca.gui.page_lifecycle_controller import PageLifecycleDispatcher
from cifereca.gui.status_page_actions import confirm_recipe, set_indicator
from cifereca.plugin_api import StatusRecipeOption
from cifereca.plugin_api.capture_vault import CaptureScope
from cifereca.plugin_api.page_lifecycle import PageLifecycleV1


def test_optional_status_indicator_only_changes_mounted_route():
    values = []
    row = SimpleNamespace(_status_indicator=SimpleNamespace(set_visible=values.append))
    window = SimpleNamespace(nav_rows={"status": row})
    set_indicator(window, True)
    set_indicator(window, False)
    window.nav_rows.clear()
    set_indicator(window, True)
    assert values == [True, False]


def test_native_confirmation_requests_only_current_exact_scope():
    gi = pytest.importorskip("gi")
    if not os.environ.get("DISPLAY"):
        pytest.skip("display unavailable")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk, GLib

    Adw.init()
    window = Gtk.Window()
    window.present()
    calls, outcomes, views = [], [], []
    dispatcher = PageLifecycleDispatcher(lambda: True, lambda reason: pytest.fail(reason))
    window._page_lifecycle_dispatcher = dispatcher
    widget = Gtk.Box()
    widget.cifereca_page_lifecycle_v1 = PageLifecycleV1(lambda _: None, views.append)
    dispatcher.mount("status", widget)
    dispatcher.context_changed("identity", None)
    dispatcher.show("status")

    def request(option, *, confirmed, current):
        calls.append((option, confirmed, current))
        return SimpleNamespace(result=lambda: ({"outcome": "unknown"},),
                               add_done_callback=lambda cb: cb(window.task))

    window.task = SimpleNamespace(result=lambda: ({"outcome": "unknown"},))
    status = SimpleNamespace(request_recipe=request)
    window.plugin_manager = SimpleNamespace(broker=lambda name: status if name == "status" else None)
    host = SimpleNamespace(window=window, _status_page=True, _window_alive=lambda: True)
    scope = CaptureScope("provider.example", "instance", "borrower", "identity")
    option = StatusRecipeOption(scope, (0, 0, "scope", 0), False, 0)

    try:
        assert confirm_recipe(host, option, views[-1], outcomes.append)
        window._status_recipe_dialog.response("cancel")
        assert calls == [] and outcomes == ["cancelled"]
        assert confirm_recipe(host, option, views[-1], outcomes.append)
        dispatcher.context_changed("foreign", None)
        dispatcher.context_changed("identity", None)
        window._status_recipe_dialog.response("run")
        assert calls == []
        assert confirm_recipe(host, option, views[-1], outcomes.append)
        window._status_recipe_dialog.response("run")
        assert calls[0][:2] == (option, True)
        assert calls[0][2]()
        dispatcher.show("settings")
        assert not calls[0][2]()
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
        assert outcomes == ["cancelled"]
    finally:
        window.destroy()
