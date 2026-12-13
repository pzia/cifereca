"""#8721: a delayed loan failure must not present in another UI context."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.models import Loan
from cifereca.task_queue import TaskPriority

SOURCE = Path(__file__).resolve().parents[1] / "src/cifereca/gui/loans_controller.py"


def _refresh():
    node = next(n for n in ast.parse(SOURCE.read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "refresh_loans")
    module = ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(
        module="__future__", names=[ast.alias(name="annotations")], level=0,
    ), node], type_ignores=[]))
    scope = {"Loan": Loan, "TaskPriority": TaskPriority,
             "materialized_loan_cover_rows": tuple}
    exec(compile(module, str(SOURCE), "exec"), scope)
    return scope["refresh_loans"]


def _fixture(*, automatic=False):
    failure = RuntimeError("synthetic 503")
    service = NS(current_identity=NS(identity_id="alice"),
                 _account_context_epoch=5, _source_context_epoch=9,
                 refresh_identity_loans=Mock(side_effect=failure))
    queued = []
    runner = NS(submit=lambda *a, **kw: queued.append((a, kw)),
                present_error=Mock())
    host = NS(service=service, runner=runner, _closed=False,
              _loans_refreshed=Mock(), _loan_cover_projection=object())
    control = None if automatic else object()
    _refresh()(host, force=False, control=control)
    (label, work, done), options = queued.pop()
    return host, service, runner, work, done, options, failure


def _change(host, service, change):
    if change == "AB":
        service.current_identity = NS(identity_id="bob")
        service._account_context_epoch += 1
    elif change == "ABA":
        service.current_identity = NS(identity_id="bob")
        service._account_context_epoch += 1
        service.current_identity = NS(identity_id="alice")
        service._account_context_epoch += 1
    elif change == "account":
        service._account_context_epoch += 1
    elif change == "source":
        service._source_context_epoch += 1
    elif change == "no_identity":
        service.current_identity = None
    elif change == "service":
        host.service = NS(current_identity=NS(identity_id="alice"),
                          _account_context_epoch=5, _source_context_epoch=9)
    elif change == "closed":
        host._closed = True


def _deliver_error(host, runner, options, failure):
    # Mirrors TaskRunner's existing explicit err/default presentation branch.
    # This unit seam does NOT claim native GTK or TaskRunner integration.
    if host._closed:
        return
    if options.get("err"):
        options["err"](failure)
    elif options["origin"] != "automatic":
        runner.present_error(failure)


@pytest.mark.parametrize("change", ["AB", "ABA", "account", "source",
                                     "no_identity", "service", "closed"])
@pytest.mark.parametrize("phase", ["before_worker", "before_delivery"])
def test_stale_failure_does_not_present_or_retarget_admitted_read(change, phase):
    host, service, runner, work, done, options, failure = _fixture()
    projection = host._loan_cover_projection
    if phase == "before_worker":
        _change(host, service, change)
    with pytest.raises(RuntimeError) as caught:
        work()
    assert caught.value is failure
    service.refresh_identity_loans.assert_called_once_with(
        force=False, identity_id="alice", expected_source_epoch=9,
        publication_epoch=5,
    )
    if phase == "before_delivery":
        _change(host, service, change)
    _deliver_error(host, runner, options, failure)
    runner.present_error.assert_not_called()
    host._loans_refreshed.assert_not_called()
    assert host._loan_cover_projection is projection


def test_current_user_failure_remains_actionable():
    host, service, runner, work, done, options, failure = _fixture()
    with pytest.raises(RuntimeError) as caught:
        work()
    _deliver_error(host, runner, options, caught.value)
    runner.present_error.assert_called_once_with(failure)
    host._loans_refreshed.assert_not_called()
    assert options["origin"] == "user"
    assert options["priority"] == TaskPriority.USER_ACTION


def test_automatic_current_failure_remains_nonmodal():
    host, service, runner, work, done, options, failure = _fixture(automatic=True)
    with pytest.raises(RuntimeError) as caught:
        work()
    _deliver_error(host, runner, options, caught.value)
    runner.present_error.assert_not_called()
    assert options["origin"] == "automatic"
    assert options["priority"] == TaskPriority.ACTIVE_LOAN


@pytest.mark.parametrize("change", [None, "AB", "ABA", "account", "source",
                                     "no_identity", "service", "closed"])
def test_success_uses_same_pinned_context(change):
    host, service, runner, work, done, options, failure = _fixture()
    old_projection = host._loan_cover_projection
    if change is not None:
        _change(host, service, change)
    rows, covers = ["synthetic loan"], ("synthetic cover",)
    done((rows, covers))
    if change is None:
        host._loans_refreshed.assert_called_once_with(rows)
        assert host._loan_cover_projection == (5, "alice", covers)
    else:
        host._loans_refreshed.assert_not_called()
        assert host._loan_cover_projection is old_projection
    runner.present_error.assert_not_called()

@pytest.mark.parametrize("change,automatic,typed", [
    (None, False, False), (None, False, True),
    ("AB", False, False), ("ABA", False, False),
    ("account", False, True), ("source", False, True),
    ("service", False, False), (None, True, False),
    ("closed", False, False), (None, False, "cancelled"),
    ("AB", False, "cancelled"), ("source", False, "cancelled"),
    (None, False, "attention"), ("ABA", False, "attention"),
])
def test_real_taskrunner_delivery_preserves_terminal_receipt(
    change, automatic, typed, caplog,
):
    """Real TaskRunner class, PriorityExecutor and Future; only GLib/UI doubled."""
    import itertools
    import logging
    import queue
    import threading
    import time

    from cifereca.plugin_api import AttentionRequired, Cancelled, UserFacingError
    from cifereca.task_admission import SharedTaskAdmission
    from cifereca.task_queue import PriorityExecutor

    path = SOURCE.with_name("task_runner.py")
    node = next(n for n in ast.parse(path.read_text(encoding="utf-8")).body
                if isinstance(n, ast.ClassDef) and n.name == "TaskRunner")
    module = ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(
        module="__future__", names=[ast.alias(name="annotations")], level=0,
    ), node], type_ignores=[]))
    idle = queue.Queue()
    trace = logging.getLogger("cifereca")
    scope = {
        "itertools": itertools, "logging": logging, "threading": threading,
        "time": time, "_TRACE_LOG": trace, "TaskPriority": TaskPriority,
        "PriorityExecutor": PriorityExecutor, "UserFacingError": UserFacingError,
        "AttentionRequired": AttentionRequired,
        "GLib": NS(idle_add=lambda fn, *a, **kw: idle.put((fn, a))),
    }
    exec(compile(module, str(path), "exec"), scope)
    if typed == "cancelled":
        failure = Cancelled("PRIVATE_SYNTHETIC_8721")
    elif typed == "attention":
        failure = AttentionRequired("Connexion à rétablir", code="auth_required",
                                    technical_detail="PRIVATE_SYNTHETIC_8721")
    elif typed is True:
        failure = UserFacingError("Connexion à rétablir", code="auth_required",
                                  technical_detail="PRIVATE_SYNTHETIC_8721")
    else:
        failure = RuntimeError("PRIVATE_SYNTHETIC_8721")
    service = NS(current_identity=NS(identity_id="alice"),
                 _account_context_epoch=5, _source_context_epoch=9,
                 refresh_identity_loans=Mock(side_effect=failure))
    started, finished, modals = [], [], []
    host = NS(service=service, _closed=False, _loans_refreshed=Mock(),
              _loan_cover_projection=object(),
              _task_started=lambda *a: started.append(a),
              _task_finished=lambda *a: finished.append(a))
    host.show_error = lambda message: modals.append(
        (message, dict(host._ui_dialog_observation_context)))
    attentions = []
    host.show_attention = lambda message, *, code: attentions.append(
        (message, code, dict(host._ui_dialog_observation_context)))
    shared = SharedTaskAdmission(max_inflight=2)
    runner = scope["TaskRunner"](host, max_workers=1, shared_admission=shared,
                                admission_scope="synthetic-loans")
    host.runner = runner
    control = None if automatic else NS(get_root=lambda: host, set_sensitive=Mock())
    original_projection = host._loan_cover_projection
    try:
        with caplog.at_level(logging.INFO, logger="cifereca"):
            _refresh()(host, force=False, control=control)
            callback, args = idle.get(timeout=5)
            callback(*args)
            # The worker has completed; deliberately hold its real GTK delivery.
            callback, args = idle.get(timeout=5)
            if change is not None:
                _change(host, service, change)
            if change == "closed":
                runner.close()
            callback(*args)
        # Join the actual executor before asserting release of the worker lease.
        runner.pool.shutdown(wait=True, cancel_futures=True)
        assert len(started) == 1 and started[0][0] == 1
        if change == "closed":
            # Closing the owner intentionally discards late GTK delivery;
            # the worker's canonical terminal TRACE must still survive.
            assert finished == []
        else:
            assert len(finished) == 1 and finished[0][0] == 1
            assert finished[0][1] == 0
            assert finished[0][3] is False
            assert finished[0][4] == (
                "Synchronisation annulée" if typed == "cancelled" else
                "Connexion à rétablir" if typed is True or typed == "attention" else
                "Traitement indisponible"
            )
        assert runner._count == 0
        assert shared.snapshot()["admitted"] == 1
        assert shared.snapshot()["inflight"] == 0
        assert shared.snapshot()["running"] == 0
        assert runner.pool.admission_snapshot()["admitted"] == 1
        assert "TRACE task outcome id=1 " in caplog.text
        assert "status=failed" in caplog.text
        assert "PRIVATE_SYNTHETIC_8721" not in caplog.text
        service.refresh_identity_loans.assert_called_once_with(
            force=False, identity_id="alice", expected_source_epoch=9,
            publication_epoch=5,
        )
        host._loans_refreshed.assert_not_called()
        assert host._loan_cover_projection is original_projection
        if change is None and not automatic and typed == "attention":
            assert modals == []
            assert len(attentions) == 1
            assert attentions[0][:2] == ("Connexion à rétablir", "auth_required")
            assert attentions[0][2]["task_ref"] == finished[0][0]
        elif change is None and not automatic:
            # A current Cancelled follows the existing generic loan-task
            # error contract; this patch only filters obsolete presentation.
            assert attentions == []
            assert len(modals) == 1
            assert modals[0][0] == (
                "Traitement indisponible" if typed == "cancelled" else finished[0][4]
            )
            assert modals[0][1]["task_ref"] == finished[0][0]
        else:
            assert modals == attentions == []
        assert not hasattr(host, "_ui_dialog_observation_context")
        if control is not None:
            expected = [(False,)] if change == "closed" else [(False,), (True,)]
            assert [c.args for c in control.set_sensitive.call_args_list] == expected
    finally:
        runner.close()
