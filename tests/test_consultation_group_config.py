"""#4325: groups round-trip through Config without creating identities."""
from copy import deepcopy

import pytest

from cifereca.config import Config
from cifereca.core.consultation_scope import ConsultationGroup


def _config(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.set("identities", [
        {"id": "a", "label": "Alice", "directory_name": "alice"},
        {"id": "b", "label": "Bob", "directory_name": "bob"},
    ])
    return cfg


def test_groups_persist_in_canonical_config_without_identity_or_account_change(tmp_path):
    cfg = _config(tmp_path)
    identities = deepcopy(cfg.identities())
    accounts = deepcopy(cfg.provider_accounts())
    groups = {
        "a": ConsultationGroup("Enfants", frozenset({"a", "b"})),
        "empty": ConsultationGroup("Vide", frozenset()),
    }
    cfg.set_consultation_groups(groups)
    cfg.save()
    loaded = Config(cfg.path)
    assert loaded.consultation_groups() == groups
    assert loaded.identities() == identities
    assert loaded.provider_accounts() == accounts
    assert loaded.identity("empty") is None


def test_removed_profile_and_group_do_not_widen_scope(tmp_path):
    cfg = _config(tmp_path)
    cfg.set_consultation_groups({"g": ConsultationGroup("Groupe", frozenset({"a", "b"}))})
    cfg.set("identities", [cfg.identity("a")])
    assert cfg.consultation_groups()["g"].members == {"a"}
    cfg.set_consultation_groups({})
    cfg.save()
    assert Config(cfg.path).consultation_groups() == {}


def test_invalid_replacement_does_not_change_config(tmp_path):
    cfg = _config(tmp_path)
    cfg.set_consultation_groups({"g": ConsultationGroup("Groupe", frozenset({"a"}))})
    before = deepcopy(cfg.data)
    with pytest.raises(ValueError):
        cfg.set_consultation_groups({
            "valid": ConsultationGroup("Valide", frozenset({"a"})),
            "invalid": ConsultationGroup("Inconnu", frozenset({"g"})),
        })
    assert cfg.data == before


def test_malformed_and_duplicate_records_cannot_select_a_group(tmp_path):
    cfg = _config(tmp_path)
    cfg.set("consultation_groups", [
        {"id": "g", "name": "First", "members": ["a"]},
        {"id": "g", "name": "Second", "members": ["b"]},
        {"id": "g", "name": "Third", "members": ["a"]},
        {"id": "bad", "name": "Bad", "members": [{"id": "a"}]},
        {"id": "gone", "name": "Gone", "members": ["removed"]},
        {"id": "valid", "name": "Valid", "members": ["b"]},
    ])
    assert cfg.consultation_groups() == {
        "gone": ConsultationGroup("Gone", frozenset()),
        "valid": ConsultationGroup("Valid", frozenset({"b"})),
    }
