"""#4325: occurrence facts and guarded transition to real-profile commands."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.gui.consultation_document_cards import occurrence_summary
from cifereca.gui import consultation_profile_navigation as nav
from cifereca.gui import library_page_controller


def test_occurrence_facts_do_not_inherit_other_owners_rights():
    item = {"identity_id": "a", "provider_id": "paris", "placement_id": "p1",
            "media_format": "epub", "local": True,
            "placements": [{"identity_id": "a", "state": "present"},
                           {"identity_id": "b", "state": "present"}],
            "possessions": [{"identity_id": "a", "kind": "loan", "state": "expired",
                             "provider_id": "paris"},
                            {"identity_id": "b", "kind": "owned", "state": "active",
                             "provider_id": "kobo", "password": "secret"}]}
    label, state = occurrence_summary(item)
    assert label == "a · paris · p1"
    assert "1 fichier(s)" in state and "non actif" in state
    assert "Achat" not in state and "kobo" not in state and "secret" not in state
    assert "Droit non attesté" in occurrence_summary({"identity_id": "a", "local": True})[1]


@pytest.mark.parametrize("route", ["loans", "history", "sync"])
def test_profile_navigation_is_explicit_single_use_and_rechecks_scope(monkeypatch, route):
    a, b = NS(identity_id="a"), NS(identity_id="b")
    service = NS(current_identity=a, identity_by_id={"a": a, "b": b}.get)
    host = NS(service=service, _library_all_profiles=True, _route_display_token=object(),
              navigate=Mock())
    host._activate_identity = Mock(side_effect=lambda owner: setattr(service, "current_identity", service.identity_by_id(owner)))
    scope = [service, 0, "a", 0, 0, object(), frozenset({"a", "b"})]
    monkeypatch.setattr(nav, "_library_scope", lambda _: tuple(scope))
    change = Mock(side_effect=lambda window, button, **kw: setattr(window, "_library_all_profiles", False))
    monkeypatch.setattr(library_page_controller, "select_library_consultation", change)
    assert nav.profile_navigation(host, "unknown", route=route) is None
    old = nav.profile_navigation(host, "b", route=route)
    scope[4] += 2
    assert old(None) is False
    host._activate_identity.assert_not_called()
    change.assert_not_called()
    fresh = nav.profile_navigation(host, "b", route=route)
    assert fresh(None) is True
    assert fresh(None) is False
    host._activate_identity.assert_called_once_with("b")
    host.navigate.assert_called_once_with(route)
    assert not host._library_all_profiles


def test_profile_navigation_revokes_route_and_selection(monkeypatch):
    identity = NS(identity_id="b")
    service = NS(identity_by_id=lambda _: identity)
    host = NS(service=service, _library_all_profiles=True, _route_display_token=object())
    monkeypatch.setattr(nav, "_library_scope", lambda _: (service, 0, "a", 0, 0, "all", frozenset({"b"})))
    old = nav.profile_navigation(host, "b", route="loans")
    host._route_display_token = object()
    assert old(None) is False
    assert nav.profile_navigation(host, "b", route="loans", current=lambda: False)(None) is False
