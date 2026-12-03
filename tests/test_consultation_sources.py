from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.gui.consultation_sources import configured_source_counts, update_consultation_sources


def test_configured_sources_filter_members_and_never_export_credentials():
    rows = [
        {"identity_id": "a", "provider": "paris", "password": "secret"},
        {"identity_id": "b", "provider": "paris", "credential_id": "private"},
        {"identity_id": "b", "provider": "paris", "credential_id": "other"},
        {"identity_id": "deleted", "provider": "paris"},
        {"identity_id": "b", "provider": "invalid provider"},
    ]
    assert configured_source_counts(rows, members=frozenset({"b"})) == (("b", "paris", 2),)
    assert configured_source_counts(rows, members=frozenset()) == ()


def test_source_summary_is_read_only_and_profile_actions_unchanged(monkeypatch):
    label = NS(set_visible=Mock(), set_label=Mock())
    config = NS(provider_accounts=Mock(return_value=[
        {"identity_id": "b", "provider": "paris", "credential_id": "private"},
    ]))
    svc = NS(config=config)
    window = NS(service=svc, _consultation_sources_summary=label,
                _library_all_profiles=True, _refresh_sync_page=Mock())
    monkeypatch.setattr("cifereca.gui.consultation_sources._library_scope",
                        lambda _: (svc, 0, "a", 0, 0, object(), frozenset({"b"})))
    update_consultation_sources(window)
    assert "b — paris : 1" in label.set_label.call_args.args[0]
    assert "private" not in label.set_label.call_args.args[0]
    assert "profil actif" in label.set_label.call_args.args[0]
    window._refresh_sync_page.assert_not_called()
    window._library_all_profiles = False
    update_consultation_sources(window)
    label.set_visible.assert_called_with(False)
