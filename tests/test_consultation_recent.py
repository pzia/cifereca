"""#4325: recent acquisitions are scoped, descriptive, and ABA guarded."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
from cifereca.gui.consultation_recent import (
    read_consultation_recent, foreign_recent_current, invalidate_consultation_recent,
)


def _service():
    def recent(*, identity_id, limit=100):
        return [{"identity_id": identity_id, "placement_id": "same",
                 "artifact_id": "artifact-" + identity_id,
                 "title": "Livre", "acquired_at": 2 if identity_id == "b" else 1,
                 "path": "/private", "thumbnail_url": "https://private",
                 "_exact_local_cover_evidence": object(),
                 "metadata": {"secret": "private", "publisher": "Éditeur"}}]
    return NS(identities=[NS(identity_id="a"), NS(identity_id="b")],
              recent_acquisitions=Mock(side_effect=recent))


def _witness(svc, members, generation=1):
    return (svc, 0, "a", 0, generation, ConsultationScope(ConsultationKind.ALL),
            frozenset(members))


def test_recent_aggregate_preserves_exact_occurrences_without_private_packets():
    svc = _service()
    rows = read_consultation_recent(svc, identity_id="a", witness=_witness(svc, {"a", "b", "deleted"}))
    assert [row["identity_id"] for row in rows] == ["b", "a"]
    foreign, own = rows
    assert foreign["placement_id"] == own["placement_id"] == "same"
    assert foreign["_consultation_recent_key"] != own["placement_id"]
    assert foreign["artifact_id"] == "artifact-b"
    assert foreign["metadata"] == {"publisher": "Éditeur"}
    assert not {"path", "thumbnail_url", "_exact_local_cover_evidence"} & foreign.keys()
    assert own["path"] == "/private"
    assert [call.kwargs["identity_id"] for call in svc.recent_acquisitions.call_args_list] == ["a", "b"]


def test_empty_group_and_replaced_service_do_not_read():
    svc = _service()
    assert read_consultation_recent(svc, identity_id="a", witness=_witness(svc, set())) == []
    assert read_consultation_recent(svc, identity_id="a", witness=_witness(object(), {"b"})) == []
    svc.recent_acquisitions.assert_not_called()


def test_recent_foreign_detail_rejects_scope_aba(monkeypatch):
    svc = _service()
    old = _witness(svc, {"b"})
    new = _witness(svc, {"b"}, generation=3)
    window = NS(_recent_loaded_scope=old)
    row = {"identity_id": "b", "_consultation_recent_foreign": True}
    monkeypatch.setattr("cifereca.gui.consultation_recent._recent_scope", lambda _: old)
    assert foreign_recent_current(window, row)
    monkeypatch.setattr("cifereca.gui.consultation_recent._recent_scope", lambda _: new)
    assert not foreign_recent_current(window, row)


def test_scope_change_retires_pending_recent_and_detail():
    host = NS(recent_page=NS(detail=NS(empty=Mock())), _render_recent=Mock(),
              _recent_refresh_generation=4, _recent_refresh_pending=True,
              _recent_entries_cache=[{}], _recent_objects={"old": {}})
    invalidate_consultation_recent(host)
    assert host._recent_refresh_generation == 5
    assert host._recent_refresh_pending is False
    assert host._recent_loaded_scope is None
    assert host._recent_objects == {}
    host.recent_page.detail.empty.assert_called_once()
    host._render_recent.assert_called_once_with([])


def test_malformed_group_witness_never_falls_back_to_profile_or_ensemble():
    from cifereca.gui.consultation_search import read_local_search
    svc = _service()
    svc.search_known_catalog = Mock()
    witness = (svc, 0, "a", 0, 3, None, frozenset())
    assert read_consultation_recent(svc, identity_id="a", witness=witness) == []
    assert read_local_search(svc, "livre", "all", field="title",
                             identity_id="a", witness=witness) == []
    svc.recent_acquisitions.assert_not_called()
    svc.search_known_catalog.assert_not_called()
