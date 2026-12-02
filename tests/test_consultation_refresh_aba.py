"""#4325: obsolete automatic local refresh cannot restart after scope ABA."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.gui.consultation_search import invalidate_consultation_search
from cifereca.gui.search_snapshot_refresh import invalidate_search_snapshot
from tests.test_search_snapshot_refresh import _window, _row


def test_scope_change_retires_coalesced_refresh_even_after_aba():
    host = _window()
    host.service.search_known_catalog = Mock(return_value=[_row()])
    invalidate_search_snapshot(host)
    invalidate_search_snapshot(host)
    assert host._search_snapshot_again is True
    task = host.tasks[0]
    rows = task.work()
    invalidate_consultation_search(host)
    invalidate_consultation_search(host)
    task.done(rows)
    assert len(host.tasks) == 1
    assert host._search_snapshot_pending is None
    assert host._search_snapshot_again is False
    assert not host._search_local_objects


def test_replaced_service_cannot_publish_or_restart_coalesced_refresh():
    host = _window()
    host.service.search_known_catalog = Mock(return_value=[_row()])
    invalidate_search_snapshot(host)
    invalidate_search_snapshot(host)
    task = host.tasks[0]
    rows = task.work()
    host.service = NS(current_identity=NS(identity_id="alice"),
                      search_known_catalog=Mock())
    task.done(rows)
    assert len(host.tasks) == 1
    assert not host._search_local_objects
    host.service.search_known_catalog.assert_not_called()
