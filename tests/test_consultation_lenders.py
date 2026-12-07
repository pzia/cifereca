from types import SimpleNamespace as NS
from cifereca.gui.consultation_lenders import displayed_lenders, lender_consultation_current


def test_lender_filter_preserves_original_roster_and_zero_one_many():
    a, b, c = (NS(_account=NS(identity_id=owner)) for owner in ("a", "b", "c"))
    rows = (a, b, c)
    def scope(members):
        return (object(), 0, "a", 0, 0, object(), frozenset(members))
    assert displayed_lenders(rows, scope(set())) == ()
    assert displayed_lenders(rows, scope({"b"})) == (b,)
    assert displayed_lenders(rows, scope({"a", "c"})) == (a, c)
    assert displayed_lenders(rows, None) is rows
    assert rows == (a, b, c)


def test_lender_scope_aba_invalidates_choice(monkeypatch):
    svc = object()
    host = NS(_library_all_profiles=True)
    old = (svc, 0, "a", 0, 1, object(), frozenset({"b"}))
    new = (*old[:4], 3, *old[5:])
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: new)
    assert not lender_consultation_current(host, old)
    assert lender_consultation_current(host, new)
    assert not lender_consultation_current(host, None)


def test_contextual_real_dialog_keeps_full_roster_on_single_visible_choice(monkeypatch):
    from tests.test_core_ui_p0_4988_normal_lender_dialog import setup
    from cifereca.gui.cross_profile_normal_lender_dialog import present_normal_lender_choice
    panel, args, dialogs = setup()
    host = panel.window
    host._library_all_profiles = True
    scope = (args["service"], 5, "bob", 0, 1, object(), frozenset({"carol"}))
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: scope)
    assert present_normal_lender_choice(panel, **args)
    assert len(dialogs) == 1 and "Carol" in dialogs[0].body
    dialogs[0].respond("borrow")
    _, work, done, _ = host.runner.submit.call_args.args
    done(work())
    executed = args["service"].execute_normal_lender_borrow_for_current_identity.call_args.kwargs
    assert executed["captured_candidate"] is args["rows"][1]
    assert executed["captured_roster"] is args["rows"]


def test_contextual_dialog_zero_visible_never_submits(monkeypatch):
    from tests.test_core_ui_p0_4988_normal_lender_dialog import setup
    from cifereca.gui.cross_profile_normal_lender_dialog import present_normal_lender_choice
    panel, args, dialogs = setup()
    panel.window._library_all_profiles = True
    scope = (args["service"], 5, "bob", 0, 1, object(), frozenset())
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: scope)
    assert not present_normal_lender_choice(panel, **args)
    assert not dialogs
    panel.window.runner.submit.assert_not_called()


def test_contextual_dialog_aba_before_queued_dispatch(monkeypatch):
    from tests.test_core_ui_p0_4988_normal_lender_dialog import setup
    from cifereca.gui.cross_profile_normal_lender_dialog import present_normal_lender_choice
    panel, args, dialogs = setup()
    host = panel.window
    host._library_all_profiles = True
    live = [(args["service"], 5, "bob", 0, 1, object(), frozenset({"alice", "carol"}))]
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: live[0])
    assert present_normal_lender_choice(panel, **args)
    dialogs[0].respond("choice-0")
    dialogs[1].respond("borrow")
    old = live[0]
    live[0] = (*old[:4], old[4] + 2, *old[5:])
    _, work, done, _ = host.runner.submit.call_args.args
    assert work() == {"status": "blocked"}
    done({"status": "blocked"})
    args["service"].execute_normal_lender_borrow_for_current_identity.assert_not_called()


def test_replayed_chooser_response_does_not_cancel_selected_confirmation(monkeypatch):
    from tests.test_core_ui_p0_4988_normal_lender_dialog import setup
    from cifereca.gui.cross_profile_normal_lender_dialog import present_normal_lender_choice
    panel, args, dialogs = setup()
    host = panel.window
    host._library_all_profiles = True
    scope = (args["service"], 5, "bob", 0, 1, object(), frozenset({"alice", "carol"}))
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: scope)
    assert present_normal_lender_choice(panel, **args)
    dialogs[0].respond("choice-1")
    dialogs[0].respond("cancel")
    assert len(dialogs) == 2
    dialogs[1].respond("borrow")
    _, work, done, _ = host.runner.submit.call_args.args
    done(work())
    executed = args["service"].execute_normal_lender_borrow_for_current_identity
    executed.assert_called_once()
    assert executed.call_args.kwargs["captured_candidate"] is args["rows"][1]


def test_public_visibility_does_not_change_contextual_filter_or_roster():
    a, b = (NS(_account=NS(identity_id=owner)) for owner in ("a", "b"))
    rows = (a, b)
    for members in (frozenset(), frozenset({"a"}), frozenset({"a", "b"})):
        scope = (object(), 0, "a", 0, 0, object(), members)
        assert displayed_lenders(rows, scope, public=True) is rows
        assert displayed_lenders(rows, scope) == tuple(
            row for row in rows if row._account.identity_id in members)
    assert displayed_lenders(rows, (object(), 0, "a", 0, 0, None, frozenset()),
                             public=True) == ()
    assert displayed_lenders((), None, public=True) == ()


def test_public_scope_valid_empty_group_is_not_deleted_group(monkeypatch):
    from cifereca.core.consultation_scope import ConsultationGroup, ConsultationKind, ConsultationScope
    host = NS(_library_all_profiles=True)
    scope = (object(), 0, "a", 0, 1, ConsultationScope(ConsultationKind.GROUP, "g"), frozenset())
    live = [scope]
    groups = {"g": ConsultationGroup("G", frozenset())}
    host.config = NS(consultation_groups=lambda: groups)
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: live[0])
    assert lender_consultation_current(host, scope, public=True)
    groups.clear()
    assert not lender_consultation_current(host, scope, public=True)
    groups["g"] = ConsultationGroup("G", frozenset())
    live[0] = (*scope[:4], 3, *scope[5:])
    assert not lender_consultation_current(host, scope, public=True)
    live[0] = None
    assert not lender_consultation_current(host, scope, public=True)
