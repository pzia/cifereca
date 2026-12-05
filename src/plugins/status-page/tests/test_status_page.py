from datetime import datetime, timezone
from types import SimpleNamespace
import os

import pytest

from cifereca.plugin_api import StatusCapability, StatusRecipeOption, StatusSnapshot, StatusTransition
from cifereca.plugin_api.capture_vault import CaptureScope
from cifereca.plugin_api.page_lifecycle import PageViewContext
from cifereca_status_page import StatusPagePlugin, _StatusPage


def test_status_is_optional_and_requires_existing_brokers():
    plugin = StatusPagePlugin()
    with pytest.raises(RuntimeError, match="Broker Status"):
        plugin.activate(SimpleNamespace(broker=lambda key: object() if key == "tasks" else None))
    page, = plugin.pages()
    assert page.route == "status"
    assert page.group == "configuration"


def _gtk():
    gi = pytest.importorskip("gi")
    if not os.environ.get("DISPLAY"):
        pytest.skip("display unavailable")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk
    Adw.init()
    return Gtk, Adw, GLib


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


class _Handle:
    def __init__(self, work):
        self.work = work
        self.stopped = False

    def add_done_callback(self, callback):
        self.callback = callback

    def cancel(self):
        self.stopped = True

    def finish(self):
        self.payload = self.work(SimpleNamespace(cancelled=lambda: False))
        self.callback(self)

    def result(self):
        return self.payload


def test_gtk_status_renders_scopes_and_invalidates_late_reads():
    Gtk, Adw, GLib = _gtk()
    calls, handles, routes, confirmations = [], [], [], []
    generation = 1
    identity = "alpha"
    foreign = CaptureScope("provider.demo", "connection-b", "Account B", "beta")
    exact = CaptureScope("provider.demo", "connection-a", "Account A", "alpha")
    recipe = StatusRecipeOption(exact, (0, 0, "test", 0), False, 0)
    stamp = datetime(2026, 12, 5, tzinfo=timezone.utc)

    def snapshot(key):
        calls.append(("snapshot", key))
        scope = exact if key == "alpha" else foreign
        return StatusSnapshot(key, ("core", 1, 0, 0, 0), (
            StatusCapability("storage", "storage.database", None, "file_present", "local", stamp, "fresh"),
            StatusCapability("search", "provider.health", scope, "auth", "scope", stamp, "stale"),
            StatusCapability("loans", "provider.health", scope, "unverified", "unverified"),
        ), (StatusTransition("search", scope, None, "auth", stamp),), False)

    def check(key):
        calls.append(("check", key))
        return snapshot(key)

    def submit(work, **_):
        handle = _Handle(work)
        handles.append(handle)
        return handle

    def confirm(*args):
        confirmations.append(args)
        return True

    def view():
        key, token = identity, generation
        return PageViewContext("status", key, None, token, "show", lambda _: token == generation)

    def flush():
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)

    broker = SimpleNamespace(snapshot=snapshot, check_local=check, recipe_options=lambda: (recipe,))
    host = SimpleNamespace(has_route=lambda route: route != "diagnostics", navigate=routes.append,
                           confirm_status_recipe=confirm, toast=lambda *_: None)
    page = _StatusPage(host, broker, SimpleNamespace(submit=submit))
    window = Gtk.Window()
    window.set_default_size(620, 480)
    window.set_child(page.root)
    window.present()
    try:
        assert not handles and not calls and not confirmations
        first = view()
        page._show(first)
        stale = handles[-1]
        generation += 1
        identity = "beta"
        page._invalidate(view())
        assert stale.stopped
        page._show(view())
        handles[-1].finish()
        stale.finish()
        flush()
        titles = [child.get_title() for child in _walk(page.root) if isinstance(child, Adw.ActionRow)]
        assert any("Account B" in title for title in titles)
        assert not any("Account A" in title for title in titles)
        assert not confirmations
        assert not next(button for button, route in page.links if route == "diagnostics").get_visible()
        assert next(button for button, route in page.links if route == "plugins").get_visible()
        assert page.check.grab_focus()
        page.check.emit("clicked")
        handles[-1].finish()
        flush()
        assert ("check", "beta") in calls

        generation += 1
        identity = "alpha"
        page._invalidate(view())
        page._show(view())
        handles[-1].finish()
        flush()
        detail = next(child for child in _walk(page.root) if isinstance(child, Adw.ExpanderRow)
                      and child.get_title() == "Recherche fournisseur")
        detail.set_expanded(True)
        button = next(child for child in _walk(detail) if isinstance(child, Gtk.Button)
                      and child.get_tooltip_text() == "Vérifier ce compte")
        assert button.grab_focus()
        button.emit("clicked")
        assert confirmations[0][0] == recipe
        assert not button.get_sensitive()
        generation += 1
        page._invalidate(view())
        confirmations[0][2]("complete")
        assert not button.get_sensitive()
        assert not routes
    finally:
        page._dispose()
        window.destroy()


def test_gtk_status_can_read_with_the_previous_host():
    _gtk()
    scheduled = []
    page = _StatusPage(object(), object(), SimpleNamespace(submit=lambda *_a, **_kw: scheduled.append(True)))
    page._show(PageViewContext("status", None, None, 1, "show", lambda _: True))
    assert page.message.get_text() == "Aucun profil sélectionné."
    assert not scheduled
    assert not any(button.get_visible() for button, _ in page.links)


def test_gtk_status_dossier_is_optional_and_user_initiated():
    _gtk()
    opened, dismissed, handles = [], [], []

    def submit(work, **_):
        handle = _Handle(work)
        handles.append(handle)
        return handle

    host = SimpleNamespace(open_agent_dossier=lambda view: opened.append(view) or True,
                           dismiss_agent_dossier=dismissed.append)
    page = _StatusPage(host, object(), SimpleNamespace(submit=submit))
    view = PageViewContext("status", "alpha", None, 1, "show", lambda _: True)
    assert page.dossier is not None and not page.dossier.get_sensitive()
    assert not opened
    page._show(view)
    assert page.dossier.get_sensitive() and not opened
    page.dossier.emit("clicked")
    assert opened == [view]
    page._dispose()
    assert dismissed == [view] and not page.dossier.get_sensitive()
    page.dossier.emit("clicked")
    assert opened == [view]
    old = _StatusPage(object(), object(), SimpleNamespace(submit=submit))
    assert old.dossier is None
