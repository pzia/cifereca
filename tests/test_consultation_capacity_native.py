"""#4747: real GTK panel on both Home paths, with no provider I/O."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from time import perf_counter, sleep
from types import SimpleNamespace as NS

import pytest

from cifereca.gui.consultation_capacity_host import read_capacity_for_window
from cifereca.core.consultation_scope import ConsultationGroup
from cifereca.gui.dashboard_page_controller import build_dashboard_page
from cifereca.gui.dashboard_render_controller import render_dashboard
from cifereca.plugin_api import consultation_capacity_lines
from tests.test_core_p1_6002_digital_loan_availability import account, active_loan, configured, runtime, spec


def _home():
    path = Path(__file__).resolve().parents[1] / "src/plugins/home-page/cifereca_home.py"
    spec = importlib.util.spec_from_file_location("home_capacity_native", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


@pytest.mark.parametrize("width", (960, 1366, 1600))
@pytest.mark.parametrize("mode", ("native", "plugin"))
def test_native_home_capacity(width, mode):
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, GLib, Gtk
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("native GTK display required")
    a = account("paris", "a", "")
    b = account("bnf", "b", "reader", identity="bob")
    stored = [configured("paris", "a"), configured("bnf", "b", "bob")]
    service = runtime([a, b], stored, [spec("paris"), spec("bnf")], [active_loan(a, "one")])
    service.identities = [NS(identity_id="alice", label="Alice"), NS(identity_id="bob", label="Bob")]
    service.current_identity = service.identities[0]
    groups = {"g": ConsultationGroup("Famille", frozenset({"bob"}))}
    service.config.consultation_groups = lambda: groups
    service.dashboard_state = lambda: []
    listeners, controllers = [], []
    window = NS(service=service, config=service.config, _library_all_profiles=True,
                _library_consultation_group=None, _library_scope_generation=0,
                _overview_listeners=listeners, action_button=lambda *_a, **_kw: Gtk.Button(),
                run_opening_sync=lambda *_a, **_kw: pytest.fail("unexpected sync"))
    def subscribe(callback):
        listeners.append(callback)
        return lambda: listeners.remove(callback)
    def refresh():
        if mode == "native":
            render_dashboard(window, Gtk=Gtk, add_css=lambda w, *classes: None)
        else:
            for callback in tuple(listeners):
                callback()
    if mode == "native":
        page = build_dashboard_page(window, Gtk=Gtk, add_css=lambda w, *classes: None,
                                    AdaptiveActionBar=lambda **_: Gtk.Box())
    else:
        host = NS(identity_overview=service.dashboard_state, subscribe_identity_overview=subscribe,
                  open_identity_library=lambda *_: pytest.fail("unexpected action"),
                  synchronize=window.run_opening_sync,
                  consultation_loan_capacity=lambda: read_capacity_for_window(window))
        page = _home().build_page(host, controllers)
    top = Gtk.Window()
    top.set_default_size(width, 800)
    top.set_child(page)
    context = GLib.MainContext.default()

    def until(predicate):
        deadline = perf_counter() + 3
        while not predicate() and perf_counter() < deadline:
            if not context.iteration(False):
                sleep(.002)
        assert predicate()

    def verify():
        started = perf_counter()
        refresh()
        expected, details = consultation_capacity_lines(read_capacity_for_window(window))
        assert perf_counter() - started < 2.0  # hang guard, not a production latency budget
        labels = [node for node in _walk(page) if isinstance(node, Gtk.Label)]
        summary, = [node for node in labels if node.get_text() == expected]
        until(lambda: summary.get_mapped() and summary.get_width() > 0)
        assert summary.get_layout().get_pixel_size()[0] <= summary.get_width() + 1
        expander, = [node for node in _walk(page) if isinstance(node, Gtk.Expander)
                     and node.get_label() == "Ventilation des prêts numériques"]
        assert expander.get_visible() == bool(details)
        if details:
            expander.set_expanded(True)
            detail, = [node for node in _walk(expander) if isinstance(node, Gtk.Label)
                       and node.get_text() == "\n".join(details)]
            until(lambda: detail.get_mapped() and detail.get_width() > 0)
            assert detail.get_layout().get_pixel_size()[0] <= detail.get_width() + 1
        assert service.current_identity.identity_id == "alice"
        return expected

    try:
        top.present()
        until(lambda: page.get_mapped() and page.get_width() > 0)
        assert top.get_width() >= width - 2
        assert "Ensemble" in verify() and "8 (2/2 comptes)" in verify()
        window._library_consultation_group = "g"
        window._library_scope_generation += 1
        assert "Famille" in verify() and "4 (1/1 comptes)" in verify()
        stored[1]["options"]["primary_digital"] = "99"
        assert "99 (1/1 comptes)" in verify()
        groups["g"] = ConsultationGroup("Famille", frozenset())
        window._library_scope_generation += 1
        assert "aucun profil" in verify()
        window._library_all_profiles = False
        window._library_consultation_group = None
        window._library_scope_generation += 1
        assert "Alice" in verify() and "observés : 1" in verify()
        service.last_loans = []
        assert "observés : inconnus" in verify()
    finally:
        top.destroy()
        for controller in controllers:
            controller.close()
