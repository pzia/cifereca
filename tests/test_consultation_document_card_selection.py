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
