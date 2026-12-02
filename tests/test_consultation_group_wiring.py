"""#4325: named group read selection and canonical settings staging."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.config import Config
from cifereca.core.consultation_scope import ConsultationGroup
from cifereca.gui.library_page_controller import (
    build_library_page, select_library_consultation, invalidate_library_consultation,
)
from cifereca.gui.settings_consultation_groups import capture_group_editors
from cifereca.gui.settings_draft import _stage_consultation_groups, SettingsValidationError
from tests.test_core_ui_1129_library_page_controller import _window, _gtk, _page
from tests.test_core_ui_identity_async_recent import _harness


def _groups():
    return {
        "g": ConsultationGroup("Famille", frozenset({"alice"})),
        "empty": ConsultationGroup("Vide", frozenset()),
    }


def test_direct_group_selection_never_activates_identity():
    host, controls, events, _ = _window()
    host.config = NS(consultation_groups=_groups)
    host._activate_identity = Mock()
    build_library_page(host, Gtk=_gtk(), MasterDetailPage=_page)
    button = controls.primary.children[1]
    select_library_consultation(host, button, all_profiles=True, group_key="empty")
    assert host._library_all_profiles is True
    assert host._library_consultation_group == "empty"
    assert host._library_scope_generation == 1
    select_library_consultation(host, button, all_profiles=True, group_key="missing")
    assert host._library_scope_generation == 1
    select_library_consultation(host, button, all_profiles=True, group_key="g")
    assert host._library_consultation_group == "g"
    select_library_consultation(host, button, all_profiles=False)
    assert host._library_all_profiles is False
    assert host._library_scope_generation == 3
    assert events[-1][1][0] is False
    host._activate_identity.assert_not_called()


def test_committed_group_change_retires_selection_even_for_aba():
    host, controls, events, _ = _window()
    host.config = NS(consultation_groups=_groups)
    build_library_page(host, Gtk=_gtk(), MasterDetailPage=_page)
    select_library_consultation(
        host, controls.primary.children[1], all_profiles=True, group_key="g",
    )
    host._library_entries_cache = [{"old": True}]
    invalidate_library_consultation(host)
    invalidate_library_consultation(host)
    assert host._library_scope_generation == 3
    assert host._library_entries_cache == []
    assert host._library_consultation_group == "g"
    assert events[-1][1][0] is False


def test_group_editor_capture_excludes_deleted_profile_and_validates_name():
    identities = [
        {"id": NS(get_text=lambda: "alice")},
        {"id": NS(get_text=lambda: "bob"), "deleted": True},
    ]
    editors = {"g": {
        "name": NS(get_text=lambda: " Famille "),
        "checks": {
            "alice": NS(get_active=lambda: True),
            "bob": NS(get_active=lambda: True),
        },
    }}
    assert capture_group_editors(editors, identities) == {
        "g": ConsultationGroup("Famille", frozenset({"alice"})),
    }
    editors["g"]["name"] = NS(get_text=lambda: " ")
    with pytest.raises(SettingsValidationError):
        capture_group_editors(editors, identities)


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
