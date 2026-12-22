"""#4325: native selection signal through the actual Library detail controller."""
from types import SimpleNamespace as NS

import pytest

from cifereca.gui.consultation_document_cards import collapse_document_rows
from cifereca.gui.library_detail_controller import library_selected
from cifereca.gui.local_public_c_detail_guard import local_public_web_selection_check


def test_native_library_controller_rejects_late_occurrence_action(tmp_path):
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
    # Exercise the actual public C read worker against a durable synthetic
    # contribution. Only dispatch/delivery and browser launch are test ports.
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from cifereca.storage import Storage
    from cifereca.gui.notice_c_web_action_controller import request_public_web_actions
    from tests.test_core_p0_6397_c_web_reference_persistence import source, link, publish
    pending, menus, launches = [], [], []
    with closing(Storage(tmp_path / "web.sqlite")) as db:
        url = "https://books.example.org/title/one"
        contribution = source(db, "seller-a", "a", [link("seller-a", url)])
        c = publish(db, contribution.observation.key.edition_id, contribution)
        host = NS(service=NS(storage=db), _closed=False,
                  runner=NS(submit=lambda label, work, done, fail, **kw:
                            pending.append((work, done, fail))))
        panel = NS(add_actions=menus.extend)
        gio = NS(AppInfo=NS(launch_default_for_uri=lambda uri, _: launches.append(uri)))
        assert request_public_web_actions(host, panel, c.document,
                                          expected_epoch=c.epoch, current=current,
                                          Gtk=Gtk, Gio=gio)
        work, done, _ = pending.pop()
        with ThreadPoolExecutor(max_workers=1) as executor:
            menu = executor.submit(work).result(timeout=10)
        assert menu is not None and len(menu.choices) == 1
        done(menu)
        button, = menus
        button.emit("clicked")
        work, done, _ = pending.pop()
        with ThreadPoolExecutor(max_workers=1) as executor:
            uri = executor.submit(work).result(timeout=10)
        assert uri == url
        # The real resolver has completed; selection changes before delivery.
        GLib.idle_add(deliver)
        page.selection.set_selected(0)
        choices[-1].emit("clicked")
        assert page.selection.get_selected_item() is rows[1]
        assert ("cache", "library", "b") not in events
        done(uri)
        assert launches == []
        button.emit("clicked")
        assert not pending
        assert db.entitlements() == [] and db.acquisitions() == []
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


def test_native_search_controller_preserves_foreign_occurrences_and_revokes_card():
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Gio, Gdk
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("native GTK display unavailable")
    from cifereca.gui.master_detail import BookListItem
    from cifereca.gui.search_details import _search_selected

    token = object()
    objects = {
        key: {"key": key, "title": "Titre", "identity_id": owner,
              "provider_id": provider, "placement_id": key,
              "artifact_id": "sha256:" + "a" * 64, "local": True,
              "_library_view_owner": owner, "_consultation_foreign": True,
              "_consultation_document_group_token": token}
        for key, owner, provider in (("b", "bob", "paris"), ("c", "charlie", "kobo"))
    }
    rows = [BookListItem(key, "Titre", "", "", "", None) for key in objects]
    card, = collapse_document_rows(rows, objects, BookListItem)
    store = Gio.ListStore.new(BookListItem)
    selection = Gtk.SingleSelection.new(store)
    selection.set_autoselect(False)
    selection.set_can_unselect(True)
    choices, presentations, local = [], [], []
    page = NS(store=store, selection=selection,
              detail=NS(empty=lambda *_: None, add_actions=choices.extend,
                        show_presentation=presentations.append))
    host = NS(search_page=page, _search_local_objects=objects,
              _search_generation=1, _search_detail_request_generation=0,
              _cancel_cached_book_details=lambda: None,
              _add_local_book_actions=lambda panel, item: local.append(item),
              service=NS(current_identity=NS(identity_id="alice"),
                         provider_display_name=lambda provider: provider))
    selection.connect("notify::selected-item",
                      lambda *_: _search_selected(host, selection.get_selected_item()))
    store.append(card)
    selection.set_selected(0)
    assert len(choices) == 2 and host._selected_search_id is None
    stale = choices[1]
    choices[0].emit("clicked")
    assert selection.get_selected_item() is rows[0]
    assert host._selected_search_id == "b" and local == [objects["b"]]
    selection.set_selected(0)
    stale.emit("clicked")
    assert selection.get_selected_item() is card
    choices[-1].emit("clicked")
    assert selection.get_selected_item() is rows[1]
    assert host._selected_search_id == "c" and local == [objects["b"], objects["c"]]
    assert len(presentations) == 2
    selection.set_selected(0)
    host._search_generation += 2
    choices[-1].emit("clicked")
    assert selection.get_selected_item() is card
    assert len(local) == 2
    assert tuple(objects) == ("b", "c")


def test_native_search_holdings_callbacks_reject_replaced_source():
    """Real GTK selection and production controller; supplier and panel are ports."""
    from dataclasses import replace
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Gio, Gdk, GLib
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("native GTK display unavailable")
    from cifereca.gui.master_detail import BookListItem
    from cifereca.gui.search_details import _search_selected
    from tests.test_core_p1_6168_search_holdings_epoch_guard import host
    from tests.test_core_p1_3104_search_detail_cover_live_row import detail

    owner, fake_row, first, requests, commands, shown = host()
    store = Gio.ListStore.new(BookListItem)
    selection = Gtk.SingleSelection.new(store)
    selection.set_autoselect(False)
    selection.set_can_unselect(True)
    owner.search_page.selection = selection
    owner.search_page.detail.empty = lambda *_: None
    owner._search_mode = "global"
    row = BookListItem(fake_row.key, first.title, "", "", "", None)
    row._canonical_search_source = first
    store.append(row)
    selection.connect("notify::selected-item",
                      lambda *_: _search_selected(owner, selection.get_selected_item()))
    selection.set_selected(0)
    assert len(requests) == 1
    _, work, old_done, old_error = requests[0][0]
    old_value = work()
    assert len(commands) == 1

    # Simulate the registry publication before its GTK replacement, without
    # a selection notification or a changed account/query generation.
    second = replace(first, record_id="other-edition")
    owner.search_objects[row.key] = second
    assert selection.get_selected_item() is row
    old_done(old_value)
    old_error(RuntimeError("old failure"))
    assert shown == []

    # Real native deselect/splice/reselect issues a fresh request.
    selection.set_selected(0xFFFFFFFF)
    fresh = BookListItem(row.key, second.title, "", "", "", None)
    fresh._canonical_search_source = second
    store.splice(0, 1, [fresh])
    selection.set_selected(0)
    assert selection.get_selected_item() is fresh
    assert len(requests) == 2
    _, _, new_done, new_error = requests[-1][0]
    delivered = []
    def reverse_delivery():
        new_done(detail(second))
        old_done(old_value)
        old_error(RuntimeError("late failure"))
        delivered.append(True)
        return GLib.SOURCE_REMOVE
    GLib.idle_add(reverse_delivery)
    context = GLib.MainContext.default()
    for _ in range(100):
        if delivered:
            break
        context.iteration(False)
    assert delivered == [True]
    assert len(shown) == 1 and shown[0][0] == "ok"
    assert shown[0][1][1] is second
    new_error(RuntimeError("current failure"))
    assert shown[-1][0] == "error" and shown[-1][1][1] is second


# The exact aggregate cover path is exercised through real GTK list cells and
# DetailPanel/selection controllers on the same real Core worker projection.
from tests.test_core_ui_8753_consultation_cover import consultation_book


@pytest.mark.parametrize("route", ["recent", "loans"])
def test_native_consultation_cover_list_and_detail(consultation_book, monkeypatch, route):
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("native GTK display unavailable")
    Adw.init()
    from pathlib import Path
    from time import monotonic, sleep
    from cifereca.gui.book_widgets import BookListCell, BookListItem
    from cifereca.gui.detail_panel import DetailPanel
    from cifereca.gui.consultation_inventory import select_inventory
    from cifereca.gui.recent_detail_controller import recent_selected
    from cifereca.gui.recent_time import format_recent_timestamp
    from tests.test_core_ui_8753_consultation_cover import (
        consultation_window, recent_fixture, loan_fixture,
        _open_n2, _close_n2, valid_png, URL,
    )

    service, _, physical = consultation_book
    window = consultation_window(service)
    loader = _open_n2(window)
    top = Gtk.Window()
    cell = BookListCell(window)
    detail = DetailPanel(window)
    try:
        if route == "recent":
            physical.unlink()  # prove a cold local EPUB can restore the image
            row, _, _ = recent_fixture(window, row_factory=BookListItem)
        else:
            loader._path(URL).write_bytes(valid_png())
            row, _, _ = loan_fixture(window, monkeypatch, row_factory=BookListItem)
        store = Gio.ListStore.new(BookListItem)
        selection = Gtk.SingleSelection.new(store)
        selection.set_autoselect(False)
        selection.set_can_unselect(True)
        page = NS(detail=detail, selection=selection)
        setattr(window, "recent_page" if route == "recent" else "loan_page", page)
        window._add_local_book_actions = lambda *_: None
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.append(cell)
        box.append(detail)
        stack = Gtk.Stack()
        stack.add_named(box, route)
        stack.set_visible_child_name(route)
        window.view_stack = stack
        top.set_child(stack)
        top.set_default_size(1100, 700)
        top.present()
        def selected(*_args):
            selected_row = selection.get_selected_item()
            if route == "recent":
                recent_selected(window, selected_row, Path=Path,
                                format_recent_timestamp=format_recent_timestamp)
            else:
                select_inventory(window, "loans", selected_row)
        selection.connect("notify::selected-item", selected)
        store.append(row)
        cell.bind(row)
        selection.set_selected(0)
        header = detail._last_header_cover()
        assert header is not None
        context = GLib.MainContext.default()
        deadline = monotonic() + 8
        while (cell.cover.picture.get_paintable() is None
               or header.picture.get_paintable() is None) and monotonic() < deadline:
            if not context.iteration(False):
                sleep(.002)
        assert cell.cover.picture.get_paintable() is not None
        assert header.picture.get_paintable() is not None
        assert loader.stats()["download_ok"] == 0
        assert loader.stats()["download_failed"] == 0
        assert service.current_identity.identity_id == "bob"
        guard = cell.cover._document_check
        assert guard()
        window._library_scope_generation += 1
        assert not guard()
    finally:
        cell.unbind()
        top.destroy()
        _close_n2(window)
