"""#4988: original occurrences on a controlled, already admitted C relation.

The fixture relation is explicit Core writer input, not evidence that a
supplier has proved an equivalence. Exercise the real one-shot executor.
"""
from dataclasses import replace

import pytest

from cifereca.core.borrow_action_scope import borrow_claim_key
from cifereca.core.borrow_for_identity_native_occurrence import stamp_native_borrow_occurrences
from cifereca.core.borrow_for_identity_native_roster import (
    capture_native_lender_roster, native_lender_roster_current,
)
from cifereca.core.notice_c_cover_index import persist_consolidated_cover_source
from cifereca.core.notice_c_private_search_web import (
    _source_key, capture_authenticated_search_call,
)
from cifereca.core.notice_cover_repository import persist_notice_cover
from cifereca.core.notice_source_observation import admit_source_notice
from tests.test_core_p1_4987_cross_profile_executor import BorrowingOffline
from tests.test_core_p1_4662_live_lender_preview import _candidate, harness


def setup(harness, monkeypatch):
    service, account, _ = harness
    # The native private source contract requires an exact nonempty
    # account id. The ordinary Paris fixture uses the empty primary alias.
    account.unique_id = "native-reader"
    session = BorrowingOffline(account, service)
    session.descriptor = replace(
        session.descriptor,
        capabilities=replace(session.descriptor.capabilities, authentication=True),
    )
    service._sessions[service._session_key(
        account.provider_id, account.credential_id,
    )] = session
    connection, = service.storage.provider_connections(identity_id="alex")
    service.storage.provider_account_put({
        "connection_id": connection["connection_id"], "identity_id": "alex",
        "provider_id": account.provider_id, "credential_id": account.credential_id,
        "account_id": account.unique_id, "is_primary": True,
    })
    monkeypatch.setattr(service, "_provider_enabled_for_identity", lambda *_: True)
    first = replace(_candidate().notice, source_account_id=account.unique_id)
    second = replace(first, id="second", record_id="record-2")
    call = capture_authenticated_search_call(service, session, "alex")
    assert call is not None
    stamp_native_borrow_occurrences(service, call, [first, second])
    sources = []
    for row in (first, second):
        key = _source_key(row, "alex")
        obs = admit_source_notice(
            key=key, parser_id="core.search.authenticated-web", parser_version="1",
            observed_at=100, raw_fields={"cover": None},
        )
        sources.append(persist_notice_cover(
            service.storage, obs, field_path=("cover",), cover_inventory_complete=False,
        ))
    c = None
    for source in sources:
        c = persist_consolidated_cover_source(
            service.storage, canonical_edition_id="edition:controlled-native-roster",
            source=source, relation_proof_id="strong:controlled-test",
        )
    roster = capture_native_lender_roster(
        service, document=c.document, expected_epoch=c.epoch,
        requesting_identity_id="default", occurrences=(first, second),
    )
    assert roster is not None and len(roster.rows) == 2
    return service, account, session, first, second, c, roster


def execute(service, roster, selected):
    return service.execute_normal_lender_borrow_for_current_identity(
        captured_candidate=selected, exact_notice=selected._notice,
        captured_roster=roster, confirmed=True,
        expected_requesting_identity_id="default",
        expected_requesting_identity=service.current_identity,
        expected_context_epoch=service._account_context_epoch,
        expected_source_epoch=service._source_context_epoch,
    )


def test_native_roster_executes_selected_occurrence_only(harness, monkeypatch):
    service, account, session, first, second, _, roster = setup(harness, monkeypatch)
    selected = next(row for row in roster.rows if row._notice is second)
    requester = service.current_identity
    assert execute(service, roster, selected)["status"] == "confirmed"
    assert session.actions == 1 and session.callbacks == [True]
    assert service.current_identity is requester
    assert service.storage.loan_borrow_state(borrow_claim_key(account, first)) is None
    assert service.storage.loan_borrow_state(borrow_claim_key(account, second))["status"] == "confirmed"
    assert execute(service, roster, selected)["status"] == "blocked"
    assert session.actions == 1


@pytest.mark.parametrize("change", ["alternative", "epoch", "truncated", "unrelated"])
def test_native_roster_rejects_changed_unselected_source(harness, monkeypatch, change):
    service, account, session, first, second, c, roster = setup(harness, monkeypatch)
    selected = next(row for row in roster.rows if row._notice is second)
    if change == "alternative":
        first.revision_id = "r2"
    elif change == "epoch":
        service._source_context_epoch += 1
    elif change == "truncated":
        roster = replace(roster, rows=(selected,), _sources=roster._sources[-1:])
    else:
        roster = replace(roster, document=replace(c.document, source_key="notice-c:canonical:v1:" + "0" * 64))
    assert not native_lender_roster_current(service, roster)
    assert execute(service, roster, selected)["status"] == "blocked"
    assert session.actions == 0
    assert service.storage.loan_borrow_state(borrow_claim_key(account, second)) is None


@pytest.mark.parametrize("replace_detail", [False, True])
def test_c_first_facade_and_dialog_use_original_occurrence(harness, monkeypatch, replace_detail):
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from cifereca.gui.cross_profile_normal_lender_dialog import present_normal_lender_choice
    from tests.test_core_ui_p0_4988_normal_lender_dialog import Dialog

    service, account, session, first, second, c, _ = setup(harness, monkeypatch)
    roster = service.possible_borrow_lenders_for_c_for_current_identity(
        document=c.document, expected_epoch=c.epoch,
    )
    assert roster is not None
    assert {id(row._notice) for row in roster.rows} == {id(first), id(second)}
    assert service.possible_borrow_lenders_for_c_for_current_identity(
        document=c.document, expected_epoch=c.epoch + 1,
    ) is None
    dialogs = []
    def new(*args):
        dialog = Dialog(*args)
        dialogs.append(dialog)
        return dialog
    window = NS(service=service, runner=NS(submit=Mock()),
                _activity_result=Mock(), show_error=Mock())
    panel = NS(window=window, _action_buttons=[])
    assert present_normal_lender_choice(
        panel, item=None, rows=roster.rows, current=lambda: True,
        service=service, identity=service.current_identity, identity_id="default",
        account_epoch=service._account_context_epoch,
        source_epoch=service._source_context_epoch,
        Adw=NS(MessageDialog=NS(new=new)), TaskPriority=NS(USER_ACTION="user"),
        native_roster=roster, canonical_binding=(c.document, c.epoch),
    )
    selected = next(i for i, row in enumerate(roster.rows) if row._notice is second)
    dialogs[0].respond(f"choice-{selected}")
    assert len(dialogs) == 2 and session.actions == 0
    window.runner.submit.assert_not_called()
    dialogs[1].respond("borrow")
    window.runner.submit.assert_called_once()
    _, work, done, _ = window.runner.submit.call_args.args
    if replace_detail:
        panel._action_buttons = []
    result = work()
    assert result["status"] == ("blocked" if replace_detail else "confirmed")
    assert session.actions == (0 if replace_detail else 1)
    assert service.storage.loan_borrow_state(borrow_claim_key(account, first)) is None
    state = service.storage.loan_borrow_state(borrow_claim_key(account, second))
    if replace_detail:
        assert state is None
    else:
        assert state["status"] == "confirmed"
    done(result)
    assert work() == {"status": "blocked"}


@pytest.mark.parametrize("view", ["search", "recommendations"])
@pytest.mark.parametrize("delivery", ["present", "missing", "stale"])
def test_c_first_confirmed_normal_lender_continues_to_exact_native_copy(
        harness, monkeypatch, tmp_path, view, delivery):
    import hashlib
    import os
    from pathlib import Path
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from cifereca.gui.cross_profile_normal_lender_dialog import present_normal_lender_choice
    from tests.test_core_ui_p1_4987_cross_profile_borrow_controller import Dialog, Runner

    service, account, session, first, second, c, _ = setup(harness, monkeypatch)
    roster = service.possible_borrow_lenders_for_c_for_current_identity(
        document=c.document, expected_epoch=c.epoch,
    )
    Dialog.made.clear()
    route = object()
    window = NS(
        service=service, runner=Runner(), _activity_result=Mock(), show_error=Mock(),
        _identity_context_generation=2, _account_context_generation=3,
        _route_display_token=route,
    )
    panel = NS(window=window, _action_buttons=[])
    visible = panel._action_buttons
    current = lambda: (window._route_display_token is route
                       and panel._action_buttons is visible)
    # Both C-first routes use the same shared presenter, deliberately
    # without any legacy window.search_page or SearchResult selection.
    panel.route_name = view
    assert present_normal_lender_choice(
        panel, item=None, rows=roster.rows, current=current, service=service,
        identity=service.current_identity, identity_id="default",
        account_epoch=service._account_context_epoch, source_epoch=service._source_context_epoch,
        Adw=NS(MessageDialog=Dialog), TaskPriority=NS(USER_ACTION="user"),
        native_roster=roster, canonical_binding=(c.document, c.epoch),
    )
    index = next(i for i, row in enumerate(roster.rows) if row._notice is second)
    Dialog.made[0].respond(f"choice-{index}")
    Dialog.made[1].respond("borrow")
    _, work, done, _, _ = window.runner.jobs[0]
    result = work()
    assert result["status"] == "confirmed" and session.actions == 1
    assert service.storage.loan_borrow_state(borrow_claim_key(account, first)) is None
    assert service.storage.loan_borrow_state(borrow_claim_key(account, second))["status"] == "confirmed"
    # Synthetic local delivery, tied to the exact confirmed occurrence.
    if delivery == "present":
        payload = b"%PDF-1.7\nSynthetic confirmed lender copy\n"
        digest = hashlib.sha256(payload).hexdigest()
        source = tmp_path / "EBooks" / "alex" / "paris" / "Synthetic.pdf"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(payload)
        artifact = "sha256:" + digest
        service.storage.artifact_put({
            "artifact_id": artifact, "sha256": digest,
            "size": len(payload), "media_format": "pdf",
        })
        placement = service.storage.placement_put({
            "identity_id": "alex", "provider_id": account.provider_id,
            "source_item_id": second.record_id, "artifact_id": artifact,
            "path": str(source), "state": "present", "metadata": {},
        })
        service.storage.acquisition_put({
            "acquisition_id": "synthetic-native-selected-delivery",
            "identity_id": "alex", "provider_id": account.provider_id,
            "credential_id": account.credential_id, "account_id": account.unique_id,
            "item_id": second.record_id, "status": "complete", "artifact_id": artifact,
            "metadata": {"provider_loan_id": "loan-synthetic"},
        })
    done(result)
    done(result)
    assert len(window.runner.jobs) == 2 and session.actions == 1
    _, check, ready, _, kw = window.runner.jobs[1]
    assert kw["kind"] == "lender-placement-check"
    resolved = check()
    if delivery == "stale":
        panel._action_buttons = []
    ready(resolved)
    if delivery == "stale":
        assert len(Dialog.made) == 2
        assert window._cross_profile_send_pending is None
    elif delivery == "missing":
        assert resolved.status == "unavailable" and resolved.loan == "confirmed"
        assert "retry" in Dialog.made[-1].responses
        assert "send" not in Dialog.made[-1].responses
        Dialog.made[-1].respond("close")
    else:
        assert resolved.status == "present" and resolved._placement_id == placement
        assert "send" in Dialog.made[-1].responses
        assert len([p for p in service.storage.placements() if p["identity_id"] == "default"]) == 0
        Dialog.made[-1].respond("send")
        Dialog.made[-1].respond("send")
        assert len(window.runner.jobs) == 3
        _, send, complete, _, kw = window.runner.jobs[2]
        assert kw["kind"] == "lender-local-send"
        sent = send()
        assert sent["status"] == "complete", sent
        complete(sent)
        copies = [p for p in service.storage.placements()
                  if p["identity_id"] == "default"
                  and (p.get("metadata") or {}).get("materialized_from") == placement]
        assert len(copies) == 1
        copied = Path(copies[0]["path"])
        assert copied.read_bytes() == payload
        assert os.stat(copied).st_ino != os.stat(source).st_ino
    assert service.current_identity.identity_id == "default"
    assert session.actions == 1
    assert work() == {"status": "blocked"}
    assert service.storage.entitlements() == []
    assert window._cross_profile_send_pending is None


@pytest.mark.parametrize("stage", ["stable", "group-aba", "group-removed", "route-aba", "selection"])
def test_public_c_lenders_keep_full_roster_and_revoke_old_dialog(
        harness, monkeypatch, stage):
    import sys
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from cifereca.core.consultation_scope import ConsultationGroup, ConsultationKind, ConsultationScope
    from cifereca.gui.cross_profile_possible_lender_detail import append_c_possible_lender_summary
    from tests.test_core_ui_p0_4988_normal_lender_dialog import Dialog

    service, account, session, first, second, c, _ = setup(harness, monkeypatch)
    groups = {"g": ConsultationGroup("G", frozenset())}
    jobs, dialogs, buttons = [], [], []
    def submit(_label, work, done, failed, **kwargs):
        jobs.append((work, done))
    def new(*args):
        menu = Dialog(*args)
        dialogs.append(menu)
        return menu
    def button(label, icon):
        result = NS(label=label, connect=Mock())
        buttons.append(result)
        return result

    window = NS(service=service, runner=NS(submit=submit),
                _library_all_profiles=True, _library_scope_generation=1,
                _identity_context_generation=2, _account_context_generation=3,
                _route_display_token=object(), config=NS(consultation_groups=lambda: groups))
    scope = (service, service._source_context_epoch, "default", 2, 1,
             ConsultationScope(ConsultationKind.GROUP, "g"), frozenset())
    def current_scope(_window):
        return (*scope[:4], window._library_scope_generation, *scope[5:])
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", current_scope)
    monkeypatch.setitem(sys.modules, "gi", NS())
    monkeypatch.setitem(sys.modules, "gi.repository", NS(Adw=NS(MessageDialog=NS(new=new))))
    monkeypatch.setitem(sys.modules, "cifereca.gui.action_widgets", NS(action_button=button))
    monkeypatch.setitem(sys.modules, "cifereca.gui.task_runner", NS(TaskPriority=NS(USER_ACTION="user")))
    panel = NS(window=window, _action_buttons=[], _group=Mock(),
               _actions=Mock(), get_mapped=lambda: True)
    visible = panel._action_buttons
    current = lambda: panel._action_buttons is visible
    assert append_c_possible_lender_summary(
        panel, c.document, expected_epoch=c.epoch, current=current)
    work, done = jobs.pop(0)
    roster = work()
    assert len(roster.rows) == 2
    done(roster)
    assert len(panel._group.call_args.args[1]) == 2
    assert len(buttons) == 1
    assert buttons[0].label == "Emprunter sur et avec…"
    panel._actions.assert_called_once_with(buttons)
    callback = buttons[0].connect.call_args.args[1]
    assert callback(buttons[0])
    work, done = jobs.pop(0)
    assert work() is True
    done(True)
    assert len(dialogs) == 1
    assert set(dialogs[0].responses) == {"cancel", "choice-0", "choice-1"}
    assert dialogs[0].responses["choice-0"] != dialogs[0].responses["choice-1"]
    if stage == "group-aba":
        window._library_scope_generation += 2
    elif stage == "group-removed":
        groups.clear()
    elif stage == "route-aba":
        window._route_display_token = object()
        window._route_display_token = object()
    elif stage == "selection":
        panel._action_buttons = []
    dialogs[0].respond("choice-1")
    if stage == "stable":
        assert len(dialogs) == 2
        dialogs[1].respond("cancel")
    else:
        assert len(dialogs) == 1
    assert window._cross_profile_borrow_pending is None
    assert jobs == [] and session.actions == 0


def test_private_or_unattested_result_does_not_gain_public_visibility(harness, monkeypatch):
    from cifereca.gui.consultation_lenders import public_lender_detail
    service, account, session, first, second, c, roster = setup(harness, monkeypatch)
    assert public_lender_detail(None, roster, (c.document, c.epoch), "default")
    assert not public_lender_detail(None, roster, (c.document, c.epoch + 1), "default")
    assert not public_lender_detail(first, roster, None, "default")
    assert not public_lender_detail(first, roster, (c.document, c.epoch), "default")
    assert not public_lender_detail(None, None, (c.document, c.epoch), "default")
