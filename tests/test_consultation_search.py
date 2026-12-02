"""#4325 aggregate known search: exact owner rows, no network or new rights."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
from cifereca.core.consultation_search import search_consultation_known
from cifereca.gui.consultation_search import (
    read_local_search, invalidate_consultation_search,
)


def _service():
    def library(*, identity_id, scan):
        assert scan is False
        return [{
            "key": "same", "identity_id": identity_id,
            "title": "Le livre", "state": "local", "local": True,
            "provider_id": "local", "placement_id": "p-" + identity_id,
            "medium": "digital",
            "metadata": {"secret": "not for foreign UI", "publisher": "Éditeur"},
        }]
    return NS(
        identities=[NS(identity_id="a"), NS(identity_id="b"), NS(identity_id="c")],
        library_entries=Mock(side_effect=library),
        catalog_entries=Mock(return_value=[]),
        search_known_catalog=Mock(side_effect=AssertionError("not aggregate")),
        search=Mock(side_effect=AssertionError("provider")),
    )


def test_known_aggregate_preserves_exact_owner_and_placement():
    svc = _service()
    witness = (svc, 0, "a", 0, 0, ConsultationScope(ConsultationKind.ALL),
               frozenset({"a", "b"}))
    rows = read_local_search(svc, "livre", "all", field="title",
                             identity_id="a", witness=witness)
    assert [row["identity_id"] for row in rows] == ["a", "b"]
    assert rows[0]["key"] == "same"
    assert rows[1]["key"] != rows[0]["key"]
    assert rows[1]["_consultation_source_key"] == "same"
    assert rows[1]["_consultation_foreign"] is True
    assert rows[1]["placement_id"] == "p-b"
    assert rows[1]["medium"] == "digital"
    assert rows[1]["metadata"] == {"publisher": "Éditeur"}
    assert rows[1]["thumbnail_url"] is None
    svc.catalog_entries.assert_called_once_with()
    assert [call.kwargs["identity_id"] for call in svc.library_entries.call_args_list] == ["a", "b"]
    svc.search.assert_not_called()


def test_group_excluding_viewer_never_reads_its_private_catalogue_or_library():
    svc = _service()
    svc.catalog_entries.return_value = [{
        "identity_id": "a", "title": "Le livre privé", "catalog_entry_id": "private",
    }]
    own, foreign = search_consultation_known(
        svc, "livre", "all", field="title",
        members=frozenset({"b", "deleted"}), viewer="a",
    )
    assert own == []
    assert [row["identity_id"] for row in foreign] == ["b"]
    svc.library_entries.assert_called_once_with(identity_id="b", scan=False)


def test_empty_group_does_not_read_member_catalogue_or_library():
    svc = _service()
    assert search_consultation_known(
        svc, "livre", "all", field="title", members=frozenset(), viewer="a",
    ) == ([], [])
    svc.catalog_entries.assert_not_called()
    svc.library_entries.assert_not_called()


def test_scope_transition_retires_loaded_search_and_pending_generation():
    window = NS(_search_mode="local", _search_generation=7,
                _search_local_objects={"old": {}}, _loaded_search_context=object(),
                _populate_local_search=Mock(), _search_selected=Mock(),
                _cancel_cached_book_details=Mock(), _reset_search_enter=Mock())
    invalidate_consultation_search(window)
    assert window._search_generation == 8
    assert window._search_local_objects == {}
    assert window._loaded_search_context is None
    window._populate_local_search.assert_called_once_with([])
    window._search_selected.assert_called_once_with(None)


def test_public_cursor_read_and_projection_once_never_relabelled_as_foreign(monkeypatch):
    from cifereca.core import consultation_search as module

    svc = _service()
    page = object()
    cursor = Mock(return_value=page)

    def merge(rows, current_page, *, identity_id, mirror_identity_ids):
        assert current_page is page
        assert identity_id == "a"
        assert mirror_identity_ids == frozenset({"a", "b", "c"})
        assert {row["identity_id"] for row in rows} == mirror_identity_ids
        return [{
            "key": "public", "source": "notice_c_public",
            "identity_id": identity_id,
        }, *rows]

    project = Mock(side_effect=merge)
    monkeypatch.setattr(module, "_known_public_c_page", cursor)
    monkeypatch.setattr(module, "merge_public_notice_c_known_rows", project)
    own, foreign = module.search_consultation_known(
        svc, "livre", "all", field="title",
        members=frozenset({"a", "b", "c", "removed"}), viewer="a",
    )
    cursor.assert_called_once_with(svc, "livre", "all", field="title")
    project.assert_called_once()
    public = [row for row in own if row.get("source") == "notice_c_public"]
    assert len(public) == 1 and public[0]["identity_id"] == "a"
    assert len(foreign) == 2
    assert all(w["entry"].get("source") != "notice_c_public" for w in foreign)


def test_empty_group_still_reads_independent_public_c_once(monkeypatch):
    from cifereca.core import consultation_search as module

    svc = _service()
    page = object()
    cursor = Mock(return_value=page)
    public = {"key": "public", "source": "notice_c_public", "identity_id": "a"}
    project = Mock(return_value=[public])
    monkeypatch.setattr(module, "_known_public_c_page", cursor)
    monkeypatch.setattr(module, "merge_public_notice_c_known_rows", project)
    own, foreign = module.search_consultation_known(
        svc, "livre", "all", field="title",
        members=frozenset(), viewer="a",
    )
    assert own == [public] and foreign == []
    cursor.assert_called_once_with(svc, "livre", "all", field="title")
    project.assert_called_once_with([], page, identity_id="a", mirror_identity_ids=frozenset())
    svc.catalog_entries.assert_not_called()
    svc.library_entries.assert_not_called()


def test_online_request_is_not_cancelled_by_local_consultation_transition():
    window = NS(_search_mode="local", _search_generation=7,
                _online_pending_key=object(), _online_pending_generation=7,
                _populate_local_search=Mock())
    invalidate_consultation_search(window)
    assert window._search_generation == 7
    window._populate_local_search.assert_not_called()
