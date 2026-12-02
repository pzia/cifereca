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
