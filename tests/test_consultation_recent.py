"""#4325 recent aggregate reads preserve independent owner placements."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.gui.consultation_recent import read_consultation_recent


def test_recent_aggregate_filters_roster_preserves_collisions_and_hides_foreign_paths():
    def recent(*, identity_id, limit):
        return [
            {"identity_id": identity_id, "placement_id": "same",
             "artifact_id": "artifact", "title": "Livre", "acquired_at": 10,
             "path": "/private", "thumbnail_url": "private",
             "metadata": {"secret": "secret", "publisher": "Éditeur"}},
            {"identity_id": "removed", "placement_id": "bad", "artifact_id": "bad"},
        ]
    service = NS(identities=[NS(identity_id="a"), NS(identity_id="b")],
                 recent_acquisitions=Mock(side_effect=recent))
    rows = read_consultation_recent(service, frozenset({"a", "b", "removed"}), viewer="a")
    assert [r["identity_id"] for r in rows] == ["a", "b"]
    assert len({r["_consultation_recent_key"] for r in rows}) == 2
    assert rows[0]["path"] == "/private"
    assert "path" not in rows[1] and rows[1]["thumbnail_url"] is None
    assert rows[1]["metadata"] == {"publisher": "Éditeur"}
    assert service.recent_acquisitions.call_count == 2


def test_empty_recent_group_no_read_and_global_limit():
    service = NS(identities=[NS(identity_id="a"), NS(identity_id="b")],
                 recent_acquisitions=Mock(side_effect=lambda *, identity_id, limit: [
                     {"identity_id": identity_id, "placement_id": identity_id,
                      "artifact_id": "artifact", "acquired_at": 2 if identity_id == "b" else 1}
                 ]))
    assert read_consultation_recent(service, frozenset(), viewer="a") == []
    service.recent_acquisitions.assert_not_called()
    rows = read_consultation_recent(service, frozenset({"a", "b"}), viewer="a", limit=1)
    assert [r["identity_id"] for r in rows] == ["b"]
