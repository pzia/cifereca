"""#8753: profile labels are live presentation, not consultation authority."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.gui.consultation_profile_label import consultation_profile_label
from cifereca.gui.recent_rows import project_recent_rows


def service(*profiles):
    return NS(identities=[NS(identity_id=owner, label=label) for owner, label in profiles])


@pytest.mark.parametrize(("profiles", "owner", "expected"), [
    ([("default", "Ma bibliothèque")], "default", "Ma bibliothèque"),
    ([("a", "Même nom"), ("b", "Même nom")], "b", "Même nom"),
    ([("a", "Nom A")], "deleted", "Profil indisponible"),
    ([("a", "Nom A"), ("a", "Nom B")], "a", "Profil indisponible"),
    ([("a", "")], "a", "Profil sans nom"),
    ([("a", "Nom\ntechnique")], "a", "Profil sans nom"),
    ([("a", "Nom A")], None, "Profil indisponible"),
])
def test_profile_label_uses_exact_live_identity(profiles, owner, expected):
    assert consultation_profile_label(service(*profiles), owner) == expected


def test_foreign_recent_label_changes_without_rewriting_owner_or_key():
    host = service(("a", "A"), ("default", "Ma bibliothèque"))
    item = {
        "identity_id": "default", "placement_id": "p",
        "_consultation_recent_foreign": True,
        "_consultation_recent_key": "recent:7:default:p",
        "title": "Livre témoin",
    }
    original = dict(item)
    rows, objects = project_recent_rows(
        [item], row_factory=lambda *args: args, identity_service=host,
    )
    assert rows[0][3].endswith("Profil : Ma bibliothèque")
    assert rows[0][0] == item["_consultation_recent_key"]
    assert objects[rows[0][0]] is item
    host.identities[1] = NS(identity_id="default", label="Renommé")
    rows, _ = project_recent_rows(
        [item], row_factory=lambda *args: args, identity_service=host,
    )
    assert rows[0][3].endswith("Profil : Renommé")
    assert item == original


@pytest.mark.parametrize("kind", ["loans", "history"])
def test_inventory_row_uses_label_without_changing_observation(monkeypatch, kind):
    from cifereca.gui import consultation_inventory as gui
    from cifereca.core.consultation_inventory import InventoryObservation

    item = InventoryObservation("exact", "default", "provider", "Livre", "Auteur",
                                "digital", "")
    scope = object()
    row_factory = Mock(return_value=NS())
    page = NS(show_rows=Mock())
    window = NS(service=service(("default", "Ma bibliothèque")),
                loan_page=page, history_page=page,
                _consultation_inventory_states={
                    kind: {"scope": scope, "rows": (item,), "visible": {}},
                })
    monkeypatch.setattr(gui, "_library_scope", lambda _: scope)
    monkeypatch.setattr(gui, "_same_library_scope", lambda a, b: a is b)
    gui.render_inventory(window, kind, row_factory=row_factory)
    assert row_factory.call_args.args[0] == "exact"
    assert row_factory.call_args.args[3].startswith("Profil : Ma bibliothèque ·")
    assert window._consultation_inventory_states[kind]["visible"]["exact"] is item
    assert row_factory.return_value._consultation_inventory_observation is item
