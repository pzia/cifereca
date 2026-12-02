"""#4325: named group read selection and canonical settings staging."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.config import Config
from cifereca.core.consultation_scope import ConsultationGroup
from cifereca.gui.library_page_controller import build_library_page
from cifereca.gui.settings_draft import _stage_consultation_groups, SettingsValidationError
from tests.test_core_ui_1129_library_page_controller import _window, _gtk, _page
from tests.test_core_ui_identity_async_recent import _harness


def _groups():
    return {
        "g": ConsultationGroup("Famille", frozenset({"alice"})),
        "empty": ConsultationGroup("Vide", frozenset()),
    }


def test_group_selection_cycles_without_activating_identity():
    host, controls, events, _ = _window()
    host.config = NS(consultation_groups=_groups)
    host._activate_identity = Mock()
    build_library_page(host, Gtk=_gtk(), MasterDetailPage=_page)
    button = controls.primary.children[1]
    for expected in (None, "g", "empty"):
        button.click()
        assert host._library_all_profiles is True
        assert host._library_consultation_group == expected
        assert events[-1][1][0] is False
    button.click()
    assert host._library_all_profiles is False
    assert host._library_scope_generation == 4
    host._activate_identity.assert_not_called()


def test_group_projection_uses_members_and_rejects_removed_group_publication():
    host = _harness()
    groups = _groups()
    host.config = NS(consultation_groups=lambda: groups)
    host.service.identities = [NS(identity_id="alice"), NS(identity_id="bob")]
    host._library_all_profiles = True
    host._library_consultation_group = "g"
    host.service.library_entries_all_profiles = Mock(return_value=[
        {"identity_id": owner, "entry": {"identity_id": owner, "key": owner}}
        for owner in ("alice", "bob")
    ])
    host.refresh_library(False)
    old = host.runner.requests[-1]
    rows = old.work()
    assert [row["identity_id"] for row in rows] == ["alice"]
    groups.pop("g")
    old.ok(rows)
    assert host.library_shown == []
    assert host.runner.requests[-1].work() == []
    assert host.service.library_entries_all_profiles.call_count == 1


def test_settings_draft_prunes_removed_member_but_keeps_other_group_fields(tmp_path):
    draft = Config(tmp_path / "config.json")
    draft.set("consultation_groups", [
        {"id": "g", "name": "Famille", "members": ["alice", "bob"]},
        {"id": "empty", "name": "Vide", "members": []},
    ])
    _stage_consultation_groups(draft, {}, {"bob"})
    assert draft.get("consultation_groups") == [
        {"id": "g", "name": "Famille", "members": ["alice"]},
        {"id": "empty", "name": "Vide", "members": []},
    ]
    assert not draft.path.exists()


def test_settings_draft_explicit_replacement_is_validated_before_save(tmp_path):
    draft = Config(tmp_path / "config.json")
    draft.set("identities", [{"id": "alice", "label": "Alice"}])
    groups = _groups()
    _stage_consultation_groups(draft, {"consultation_groups": groups}, set())
    assert draft.consultation_groups() == groups
    with pytest.raises(SettingsValidationError):
        _stage_consultation_groups(draft, {
            "consultation_groups": {"g": ConsultationGroup("Wrong", frozenset({"bob"}))},
        }, set())
    assert draft.consultation_groups() == groups
    assert not draft.path.exists()
