"""#8478: exact UI command admission, offline, using the existing runner."""
from types import SimpleNamespace as NS

import pytest

from cifereca.gui.startup_lifecycle import connection_caller, explicit_opening_request
from cifereca.task_queue import TaskPriority
from tests.test_core_ui_8477_provider_reload_delta import _rig
from tests.test_core_ui_task_progress_correlation import host  # noqa: F401


def _window():
    window, calls, _, submissions, invoked, posted = _rig()
    window._source_inventory_startup_connection_seen = False
    window.service.last_loans = []
    window._populate_loans = lambda rows: None
    window._activity_result = lambda *a, **kw: None
    window._render_dashboard = lambda: None
    syncs = []
    window.run_opening_sync = lambda: syncs.append((
        getattr(window, "_source_inventory_startup_pending", False),
        getattr(window, "_opening_sync_explicit_request", False),
    ))
    return window, submissions, invoked, posted, syncs


def _request(window, category):
    with connection_caller(window, category):
        window._connect_sources_if_open()


def test_startup_burst_and_late_duplicate_only_admit_one_connection_and_opening():
    window, submitted, invoked, posted, syncs = _window()
    for _ in range(5):
        _request(window, "startup/connect_configured")
    assert len(submitted) == 1
    args, kw = submitted[0]
    assert kw["origin"] == "automatic"
    result = args[1]()
    # A connection sweep itself revokes the source context. That is not
    # another startup mission, even while its terminal receipt is queued.
    window.service._source_context_epoch = 2
    _request(window, "startup/connect_configured")
    assert len(submitted) == 1
    args[2](result)
    assert len(posted) == 1 and invoked == ["startup/connect_configured"]
    _request(window, "startup/connect_configured")
    assert len(submitted) == 1
    posted.pop()()
    assert syncs == [(True, False)]
    assert window._startup_connection_reservation is None
    assert window._provider_connect_caller_hint is None


def test_explicit_reconnect_before_startup_receipt_is_not_suppressed():
    window, submitted, invoked, posted, syncs = _window()
    _request(window, "startup/connect_configured")
    _request(window, "explicit_refresh")
    assert len(submitted) == 2
    assert [kw["origin"] for _, kw in submitted] == ["automatic", "user"]
    for args, _ in submitted:
        args[2](args[1]())
    assert invoked == ["startup/connect_configured", "explicit_refresh"]
    assert len(posted) == 2
    for callback in posted:
        callback()
    assert syncs == [(True, False), (False, True)]
    assert window._opening_sync_explicit_request is False


@pytest.mark.parametrize("failure", ["worker", "projection", "submission"])
def test_failed_startup_releases_only_its_reservation(failure):
    window, submitted, invoked, posted, syncs = _window()
    if failure == "submission":
        normal = window.runner.submit
        def fail(*a, **kw):
            raise RuntimeError("synthetic submission failure")
        window.runner.submit = fail
        with pytest.raises(RuntimeError):
            _request(window, "startup/connect_configured")
        window.runner.submit = normal
    else:
        _request(window, "startup/connect_configured")
        args, _ = submitted.pop()
        if failure == "worker":
            args[3](RuntimeError("synthetic worker failure"))
        else:
            normal = window._populate_accounts
            def fail():
                raise RuntimeError("synthetic GTK projection failure")
            window._populate_accounts = fail
            with pytest.raises(RuntimeError):
                args[2](args[1]())
            window._populate_accounts = normal
    assert window._startup_connection_reservation is None
    assert not posted and not syncs
    _request(window, "startup/connect_configured")
    assert len(submitted) == 1


def test_deferred_connection_receipt_never_opens_sync_on_replaced_core():
    window, submitted, invoked, posted, syncs = _window()
    _request(window, "startup/connect_configured")
    args, _ = submitted[0]
    args[2](args[1]())
    assert len(posted) == 1
    window.service = NS(last_loans=[])
    posted[0]()
    assert syncs == []


def test_control_less_explicit_opening_is_independent_of_partial_automatic_work(host):
    window = host.window
    original = window.service.opening_sync

    def partial(progress, *, deep):
        original(progress, deep=deep)
        return {"identities": [{"status": "partial", "errors": 0}]}
    window.service.opening_sync = partial
    host.start(window)
    host.dispatch_until(lambda: host.calls == [False] and len(window._active_tasks) == 1)
    for _ in range(4):
        host.start(window)
    host.dispatch_remaining()
    assert host.calls == [False] and window.runner._count == 1
    with explicit_opening_request(window):
        host.start(window)
    assert window._opening_sync_explicit_request is False
    host.dispatch_until(lambda: len(host.calls) == 2 and len(window._active_tasks) == 2)
    assert len(window.runner._coalesced) == 1
    assert any(priority == int(TaskPriority.USER_ACTION)
               for priority, _, _ in window._active_tasks.values())
    for gate in host.gates:
        gate.set()
    host.dispatch_until(lambda: window.runner._count == 0)
    host.dispatch_remaining()
    assert host.calls == [False, False]  # no retry induced by PARTIAL
    assert not window.runner._coalesced
