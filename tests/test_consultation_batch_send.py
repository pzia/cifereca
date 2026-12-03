from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.gui import consultation_batch_send as batch


def _row(owner, placement, artifact="artifact"):
    return {"identity_id": owner, "_library_view_owner": owner, "local": True,
            "artifact_id": artifact, "placement_id": placement, "title": placement}


def test_candidates_are_exact_foreign_visible_and_conflicts_are_suppressed():
    rows = {"one": _row("a", "p"), "repeat": _row("a", "p"),
            "conflict": _row("c", "p"), "own": _row("b", "q"),
            "outside": _row("z", "r"), "valid": _row("c", "s")}
    result = batch.visible_copy_candidates(rows, viewer="b", members=frozenset({"a", "b", "c"}))
    assert [(row.owner, row.placement) for row in result] == [("c", "s")]


class Dialog:
    def __init__(self, title, body):
        self.title, self.body = title, body
        self.responses = []
    def add_response(self, key, label):
        self.responses.append(key)
    def connect(self, event, callback):
        self.callback = callback
    def present(self):
        pass
    def answer(self, response):
        self.callback(self, response)


def _host(monkeypatch):
    identity = NS(identity_id="b")
    service = NS(current_identity=identity, _account_context_epoch=2,
                 send_present_placement_copy=Mock(), identity_by_id=lambda owner: object())
    scope = (service, 3, "b", 1, 4, object(), frozenset({"a", "c"}))
    host = NS(service=service, _library_all_profiles=True, _library_loaded_scope=scope,
              _library_objects={"one": _row("a", "p"), "two": _row("c", "q"),
                                "three": _row("a", "r")},
              runner=NS(submit=Mock()), refresh_library=Mock(), refresh_recent=Mock())
    monkeypatch.setattr(batch, "_library_scope", lambda _: host._library_loaded_scope)
    dialogs = []
    def new(window, title, body):
        dialog = Dialog(title, body)
        dialogs.append(dialog)
        return dialog
    adw = NS(MessageDialog=NS(new=new))
    return host, dialogs, adw


def test_individual_confirmation_refusal_failure_and_success(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    assert batch.present_library_batch_send(host, Adw=adw)
    assert host.runner.submit.call_count == 0
    dialogs[0].answer("review")
    assert host.runner.submit.call_count == 0
    dialogs[1].answer("skip")
    dialogs[1].answer("send")
    assert host.runner.submit.call_count == 0
    dialogs[2].answer("send")
    assert host.runner.submit.call_count == 1
    args = host.runner.submit.call_args.args
    args[1]()
    assert host.service.send_present_placement_copy.call_args.kwargs["source_placement_id"] == "q"
    args[3](RuntimeError())
    dialogs[3].answer("send")
    args = host.runner.submit.call_args.args
    args[1]()
    assert host.service.send_present_placement_copy.call_args.kwargs["source_placement_id"] == "r"
    monkeypatch.setattr("cifereca.gui.search_snapshot_refresh.invalidate_search_snapshot", Mock())
    args[2]({"status": "complete", "loan": "not_attempted", "delivery": "present",
             "transfer": "completed", "reason_code": "independent_local_copy_completed",
             "retry_borrow": False, "copy": "created"})
    assert "Refusée" in dialogs[-1].body and "Non confirmée" in dialogs[-1].body
    assert "Copie créée" in dialogs[-1].body
    assert host._consultation_batch_pending is None
    assert host.service.send_present_placement_copy.call_count == 2


def test_revocation_before_individual_consent_never_schedules(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    assert batch.present_library_batch_send(host, Adw=adw)
    dialogs[0].answer("review")
    host.service._account_context_epoch += 1
    dialogs[1].answer("send")
    host.runner.submit.assert_not_called()
    host.service.send_present_placement_copy.assert_not_called()


def test_empty_and_over_limit_batch_never_opens_dialog(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    host.toast = Mock()
    host._library_objects = {}
    assert not batch.present_library_batch_send(host, Adw=adw)
    host._library_objects = {str(i): _row("a", str(i)) for i in range(batch.MAX_BATCH + 1)}
    assert not batch.present_library_batch_send(host, Adw=adw)
    assert dialogs == []
    host.runner.submit.assert_not_called()


def test_single_recent_occurrence_revalidated_before_consent(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    key = "recent:1:a:p"
    host._recent_loaded_scope = host._library_loaded_scope
    host._recent_objects = {key: {**_row("a", "p"),
                               "_consultation_recent_foreign": True,
                               "_consultation_recent_key": key}}
    assert batch.present_library_batch_send(host, Adw=adw, view="recent")
    dialogs[0].answer("review")
    host._recent_objects[key]["artifact_id"] = "replacement"
    dialogs[1].answer("send")
    assert "Occurrence devenue indisponible" in dialogs[-1].body
    host.runner.submit.assert_not_called()


def test_route_aba_revokes_unconfirmed_copy(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    host._route_display_token = object()
    assert batch.present_library_batch_send(host, Adw=adw)
    dialogs[0].answer("review")
    host._route_display_token = object()
    dialogs[1].answer("send")
    host.runner.submit.assert_not_called()
    assert host._consultation_batch_pending is None


def test_rejected_submission_cannot_dispatch_retained_work(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    host._library_objects = {"one": _row("a", "p")}
    retained = []
    def reject(_label, work, done, failed, **kwargs):
        retained.append((work, done, failed))
        raise RuntimeError("rejected")
    host.runner.submit.side_effect = reject
    assert batch.present_library_batch_send(host, Adw=adw)
    dialogs[0].answer("review")
    dialogs[1].answer("send")
    assert retained[0][0]() is None
    retained[0][1](None)
    retained[0][2](None)
    host.service.send_present_placement_copy.assert_not_called()
    assert "Non confirmée" in dialogs[-1].body


def test_scope_aba_revokes_remaining_unconfirmed_operations(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    assert batch.present_library_batch_send(host, Adw=adw)
    dialogs[0].answer("review")
    old = host._library_loaded_scope
    host._library_loaded_scope = (*old[:4], old[4] + 2, *old[5:])
    dialogs[1].answer("send")
    host.runner.submit.assert_not_called()
    assert host._consultation_batch_pending is None


def test_equal_replacement_does_not_inherit_individual_consent(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    assert batch.present_library_batch_send(host, Adw=adw)
    dialogs[0].answer("review")
    # Same coordinates and display metadata, but not the admitted occurrence.
    host._library_objects["one"] = dict(host._library_objects["one"])
    dialogs[1].answer("send")
    host.runner.submit.assert_not_called()
    assert "Copie 2/3" in dialogs[-1].title
    dialogs[-1].answer("send")
    assert host.runner.submit.call_count == 1
    work = host.runner.submit.call_args.args[1]
    work()
    assert host.service.send_present_placement_copy.call_args.kwargs["source_placement_id"] == "q"


def test_new_conflict_cannot_be_hidden_by_snapshot_intersection(monkeypatch):
    host, dialogs, adw = _host(monkeypatch)
    assert batch.present_library_batch_send(host, Adw=adw)
    dialogs[0].answer("review")
    host._library_objects["conflict"] = _row("c", "p", "different")
    dialogs[1].answer("send")
    host.runner.submit.assert_not_called()
    assert "Copie 2/3" in dialogs[-1].title
