from types import SimpleNamespace
from cifereca.gui.consultation_document_cards import collapse_document_rows, show_document_card


def test_card_selection_and_snapshot_revocation():
    token = object()
    objects = {k: {"identity_id": k, "_consultation_document_group_token": token}
               for k in ("a", "b")}
    def factory(key, title, subtitle, meta, badge, cover):
        return SimpleNamespace(key=key, title=title, subtitle=subtitle)
    rows = [factory(k, "Title", "Author", "", "", None) for k in objects]
    card, = collapse_document_rows(rows, objects, factory)
    assert card.key not in objects
    assert len(card._document_card_members) == 2
    actions = []
    selected = []
    class Button:
        def __init__(self, label):
            self.label = label
        def connect(self, signal, callback):
            self.callback = callback
    page = SimpleNamespace(selection=SimpleNamespace(get_selected_item=lambda: card),
                           detail=SimpleNamespace(empty=lambda *a: None, add_actions=actions.extend))
    assert show_document_card(SimpleNamespace(), card, page=page, objects=lambda: objects,
                              Gtk=SimpleNamespace(Button=Button), select=selected.append)
    actions[1].callback(None)
    assert selected == [rows[1]]
    objects["b"] = dict(objects["b"])
    actions[0].callback(None)
    assert selected == [rows[1]]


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
    from gi.repository import Gtk
    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")
    token = object()
    objects = {k: {"identity_id": k, "_consultation_document_group_token": token}
               for k in ("a", "b")}
    def factory(key, title, subtitle, meta, badge, cover):
        return SimpleNamespace(key=key, title=title, subtitle=subtitle)
    rows = [factory(k, "Title", "Author", "", "", None) for k in objects]
    card, = collapse_document_rows(rows, objects, factory)
    selected = []
    actions = []
    window = SimpleNamespace(_library_scope_generation=1)
    page = SimpleNamespace(selection=SimpleNamespace(get_selected_item=lambda: card),
                           detail=SimpleNamespace(empty=lambda *a: None, add_actions=actions.extend))
    def show():
        show_document_card(window, card, page=page, objects=lambda: objects,
                           Gtk=Gtk, select=selected.append)
    show()
    stale = actions[0]
    show()
    stale.emit("clicked")
    assert not selected
    actions[3].emit("clicked")
    actions[2].emit("clicked")
    assert selected == [rows[1]]
    show()
    window._library_scope_generation += 2
    actions[-1].emit("clicked")
    assert selected == [rows[1]]
