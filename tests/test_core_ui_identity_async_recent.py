from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from cifereca.gui import library_refresh


SOURCE = Path(__file__).resolve().parents[1] / "src/cifereca/gui/main_window.py"


def _harness():
    """Exercise actual MainWindow callbacks without requiring a GTK display."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    cls = next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == "MainWindow")
    methods = [
        x for x in cls.body
        if isinstance(x, ast.FunctionDef)
        and x.name in {"_identity_request_current", "refresh_recent", "refresh_library"}
    ]
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, *methods], type_ignores=[]))
    ns = {"library_refresh": library_refresh}
    exec(compile(module, str(SOURCE), "exec"), ns)
    class Runner:
        def __init__(self):
            self.requests = []

        def submit(self, title, work, ok, err=None, **kwargs):
            self.requests.append(NS(work=work, ok=ok, err=err, kwargs=kwargs))
    Host = type("Host", (), {name: ns[name] for name in (
        "_identity_request_current", "refresh_recent", "refresh_library",
    )})
    service = NS(
        current_identity=NS(identity_id="alice"),
        recent_acquisitions=lambda *, identity_id: [{"identity_id": identity_id}],
        library_entries=lambda *, identity_id, scan: [{"identity_id": identity_id}],
    )
    host = Host()
    host.service = service
    host.runner = Runner()
    host._identity_context_generation = 1
    host._recent_refresh_pending = False
    host._library_refresh_pending = False
    host.diagnostics = NS(add=lambda *a, **kw: pytest.fail("stale diagnostic"))
    host.show_error = lambda *a: pytest.fail("stale error toast")
    host.recent_shown = []
    host.library_shown = []
    host._show_recent_entries = lambda items: host.recent_shown.append(items)
    host._show_library_entries = lambda items: host.library_shown.append(items)
    return host


def _change_identity(host, identity_id):
    host.service.current_identity = NS(identity_id=identity_id)
    host._identity_context_generation += 1


def test_recent_refresh_scopes_work_and_restarts_after_identity_change():
    host = _harness()
    host.refresh_recent()
    alice = host.runner.requests[-1]
    _change_identity(host, "bob")
    # A queued *read-only Core* task is still admitted for Alice, even
    # when the visible GTK identity is Bob. Only rendering is discarded.
    assert alice.work() == [{"identity_id": "alice"}]
    alice.ok(alice.work())
    assert host.recent_shown == []
    assert len(host.runner.requests) == 2

    bob = host.runner.requests[-1]
    assert bob.work() == [{"identity_id": "bob"}]
    bob.ok(bob.work())
    assert host.recent_shown == [[{"identity_id": "bob"}]]
    assert host._recent_refresh_pending is False


def test_recent_error_from_previous_identity_is_neither_reported_nor_displayed():
    host = _harness()
    host.refresh_recent(control=object())
    alice = host.runner.requests[-1]
    _change_identity(host, "bob")
    alice.err(RuntimeError("private old identity failure"))
    assert host.recent_shown == []
    assert len(host.runner.requests) == 2
    assert host.runner.requests[-1].work() == [{"identity_id": "bob"}]


@pytest.mark.parametrize("method, shown", [
    ("refresh_recent", "recent_shown"),
    ("refresh_library", "library_shown"),
])
def test_identity_a_b_a_cannot_render_results_from_previous_generation(method, shown):
    host = _harness()
    getattr(host, method)()
    alice = host.runner.requests[-1]
    _change_identity(host, "bob")
    _change_identity(host, "alice")
    alice.ok([{"identity_id": "alice", "old": True}])
    assert getattr(host, shown) == []
    assert len(host.runner.requests) == 2
    fresh = host.runner.requests[-1]
    fresh.ok([{"identity_id": "alice", "new": True}])
    assert getattr(host, shown) == [[{"identity_id": "alice", "new": True}]]


@pytest.mark.parametrize("callback", ["ok", "err"])
def test_library_stale_result_or_error_reschedules_active_identity(callback):
    host = _harness()
    host.refresh_library()
    old = host.runner.requests[-1]
    _change_identity(host, "bob")
    if callback == "ok":
        old.ok([{"identity_id": "alice"}])
    else:
        old.err(RuntimeError("private failure"))
    assert host.library_shown == []
    assert len(host.runner.requests) == 2
    new = host.runner.requests[-1]
    assert new.work() == [{"identity_id": "bob"}]
    new.ok(new.work())
    assert host.library_shown == [[{"identity_id": "bob"}]]


def test_identity_change_clears_recent_list_and_selected_detail_immediately():
    tree = ast.parse(SOURCE.with_name("identity_activation_controller.py").read_text(encoding="utf-8"))
    method = next(x for x in tree.body if isinstance(x, ast.FunctionDef) and x.name == "activate_identity")
    body = ast.unparse(method)
    assert "window._recent_entries_cache = []" in body
    assert "window._recent_objects = {}" in body
    assert "window.recent_page.clear_rows()" in body
    assert 'window.recent_page.detail.empty(' in body


def test_queued_recent_read_stays_on_original_service_after_rebind_and_aba():
    host = _harness()
    first = host.service
    called = []
    first.recent_acquisitions = lambda *, identity_id: (
        called.append(identity_id) or [{"identity_id": identity_id}]
    )
    host.refresh_recent()
    queued = host.runner.requests[-1]
    _change_identity(host, "bob")
    _change_identity(host, "alice")
    host.service = NS(
        current_identity=NS(identity_id="alice"),
        recent_acquisitions=lambda *, identity_id: (_ for _ in ()).throw(
            AssertionError("worker used rebound Core service")
        ),
    )
    assert queued.work() == [{"identity_id": "alice"}]
    assert called == ["alice"]
    # With the same displayed identity and generations, a different Core
    # instance still cannot consume the first task's GTK publication.
    host.recent_shown.clear()
    queued.ok([{"identity_id": "alice", "private": True}])
    assert host.recent_shown == []


def test_queued_recent_read_survives_window_close_without_retargeting():
    host = _harness()
    host.refresh_recent()
    pending = host.runner.requests[-1]
    host._closed = True
    assert pending.work() == [{"identity_id": "alice"}]
    pending.ok([{"identity_id": "alice"}])
    assert host.recent_shown == []
    assert len(host.runner.requests) == 1


def test_library_core_replacement_does_not_execute_or_publish_queued_scan():
    from unittest.mock import Mock
    host = _harness()
    first = host.service
    first.catalog_scan = Mock()
    first.library_entries = Mock()
    host.refresh_library(True, control=object(), refresh_covers=True)
    old = host.runner.requests[-1]
    host.service = NS(current_identity=NS(identity_id="alice"),
                      catalog_scan=Mock(), library_entries=Mock())
    assert old.work() == []
    old.ok([{"identity_id": "alice", "private": True}])
    for service in (first, host.service):
        service.catalog_scan.assert_not_called()
        service.library_entries.assert_not_called()
    assert host.library_shown == []


def test_library_removed_identity_blocks_queued_scan_without_retargeting():
    from unittest.mock import Mock
    host = _harness()
    identities = {"alice": host.service.current_identity}
    host.service.identity_by_id = identities.get
    host.service.catalog_scan = Mock()
    host.service.library_entries = Mock()
    host.refresh_library(True, control=object(), refresh_covers=True)
    old = host.runner.requests[-1]
    identities.pop("alice")
    _change_identity(host, "bob")
    assert old.work() == []
    host.service.catalog_scan.assert_not_called()
    host.service.library_entries.assert_not_called()


@pytest.mark.parametrize("completion", ["ok", "err"])
@pytest.mark.parametrize("explicit", [False, True])
def test_recent_postcommit_invalidation_coalesces_one_fresh_read(completion, explicit):
    host = _harness()
    host.refresh_recent(control=object() if explicit else None)
    before_commit = host.runner.requests[-1]
    library_refresh.invalidate_recent(host)
    library_refresh.invalidate_recent(host)
    assert len(host.runner.requests) == 1
    getattr(before_commit, completion)(
        [{"title": "before commit"}] if completion == "ok" else RuntimeError("old read")
    )
    assert host.recent_shown == []
    assert len(host.runner.requests) == 2
    host.runner.requests[-1].ok([{"title": "after commit"}])
    assert host.recent_shown == [[{"title": "after commit"}]]
    assert host._recent_refresh_pending is False
    assert len(host.runner.requests) == 2


def test_recent_postcommit_invalidation_rebinds_replaced_core():
    host = _harness()
    host.refresh_recent()
    old = host.runner.requests[-1]
    host.service = NS(current_identity=NS(identity_id="alice"),
                      recent_acquisitions=lambda **_: [{"title": "new core"}])
    library_refresh.invalidate_recent(host)
    assert len(host.runner.requests) == 2
    old.ok([{"title": "old core"}])
    assert host.recent_shown == []
    fresh = host.runner.requests[-1]
    fresh.ok(fresh.work())
    assert host.recent_shown == [[{"title": "new core"}]]


def test_recent_postcommit_invalidation_never_restarts_after_close():
    host = _harness()
    host.refresh_recent()
    pending = host.runner.requests[-1]
    library_refresh.invalidate_recent(host)
    host._closed = True
    pending.ok([])
    library_refresh.invalidate_recent(host)
    assert len(host.runner.requests) == 1
    assert host.recent_shown == []


def test_startup_projection_reads_while_connection_has_no_result():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from cifereca.gui import startup_coordinator
    host = _harness()
    host._startup_local_only = True
    host._startup_sync_state = "pending"
    host.service.local_library_entries = lambda *, identity_id: [{"identity_id": identity_id, "local": True}]
    idle = []
    blocked, release = Event(), Event()
    def connect(*, local_ready):
        host.service._source_context_epoch = 1
        local_ready()
        blocked.set()
        assert release.wait(5), "synthetic provider release missing"
        return {"connected": [], "errors": {}}
    host.service.connect_configured = lambda: pytest.fail("legacy connection")
    host.service.connect_configured_for_startup = connect
    startup_coordinator.connect_configured_sources(host, idle_add=idle.append)
    assert len(host.runner.requests) == 1
    connection = host.runner.requests[0]
    with ThreadPoolExecutor(max_workers=3) as pool:
        future = pool.submit(connection.work)
        try:
            assert blocked.wait(5)
            assert not future.done()
            assert len(idle) == 1
            idle[0]()  # actual connection worker still blocked
            assert len(host.runner.requests) == 3
            reads = [(request, pool.submit(request.work)) for request in host.runner.requests[1:]]
            for request, read in reads:
                request.ok(read.result(timeout=5))
            assert not future.done()
            assert host.library_shown == [[{"identity_id": "alice", "local": True}]]
            assert host.recent_shown == [[{"identity_id": "alice"}]]
            library_refresh.refresh_startup_local_views(host)
            assert len(host.runner.requests) == 3
        finally:
            release.set()
        future.result(timeout=5)


def test_opening_commit_promotes_library_once_after_local_read():
    host = _harness()
    host._startup_local_only = True
    host.service.local_library_entries = lambda **_: [{"title": "local"}]
    host.service.library_entries = lambda **_: [{"title": "canonical"}]
    host.refresh_library()
    old = host.runner.requests[-1]
    library_refresh.startup_sync_outcome(host, "success")
    library_refresh.invalidate_library(host)
    old.ok(old.work())
    assert host.library_shown == []
    assert len(host.runner.requests) == 2
    new = host.runner.requests[-1]
    new.ok(new.work())
    assert host.library_shown == [[{"title": "canonical"}]]


@pytest.mark.parametrize("status", ["partial", "failed"])
def test_failed_or_partial_opening_does_not_promote_persisted_rights(status):
    host = _harness()
    host._startup_local_only = True
    calls = []
    def local_read(**kwargs):
        calls.append(kwargs)
        return [{"title": "local"}]
    host.service.local_library_entries = local_read
    host.service.library_entries = lambda **_: pytest.fail("unconfirmed rights")
    library_refresh.startup_sync_outcome(host, status)
    host.refresh_library()
    request = host.runner.requests[-1]
    request.ok(request.work())
    assert host.library_shown == [[{"title": "local"}]]
    assert calls == ([{"identity_id": "alice", "include_unconfirmed": True}]
                     if status == "partial" else [{"identity_id": "alice"}])
    if status == "partial":
        host.service.library_entries = lambda **_: [{"title": "canonical"}]
        library_refresh.startup_sync_outcome(host, "success")
        library_refresh.invalidate_library(host)
        request = host.runner.requests[-1]
        request.ok(request.work())
        assert host.library_shown[-1] == [{"title": "canonical"}]


@pytest.mark.parametrize("completion", ["ok", "err"])
def test_failed_retry_retires_confirmed_library_and_coalesces_unconfirmed_read(completion):
    host = _harness()
    host._startup_local_only = False
    host._startup_sync_state = "success"
    labels = []
    host.library_page = NS(subtitle_label=NS(set_label=labels.append))
    host.service.library_entries = lambda **_: [{"title": "Previously confirmed"}]
    host.service.local_library_entries = lambda **kw: (
        [{"title": "Historical", "state": "remote_unconfirmed"}]
        if kw.get("include_unconfirmed") is True else pytest.fail("lost notices")
    )
    host.refresh_library()
    first = host.runner.requests[-1]
    first.ok(first.work())
    host.refresh_recent()
    recent = host.runner.requests[-1]
    recent.ok(recent.work())
    host.refresh_library()
    old = host.runner.requests[-1]
    library_refresh.startup_sync_outcome(host, "failed")
    assert host._startup_sync_state == "stale"
    assert host.library_shown[-1] == []
    assert host._library_loaded_scope is None
    assert "indisponible" in labels[-1]
    assert host.recent_shown == [[{"identity_id": "alice"}]]
    assert len(host.runner.requests) == 3
    getattr(old, completion)(old.work() if completion == "ok" else RuntimeError("retired read"))
    assert host.library_shown[-1] == []
    assert len(host.runner.requests) == 4
    fresh = host.runner.requests[-1]
    fresh.ok(fresh.work())
    assert host.library_shown[-1] == [{"title": "Historical", "state": "remote_unconfirmed"}]
    assert "indisponible" in labels[-1]
    assert len(host.runner.requests) == 4


def test_failed_retry_from_partial_keeps_notices_unconfirmed_and_refreshes_dates():
    host = _harness()
    host._startup_local_only = False
    host._startup_sync_state = "partial"
    calls = []
    def read(**kwargs):
        calls.append(kwargs)
        return [{"title": "Historical", "state": "remote_unconfirmed"}]
    host.service.local_library_entries = read
    library_refresh.startup_sync_outcome(host, "failed")
    assert host._startup_sync_state == "stale"
    request, = host.runner.requests
    request.ok(request.work())
    assert calls == [{"identity_id": "alice", "include_unconfirmed": True}]
