"""#4325: native selection signal through the actual Library detail controller."""
from types import SimpleNamespace as NS

import pytest

from cifereca.gui.consultation_document_cards import collapse_document_rows
from cifereca.gui.library_detail_controller import library_selected
from cifereca.gui.local_public_c_detail_guard import local_public_web_selection_check


def test_native_library_controller_rejects_late_occurrence_action():
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Gio, Gdk, GLib
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("native GTK display unavailable")
    from cifereca.gui.master_detail import BookListItem
    from tests.test_core_ui_1129_library_detail_controller import _context

    token = object()
    own = {"key": "a", "identity_id": "alice", "title": "Titre",
           "provider_id": "paris", "placement_id": "pa",
           "_consultation_document_group_token": token}
    foreign = {"key": "b", "identity_id": "bob", "title": "Titre",
               "provider_id": "kobo", "placement_id": "pb",
               "_consultation_document_group_token": token}
    window, events, projected, lookup, _ = _context(own)
    window._library_objects = {"a": own, "b": foreign}
    rows = [BookListItem(key, "Titre", "", "", "", None) for key in ("a", "b")]
    card, = collapse_document_rows(rows, window._library_objects, BookListItem)
    page = window.library_page
    page.store = Gio.ListStore.new(BookListItem)
    page.selection = Gtk.SingleSelection.new(page.store)
    page.selection.set_autoselect(False)
    page.selection.set_can_unselect(True)
    window.view_stack = Gtk.Stack()
    window.view_stack.add_named(Gtk.Box(), "library")
    window.view_stack.add_named(Gtk.Box(), "other")
    window.view_stack.set_visible_child_name("library")
    choices = []
    page.detail.add_actions = choices.extend

    def selected(*_args):
        library_selected(window, page.selection.get_selected_item(), Gtk=Gtk,
                         unique_library_loan=lookup,
                         book_detail_presentation=lambda **kw: NS(**kw),
                         detail_language=lambda _: "fr", document_links=lambda _: ())
    page.selection.connect("notify::selected-item", selected)
    page.store.append(card)
    page.selection.set_selected(0)
    assert len(choices) == 2
    choices[0].emit("clicked")
    assert page.selection.get_selected_item() is rows[0]
    assert ("cache", "library", "a") in events

    # Capture the actual controller-issued token. Defer the delivery until
    # after another native selection and a return to the same occurrence.
    receipt = window._public_web_selection_library
    current = local_public_web_selection_check(
        window, rows[0], view="library", token=receipt,
        source_current=lambda: window._library_objects.get("a") is own,
    )
    assert current()
    deliveries = []
    def deliver():
        deliveries.append(current())
        return GLib.SOURCE_REMOVE
    GLib.idle_add(deliver)
    page.selection.set_selected(0)
    choices[-1].emit("clicked")
    assert page.selection.get_selected_item() is rows[1]
    assert ("cache", "library", "b") not in events
    page.selection.set_selected(0)
    choices[-2].emit("clicked")
    assert page.selection.get_selected_item() is rows[0]
    assert not current()
    context = GLib.MainContext.default()
    for _ in range(100):
        if deliveries:
            break
        context.iteration(False)
    assert deliveries == [False]
    fresh = local_public_web_selection_check(
        window, rows[0], view="library", token=window._public_web_selection_library,
        source_current=lambda: window._library_objects.get("a") is own,
    )
    assert fresh()
    window.view_stack.set_visible_child_name("other")
    assert not fresh()
    window.view_stack.set_visible_child_name("library")
    window._library_objects["a"] = dict(own)
    assert not fresh()
