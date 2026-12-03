"""#4325 Q2: explicit named-group destination, individual consent."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.gui.local_book_action_controller import present_group_recipient_send
from tests.test_consultation_batch_send import Dialog


def setup(monkeypatch, n=2):
    recipients = tuple(NS(identity_id=f"target-{i}", label=f"Profil {i}") for i in range(n))
    live = [recipients]
    dialogs = []
    def new(window, title, body):
        result = Dialog(title, body)
        dialogs.append(result)
        return result
    service = NS(send_present_placement_copy=Mock(return_value={
        "status": "complete", "loan": "not_attempted", "delivery": "present",
        "transfer": "completed", "reason_code": "independent_local_copy_completed",
        "retry_borrow": False, "copy": "created",
    }))
    host = NS(runner=NS(submit=Mock()), refresh_library=Mock(), refresh_recent=Mock())
    monkeypatch.setattr("cifereca.gui.search_snapshot_refresh.invalidate_search_snapshot", Mock())
    args = dict(Adw=NS(MessageDialog=NS(new=new)), service=service,
                groups=lambda: {"group": NS(name="Famille")},
                targets=lambda key: live[0] if key == "group" else (),
                current=Mock(return_value=True), placement="p", artifact="artifact",
                owner="source", account_epoch=2, source_epoch=3, TaskPriority=NS(USER_ACTION=1))
    return host, args, dialogs, recipients, live


def test_empty_group_has_no_action(monkeypatch):
    host, args, dialogs, _, _ = setup(monkeypatch, n=0)
    assert not present_group_recipient_send(host, **args)
    assert dialogs == []
    host.runner.submit.assert_not_called()


def test_explicit_group_and_each_recipient_consent(monkeypatch):
    host, args, dialogs, recipients, _ = setup(monkeypatch)
    assert present_group_recipient_send(host, **args)
    dialogs[0].answer("group-0")
    assert "Profil 0" in dialogs[1].body and "Profil 1" in dialogs[1].body
    dialogs[1].answer("review")
    host.runner.submit.assert_not_called()
    dialogs[2].answer("skip")
    dialogs[2].answer("send")
    host.runner.submit.assert_not_called()
    dialogs[3].answer("send")
    _, work, done, _ = host.runner.submit.call_args.args
    done(work())
    sent = args["service"].send_present_placement_copy
    sent.assert_called_once_with(source_placement_id="p", source_identity_id="source",
        source_artifact_id="artifact", requesting_identity_id="target-1",
        expected_account_context_epoch=2, expected_source_context_epoch=3,
        admitted_requester_identity=recipients[1], confirmed=True)
    assert "Refusé" in dialogs[-1].body and "Copie créée" in dialogs[-1].body


def test_removed_recipient_between_consent_and_dispatch_is_not_copied(monkeypatch):
    host, args, dialogs, _, live = setup(monkeypatch, n=1)
    assert present_group_recipient_send(host, **args)
    dialogs[0].answer("group-0")
    dialogs[1].answer("review")
    dialogs[2].answer("send")
    _, work, done, _ = host.runner.submit.call_args.args
    live[0] = ()
    done(work())
    args["service"].send_present_placement_copy.assert_not_called()
    assert "Non confirmée" in dialogs[-1].body
    assert host._consultation_batch_pending is None


def test_duplicate_recipient_identity_fails_closed(monkeypatch):
    host, args, dialogs, recipients, live = setup(monkeypatch)
    live[0] = (recipients[0], NS(identity_id=recipients[0].identity_id, label="Duplicate"))
    assert present_group_recipient_send(host, **args)
    dialogs[0].answer("group-0")
    assert len(dialogs) == 1
    assert host._consultation_batch_pending is None
    host.runner.submit.assert_not_called()


def test_roster_read_failure_during_confirmation_never_dispatches(monkeypatch):
    host, args, dialogs, recipients, _ = setup(monkeypatch)
    reader = Mock(return_value=recipients)
    args["targets"] = reader
    assert present_group_recipient_send(host, **args)
    dialogs[0].answer("group-0")
    dialogs[1].answer("review")
    reader.side_effect = RuntimeError("unavailable")
    dialogs[2].answer("send")
    assert host._consultation_batch_pending is None
    host.runner.submit.assert_not_called()
    assert "Devenu inéligible" in dialogs[-1].body
