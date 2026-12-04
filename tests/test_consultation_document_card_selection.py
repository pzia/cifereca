from types import SimpleNamespace
from cifereca.gui.consultation_document_cards import collapse_document_rows, show_document_card


class Store:
    def __init__(self, rows):
        self.rows = list(rows)
    def get_n_items(self):
        return len(self.rows)
    def get_item(self, index):
        return self.rows[index] if 0 <= index < len(self.rows) else None
    def insert(self, index, row):
        self.rows.insert(index, row)
    def remove(self, index):
        self.rows.pop(index)


class Selection:
    def __init__(self, store):
        self.store = store
        self.row = store.get_item(0)
    def get_selected_item(self):
        return self.row
    def set_selected(self, index):
        self.row = self.store.get_item(index)


class Button:
    def __init__(self, label):
        self.label = label
    def connect(self, signal, callback):
        self.callback = callback


def fixture(factory, store_factory, selection_factory):
    token = object()
    objects = {k: {"identity_id": k, "_consultation_document_group_token": token}
               for k in ("a", "b")}
    rows = [factory(k, "Title", "Author", "", "", None) for k in objects]
    card, = collapse_document_rows(rows, objects, factory)
    store = store_factory([card])
    selection = selection_factory(store)
    actions = []
    page = SimpleNamespace(store=store, selection=selection,
                           detail=SimpleNamespace(empty=lambda *a: None, add_actions=actions.extend))
    return objects, rows, card, page, actions


def factory(key, title, subtitle, meta, badge, cover):
    return SimpleNamespace(key=key, title=title, subtitle=subtitle)


def test_card_selection_and_snapshot_revocation():
    objects, rows, card, page, actions = fixture(factory, Store, Selection)
    window = SimpleNamespace(_library_scope_generation=1)
    def show():
        assert show_document_card(window, card, page=page, objects=lambda: objects,
                                  Gtk=SimpleNamespace(Button=Button))
    assert card.key not in objects
    show()
    actions[1].callback(None)
    assert page.selection.get_selected_item() is rows[1]
    assert page.store.rows == [card, rows[1]]
    page.selection.set_selected(0)
    show()
    actions[0].callback(None)  # old receipt
    assert page.selection.get_selected_item() is card
    actions[2].callback(None)
    assert page.selection.get_selected_item() is rows[0]
    assert page.store.rows == [card, rows[0]]
    page.selection.set_selected(0)
    show()
    objects["b"] = dict(objects["b"])
    actions[-1].callback(None)
    assert page.selection.get_selected_item() is card


def test_legacy_tuple_factory_and_duplicate_keys_are_not_collapsed():
    rows = [("a",), ("b",)]
    assert collapse_document_rows(rows, {}, None) is rows
    token = object()
    objects = {"a": {"_consultation_document_group_token": token},
               "b": {"_consultation_document_group_token": token}}
    rows = [SimpleNamespace(key=k) for k in ("a", "a", "b")]
    assert collapse_document_rows(rows, objects, None) is rows


def test_native_gtk_card_choice_is_single_use_and_rejects_aba():
    import pytest
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Gio, Gdk
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("GTK display unavailable")
    from cifereca.gui.master_detail import BookListItem
    def native_store(rows):
        store = Gio.ListStore.new(BookListItem)
        for row in rows:
            store.append(row)
        return store
    objects, rows, card, page, actions = fixture(
        BookListItem, native_store, Gtk.SingleSelection.new)
    window = SimpleNamespace(_library_scope_generation=1)
    received = []
    page.selection.connect("notify::selected-item",
                           lambda *_: received.append(page.selection.get_selected_item()))
    def show():
        show_document_card(window, card, page=page, objects=lambda: objects, Gtk=Gtk)
    show()
    stale = actions[0]
    show()
    stale.emit("clicked")
    assert page.selection.get_selected_item() is card
    actions[3].emit("clicked")
    actions[2].emit("clicked")
    assert page.selection.get_selected_item() is rows[1]
    assert received[-1] is rows[1]
    page.selection.set_selected(0)
    show()
    window._library_scope_generation += 2
    actions[-1].emit("clicked")
    assert page.selection.get_selected_item() is card
