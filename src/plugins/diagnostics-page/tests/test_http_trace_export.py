"""Execute the export controller: consent, Trace gates, lifetime and errors."""
from concurrent.futures import Future
from datetime import datetime as RealDateTime
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import diagnostics_http_export as http_export
from diagnostics_http_export import HTTPTraceExport


class Button:
    def __init__(self):
        self.root = Window()
        self.label = HTTPTraceExport.LABEL

    def connect(self, _signal, fn):
        self.callback = fn

    def get_root(self):
        return self.root

    def set_sensitive(self, value):
        self.sensitive = value

    def set_tooltip_text(self, value):
        self.tooltip = value

    def set_label(self, value):
        self.label = value


class Window:
    pass


class Dialog:
    def __init__(self, _title, parent, action, *_labels):
        self.parent, self.action = parent, action
        self.output = None
        self.destroyed = False

    def set_modal(self, value):
        self.modal = value

    def set_current_folder(self, value):
        self.folder = value

    def set_current_name(self, value):
        self.name = value

    def connect(self, _signal, fn):
        self.callback = fn

    def show(self):
        pass

    def get_file(self):
        return SimpleNamespace(get_path=lambda: self.output)

    def destroy(self):
        self.destroyed = True


class Tasks:
    def submit(self, fn, **kwargs):
        self.kwargs = kwargs
        self.fn = fn
        self.future = Future()
        return self.future

    def run(self, *, cancelled=False):
        try:
            result = self.fn(SimpleNamespace(cancelled=lambda: cancelled))
            self.future.set_result(result)
        except Exception as exc:
            self.future.set_exception(exc)


@pytest.fixture
def setup(tmp_path):
    state = {'active': True, 'current': True}
    button, tasks, host = Button(), Tasks(), SimpleNamespace(toast=Mock())
    broker = SimpleNamespace(http_trace_status=lambda: {'active':state['active']},
                             export_http_trace=Mock(return_value='unused'))
    glib = SimpleNamespace(timeout_add=Mock(return_value=7), source_remove=Mock(),
                            idle_add=lambda fn: fn())
    gtk = SimpleNamespace(Window=Window, FileChooserNative=SimpleNamespace(new=Dialog),
                          FileChooserAction=SimpleNamespace(SAVE=1),
                          ResponseType=SimpleNamespace(ACCEPT=1, CANCEL=0))
    export = HTTPTraceExport(button, broker=broker, tasks=tasks, host=host,
                             current=lambda:state['current'],folder=lambda:str(tmp_path),
                             gtk=gtk,gio=SimpleNamespace(File=SimpleNamespace(new_for_path=lambda p:p)),
                             glib=glib)
    return SimpleNamespace(export=export, button=button, broker=broker, tasks=tasks,
                           host=host, state=state, glib=glib, tmp=tmp_path)


def open_chooser(s):
    s.export.clicked(s.button)
    assert s.export.chooser is None
    assert s.button.label == HTTPTraceExport.CONFIRM
    s.broker.export_http_trace.assert_not_called()
    s.export.clicked(s.button)
    dialog = s.export.chooser
    assert dialog.parent is s.button.root and dialog.modal
    assert re.fullmatch(r'cifereca-echanges-http-\d{8}-\d{6}\.zip', dialog.name)
    return dialog


def test_filename_uses_local_click_time_and_refreshes_on_each_open(setup, monkeypatch):
    class FrozenDateTime:
        instants = [
            RealDateTime(2026, 11, 3, 23, 59, 59),
            RealDateTime(2026, 11, 4, 0, 0, 0),
        ]

        @classmethod
        def now(cls):
            return cls.instants.pop(0)

    monkeypatch.setattr(http_export, "datetime", FrozenDateTime)
    s = setup
    # Construction and first confirmation must not consume the time.
    assert len(FrozenDateTime.instants) == 2
    s.export.clicked(s.button)
    assert s.export.chooser is None
    assert len(FrozenDateTime.instants) == 2
    s.export.clicked(s.button)
    first = s.export.chooser
    assert first.name == "cifereca-echanges-http-20261103-235959.zip"
    assert first.folder == str(s.tmp)
    s.export.chose_file(first, 0)  # Cancel: no write or worker.
    assert first.destroyed and s.export.chooser is None
    s.broker.export_http_trace.assert_not_called()
    second = open_chooser(s)
    assert second.name == "cifereca-echanges-http-20261104-000000.zip"
    assert second.folder == str(s.tmp)
    assert len(FrozenDateTime.instants) == 0
    s.export.chose_file(second, 0)
    assert not hasattr(s.tasks, "fn")


def test_trace_off_disables_button_and_revokes_confirmation(setup):
    s=setup
    s.export.clicked(s.button)
    s.state['active'] = False
    s.export.refresh()
    assert not s.button.sensitive and 'Trace inactif' in s.button.tooltip
    assert not s.export.armed
    s.export.clicked(s.button)
    assert s.export.chooser is None
    s.broker.export_http_trace.assert_not_called()
    s.state['active'] = True
    s.export.refresh()
    assert s.button.sensitive


def test_cancel_does_not_submit_or_export(setup):
    s=setup
    dialog=open_chooser(s)
    s.export.chose_file(dialog,0)
    assert dialog.destroyed and s.export.chooser is None
    assert not hasattr(s.tasks,'fn')
    s.broker.export_http_trace.assert_not_called()


def test_confirmation_uses_only_http_broker_and_exact_selected_path(setup):
    s=setup
    dialog=open_chooser(s)
    dialog.output=str(s.tmp/'chosen.zip')
    s.export.chose_file(dialog,1)
    s.broker.export_http_trace.assert_not_called()  # worker, not GTK thread
    assert s.tasks.kwargs['kind'] == 'diagnostics'
    s.tasks.run()
    s.broker.export_http_trace.assert_called_once_with(dialog.output)
    assert s.export.chooser is None and dialog.destroyed
    assert 'exportés' in s.host.toast.call_args.args[0]


@pytest.mark.parametrize('change', ['trace_off','detached','cancelled','closed'])
def test_invalidation_before_response_or_worker_prevents_export(setup,change):
    s=setup
    dialog=open_chooser(s)
    dialog.output=str(s.tmp/'chosen.zip')
    if change == 'trace_off':s.state['active']=False
    if change == 'detached':s.state['current']=False
    if change == 'closed':s.export.close()
    s.export.chose_file(dialog,1)
    if hasattr(s.tasks,'fn'):
        s.tasks.run(cancelled=change == 'cancelled')
    s.broker.export_http_trace.assert_not_called()


@pytest.mark.parametrize('exception', [FileExistsError('exists'), OSError('disk full')])
def test_export_failure_is_reported_and_never_claims_success(setup,exception):
    s=setup
    s.broker.export_http_trace.side_effect=exception
    dialog=open_chooser(s)
    dialog.output=str(s.tmp/'chosen.zip')
    s.export.chose_file(dialog,1)
    s.tasks.run()
    assert 'exportés' not in s.host.toast.call_args.args[0]
    assert s.export.chooser is None and dialog.destroyed


def test_nonlocal_destination_and_stale_response_never_write(setup):
    s=setup
    dialog=open_chooser(s)
    dialog.output=None
    s.export.chose_file(dialog,1)
    assert 'locale' in s.host.toast.call_args.args[0]
    dialog.output=str(s.tmp/'stale.zip')
    s.export.chose_file(dialog,1)
    assert not hasattr(s.tasks,'fn')


def test_close_revokes_dialog_and_timer(setup):
    s=setup
    dialog=open_chooser(s)
    s.export.close()
    s.export.close()
    assert dialog.destroyed and s.export.chooser is None
    assert s.export.refresh() is False
    s.glib.source_remove.assert_called_once_with(7)


class CheckButton(Button):
    def __init__(self):
        super().__init__()
        self.active = False

    def set_active(self, value):
        if self.active != value:
            self.active = value
            self.callback(self)

    def get_active(self):
        return self.active


def test_binary_policy_is_core_owned_independent_of_trace_and_revokes_consent(setup):
    s = setup
    s.export.close()
    policy = {"include_binary": True}
    s.broker.http_trace_status = lambda: {"active": s.state["active"], **policy}
    s.broker.set_http_trace_include_binary = Mock(
        side_effect=lambda value: policy.update(include_binary=value))
    checkbox = CheckButton()
    s.export = HTTPTraceExport(
        s.button, broker=s.broker, tasks=s.tasks, host=s.host,
        current=lambda: s.state["current"], folder=lambda: str(s.tmp),
        gtk=s.export.gtk, gio=s.export.gio, glib=s.glib, include_binary=checkbox,
    )
    assert checkbox.active and checkbox.sensitive
    s.broker.set_http_trace_include_binary.assert_not_called()
    dialog = open_chooser(s)
    checkbox.set_active(False)
    assert dialog.destroyed and s.export.chooser is None
    assert policy["include_binary"] is False
    s.state["active"] = False
    s.export.refresh()
    assert checkbox.sensitive and not s.button.sensitive
    checkbox.set_active(True)
    assert policy["include_binary"] is True
    s.broker.set_http_trace_include_binary.side_effect = RuntimeError("PRIVATE")
    checkbox.set_active(False)
    assert checkbox.active and "PRIVATE" not in s.host.toast.call_args.args[0]
    s.export.close()
    assert not checkbox.sensitive


def test_binary_policy_is_unavailable_on_legacy_core(setup):
    s = setup
    s.export.close()
    checkbox = CheckButton()
    s.export = HTTPTraceExport(
        s.button, broker=s.broker, tasks=s.tasks, host=s.host,
        current=lambda: s.state["current"], folder=lambda: str(s.tmp),
        gtk=s.export.gtk, gio=s.export.gio, glib=s.glib, include_binary=checkbox,
    )
    assert checkbox.active and not checkbox.sensitive
    assert s.button.sensitive


@pytest.mark.parametrize("change", ["none", "selection", "policy", "revoked", "invalidated"])
def test_scoped_archive_pins_exact_scope_and_revokes_queued_consent(setup, change):
    from cifereca.plugin_api.capture_vault import CaptureScope
    from diagnostics_http_export import ScopedHTTPArchive
    s = setup
    s.export.close()
    scope = CaptureScope("fixture", "instance", "account", "owner")
    generation = (0, 0, "fixture", 1)
    selected = ScopedHTTPArchive("capture", scope, "loans", "evidence", generation)
    state = {"selected": selected, "policy": True, "authorized": True}
    s.broker.http_trace_status = lambda: {"active": False, "include_binary": state["policy"]}
    vault = SimpleNamespace(export_http_archive=Mock())
    s.export = HTTPTraceExport(
        s.button, broker=s.broker, tasks=s.tasks, host=s.host,
        current=lambda: s.state["current"], folder=lambda: str(s.tmp),
        gtk=s.export.gtk, gio=s.export.gio, glib=s.glib, vault=vault,
        archive_source=lambda: state["selected"],
        archive_current=lambda token: token == state["selected"] and state["authorized"],
    )
    dialog = open_chooser(s)
    dialog.output = str(s.tmp / "private.zip")
    s.export.chose_file(dialog, 1)
    if change == "selection":
        state["selected"] = ScopedHTTPArchive(
            "capture", CaptureScope("fixture", "instance", "other", "owner"),
            "loans", "evidence")
        s.export.refresh()
    elif change == "policy":
        state["policy"] = False
    elif change == "revoked":
        state["authorized"] = False
    elif change == "invalidated":
        s.export.invalidate()
    s.tasks.run()
    if change == "none":
        vault.export_http_archive.assert_called_once_with(
            "capture", dialog.output, confirmed=True, scope=scope,
            capability="loans", evidence_ref="evidence", generation=generation)
    else:
        vault.export_http_archive.assert_not_called()
    s.broker.export_http_trace.assert_not_called()


def test_manual_archive_keeps_legacy_export_signature(setup):
    s = setup
    s.export.close()
    s.broker.http_trace_status = lambda: {"active": False, "include_binary": True}
    vault = SimpleNamespace(export_http_archive=Mock())
    s.export = HTTPTraceExport(
        s.button, broker=s.broker, tasks=s.tasks, host=s.host,
        current=lambda: s.state["current"], folder=lambda: str(s.tmp),
        gtk=s.export.gtk, gio=s.export.gio, glib=s.glib, vault=vault,
        archive_source=lambda: "manual-capture",
    )
    dialog = open_chooser(s)
    dialog.output = str(s.tmp / "manual.zip")
    s.export.chose_file(dialog, 1)
    s.tasks.run()
    vault.export_http_archive.assert_called_once_with(
        "manual-capture", dialog.output, confirmed=True)


@pytest.mark.parametrize("change", ["none", "policy", "revoked"])
def test_scoped_bundle_export_exact_selections(setup, change):
    from cifereca.plugin_api.capture_vault import CaptureScope
    from diagnostics_http_export import ScopedHealthBundle
    s = setup
    s.export.close()
    scope = CaptureScope("fixture", "i", "a", "owner")
    selections = (("search", "evidence", "capture", (0, 0, "generation", 1)),)
    token = ScopedHealthBundle(scope, selections)
    state = {"policy": True, "valid": True}
    s.broker.http_trace_status = lambda: {"include_binary": state["policy"]}
    vault = SimpleNamespace(export_provider_health_bundle=Mock())
    s.export = HTTPTraceExport(
        s.button, broker=s.broker, tasks=s.tasks, host=s.host,
        current=lambda: s.state["current"], folder=lambda: str(s.tmp),
        gtk=s.export.gtk, gio=s.export.gio, glib=s.glib, vault=vault,
        archive_source=lambda: token, archive_current=lambda _: state["valid"], bundle=True)
    dialog = open_chooser(s)
    dialog.output = str(s.tmp / "bundle.zip")
    s.export.chose_file(dialog, 1)
    if change == "policy":
        state["policy"] = False
    elif change == "revoked":
        state["valid"] = False
    s.tasks.run()
    if change == "none":
        vault.export_provider_health_bundle.assert_called_once_with(
            scope, selections, dialog.output, confirmed=True, expected_binary=True)
    else:
        vault.export_provider_health_bundle.assert_not_called()


@pytest.mark.parametrize("change", ["none", "revoked", "cancelled"])
def test_generic_replay_worker_revalidates_exact_selection(change):
    from diagnostics_http_export import ProviderEvidenceArchive, ScopedHTTPArchive
    from cifereca.plugin_api.capture_vault import CaptureScope
    token = ScopedHTTPArchive("capture", CaptureScope("fixture", "i", "a", "owner"),
                              "loans", "ref", (1, 2, "nonce", 3))
    controller = ProviderEvidenceArchive.__new__(ProviderEvidenceArchive)
    controller.closed = False
    controller.current = lambda: True
    controller.handle = None
    controller.tasks = Tasks()
    controller.glib = SimpleNamespace(idle_add=lambda fn: fn())
    controller.replay_consent = SimpleNamespace(get_active=lambda: True, set_active=Mock())
    controller.status = SimpleNamespace(set_label=Mock())
    controller.vault = SimpleNamespace(replay_provider_health=Mock(return_value={"outcome": "equal"}))
    controller._selected = lambda: token
    state = {"valid": True}
    controller._valid = lambda item: item == token and state["valid"]
    controller._invalidate_exports = Mock()
    controller._controls = Mock()
    controller._replay()
    controller.vault.replay_provider_health.assert_not_called()
    if change == "revoked":
        state["valid"] = False
    controller.tasks.run(cancelled=change == "cancelled")
    if change == "none":
        controller.vault.replay_provider_health.assert_called_once_with(
            token.scope, token.capability, token.evidence_ref, token.capture_id, token.generation, confirmed=True)
        assert "conforme" in controller.status.set_label.call_args.args[0]
    else:
        controller.vault.replay_provider_health.assert_not_called()
        assert "conforme" not in controller.status.set_label.call_args.args[0]


@pytest.mark.parametrize("error,expected", [
    ("vault_trace_incomplete", "absents ou incomplets"),
    ("vault_trace_inactive", "Trace inactif"),
    ("vault_scope_denied", "autorisation devenue invalide"),
    ("PRIVATE credentials", "preuve, clé ou stockage"),
])
def test_archive_refusal_has_safe_actionable_message(error, expected):
    result = http_export._archive_refusal_message(RuntimeError(error))
    assert expected in result
    assert "PRIVATE" not in result


@pytest.mark.parametrize("change", ["none", "revoked", "error", "cancelled"])
def test_archive_receipt_selects_exact_committed_proof_without_replay(change):
    from diagnostics_http_export import ProviderEvidenceArchive, ScopedHTTPArchive
    from cifereca.plugin_api.capture_vault import CaptureScope
    token = ScopedHTTPArchive(None, CaptureScope("fixture", "i", "a", "owner"),
                              "loans", "ref", (1, 2, "nonce", 3))
    controller = ProviderEvidenceArchive.__new__(ProviderEvidenceArchive)
    controller.closed = False
    controller.current = lambda: True
    controller.handle = None
    controller.tasks = Tasks()
    controller.glib = SimpleNamespace(idle_add=lambda fn: fn())
    controller.consent = SimpleNamespace(get_active=lambda: True, set_active=Mock())
    controller.status = SimpleNamespace(set_label=Mock())
    controller.vault = SimpleNamespace(archive_provider_trace=Mock(return_value="capture"),
                                       replay_provider_health=Mock())
    state = {"selected": token, "valid": True}
    controller._selected = lambda: state["selected"]
    controller._valid = lambda item: state["valid"]
    controller._invalidate_exports = Mock()
    controller._controls = Mock()
    def refresh(*, selection=None):
        state["selected"] = selection if state["valid"] else None
    controller.refresh = Mock(side_effect=refresh)
    controller._archive()
    controller.vault.archive_provider_trace.assert_not_called()
    if change == "revoked":
        state["valid"] = False
    if change == "error":
        controller.vault.archive_provider_trace.side_effect = RuntimeError("vault_trace_incomplete")
    controller.tasks.run(cancelled=change == "cancelled")
    message = controller.status.set_label.call_args.args[0]
    if change == "none":
        archived = ScopedHTTPArchive("capture", token.scope, token.capability, token.evidence_ref, token.generation)
        controller.refresh.assert_called_once_with(selection=archived)
        assert state["selected"] == archived
        assert "archivée et sélectionnée" in message
    else:
        assert "archivée et sélectionnée" not in message
        if change == "error":
            assert "absents ou incomplets" in message
    controller.vault.replay_provider_health.assert_not_called()


@pytest.mark.parametrize("mode", ["empty", "error", "one", "same", "other"])
def test_recipe_refresh_reports_result_and_only_retains_exact_selection(mode):
    from diagnostics_http_export import ProviderRecipeControls
    from cifereca.plugin_api.capture_vault import CaptureScope
    old = {"scope": CaptureScope("fixture", "i", "a", "owner"), "generation": (1,), "enabled": True}
    other = {**old, "scope": CaptureScope("fixture", "i", "b", "owner")}
    state = {"key": "0" if mode in ("same", "other") else None}
    controller = ProviderRecipeControls.__new__(ProviderRecipeControls)
    controller.closed = False
    controller.current = lambda: True
    controller.handle = None
    controller.options = {"0": old} if state["key"] is not None else {}
    controller.consent = SimpleNamespace(set_active=Mock())
    controller.restore_consent = None
    controller.status = SimpleNamespace(set_label=Mock())
    controller.rows = SimpleNamespace(
        get_active_id=lambda: state["key"],
        remove_all=lambda: state.update(key=None),
        append=Mock(),
        set_active_id=lambda key: state.update(key=key),
    )
    choices = {"empty": (), "one": (old,), "same": (other, old), "other": (other,)}
    controller.broker = SimpleNamespace(provider_health_recipe_options=Mock(return_value=choices.get(mode)))
    if mode == "error":
        controller.broker.provider_health_recipe_options.side_effect = RuntimeError("private")
    controller._controls = Mock()
    controller.refresh()
    assert state["key"] == {"one": "0", "same": "1"}.get(mode)
    message = controller.status.set_label.call_args.args[0]
    assert ("Aucun compte" if mode == "empty" else "Impossible" if mode == "error" else "disponible") in message
    controller.consent.set_active.assert_called_once_with(False)


@pytest.mark.parametrize("change", ["none", "account", "generation", "identity"])
def test_recipe_summary_never_merges_another_scope_or_generation(change):
    from diagnostics_http_export import ScopedHTTPArchive, _recipe_summary
    from cifereca.plugin_api.capture_vault import CaptureScope
    scope = CaptureScope("fixture", "i", "a", "owner")
    option = {"scope": scope, "generation": (1,), "enabled": True}
    archived = ScopedHTTPArchive("capture", scope, "loans", "ref", (1,))
    pending = ScopedHTTPArchive(None, scope, "loans", "ref2", (1,))
    receipt = (scope, (1,), {"loans": "success", "quotas": "unknown"})
    if change == "account":
        option["scope"] = CaptureScope("fixture", "i", "b", "owner")
    elif change == "identity":
        option["scope"] = CaptureScope("fixture", "i", "a", "other")
    elif change == "generation":
        option["generation"] = (2,)
    summary = _recipe_summary(option, receipt, [archived, pending, archived],
                              {archived: "inventory_equal"})
    if change == "none":
        assert "Prêts : Réussi | 1/2 | Inventaire conforme (1)" in summary
        assert "Quotas : Non qualifié | — | —" in summary
    else:
        assert "Prêts : Non testé | — | —" in summary
        assert "Inventaire conforme" not in summary


def test_recipe_summary_distinguishes_archived_from_replayed():
    from diagnostics_http_export import ScopedHTTPArchive, _recipe_summary
    from cifereca.plugin_api.capture_vault import CaptureScope
    scope = CaptureScope("fixture", "i", "a", "owner")
    option = {"scope": scope, "generation": (1,)}
    one = ScopedHTTPArchive("c1", scope, "loans", "r1", (1,))
    two = ScopedHTTPArchive("c2", scope, "loans", "r2", (1,))
    assert "Prêts : Non testé | 2/2 | Non testé" in _recipe_summary(option, None, [one, two], {})
    summary = _recipe_summary(option, None, [one, two], {one: "different"})
    assert "Prêts : Non testé | 2/2 | Écart (1) ; 1 non testé(s)" in summary
    assert "Choisir un compte" in _recipe_summary(None, None, [one, two], {one: "equal"})


@pytest.mark.parametrize("selection", ["same", "other", "none"])
def test_proof_selection_is_bound_to_recipe_account(selection):
    from diagnostics_http_export import ProviderEvidenceArchive, ScopedHTTPArchive
    from cifereca.plugin_api.capture_vault import CaptureScope
    token = ScopedHTTPArchive(None, CaptureScope("fixture", "i", "a", "owner"), "loans", "ref", (1,))
    option = {"scope": token.scope, "generation": token.generation}
    if selection == "other":
        option["generation"] = (2,)
    if selection == "none":
        option = None
    controller = ProviderEvidenceArchive.__new__(ProviderEvidenceArchive)
    controller.closed = False
    controller.current = lambda: True
    controller.handle = None
    controller.tokens = {"0": token}
    controller.rows = SimpleNamespace(get_active_id=lambda: "0")
    controller.recipe = SimpleNamespace(_selected=lambda: option)
    assert controller._selected() == (token if selection == "same" else None)


def _receipt_records(caplog):
    import json
    prefix = "provider_ui_receipt "
    return [json.loads(record.getMessage()[len(prefix):])
            for record in caplog.records if record.getMessage().startswith(prefix)]


def test_receipt_links_exact_scope_proof_and_archive_without_raw_identifiers(caplog):
    import logging
    from diagnostics_http_export import ScopedHTTPArchive, _ProviderReceiptJournal
    from cifereca.plugin_api.capture_vault import CaptureScope
    caplog.set_level(logging.INFO, logger="cifereca.plugin.ui.page.diagnostics")
    journal = _ProviderReceiptJournal()
    scope = CaptureScope("PRIVATE-PROVIDER", "PRIVATE-INSTANCE", "PRIVATE-ACCOUNT", "PRIVATE-OWNER")
    gen = (1, 2, "PRIVATE-GENERATION", 3)
    pending = ScopedHTTPArchive(None, scope, "loans", "PRIVATE-EVIDENCE", gen)
    archived = ScopedHTTPArchive("PRIVATE-CAPTURE", scope, "loans", "PRIVATE-EVIDENCE", gen)
    recipe = journal.begin("recipe", scope, gen)
    recipe("capability", "success", capability="loans")
    journal.begin("archive", scope, gen, pending)("terminal", "committed", archive_id=archived.capture_id)
    journal.begin("replay", scope, gen, archived)("terminal", "inventory_equal", count=4)
    a, b, c = _receipt_records(caplog)
    assert a["scope_ref"] == b["scope_ref"] == c["scope_ref"]
    assert b["proof_ref"] == c["proof_ref"] and b["archive_ref"] == c["archive_ref"]
    assert len({a["operation"], b["operation"], c["operation"]}) == 3
    assert c["rows"] == 4 and c["result"] == "inventory_equal"
    assert "PRIVATE" not in caplog.text
    journal.begin("recipe", scope, (2,))("terminal", "completed")
    _ProviderReceiptJournal().begin("recipe", scope, gen)("terminal", "completed")
    assert len({a["scope_ref"], *[r["scope_ref"] for r in _receipt_records(caplog)[-2:]]}) == 3


@pytest.mark.parametrize("reason,expected", [
    ("vault_trace_incomplete", "vault_trace_incomplete"),
    ("vault_scope_denied", "vault_scope_denied"),
    ("PRIVATE token", "other"),
])
def test_receipt_error_closed_codes_only(reason, expected):
    assert http_export._receipt_error(RuntimeError(reason)) == expected


def test_receipt_logging_failure_does_not_change_operation(monkeypatch):
    from cifereca.plugin_api.capture_vault import CaptureScope
    journal = http_export._ProviderReceiptJournal()
    emit = journal.begin("recipe", CaptureScope("p", "i", "a", "o"), (1,))
    monkeypatch.setattr(http_export._RECEIPT_LOG, "info", Mock(side_effect=OSError("disk")))
    emit("terminal", "completed")


@pytest.mark.parametrize("revoked", [False, True])
def test_replay_receipt_distinguishes_worker_outcome_from_ui_delivery(caplog, revoked):
    import logging
    from diagnostics_http_export import ProviderEvidenceArchive, ScopedHTTPArchive
    from cifereca.plugin_api.capture_vault import CaptureScope
    caplog.set_level(logging.INFO, logger="cifereca.plugin.ui.page.diagnostics")
    token = ScopedHTTPArchive("capture", CaptureScope("p", "i", "a", "o"),
                              "loans", "ref", (1,))
    controller = ProviderEvidenceArchive.__new__(ProviderEvidenceArchive)
    controller.closed = False
    controller.current = lambda: True
    controller.handle = None
    controller.tasks = Tasks()
    deliveries = []
    controller.glib = SimpleNamespace(idle_add=deliveries.append)
    controller.replay_consent = SimpleNamespace(get_active=lambda: True, set_active=Mock())
    controller.status = SimpleNamespace(set_label=Mock())
    controller.vault = SimpleNamespace(replay_provider_health=Mock(
        return_value={"outcome": "equal", "rows": 4}))
    controller._selected = lambda: token
    controller._valid = Mock(return_value=True)
    controller._invalidate_exports = Mock()
    controller._controls = Mock()
    controller._replay()
    controller.tasks.run()
    if revoked:
        controller._valid.return_value = False
    deliveries[0]()
    records = _receipt_records(caplog)
    assert [(r["state"], r["result"]) for r in records] == [
        ("start", "submitted"), ("terminal", "equal"),
        ("delivery", "changed" if revoked else "current")]
    assert len({r["operation"] for r in records}) == 1


@pytest.mark.parametrize("reason,expected", [
    ("replay_incomplete", "replay_incomplete"),
    ("replay_baseline", "replay_baseline"),
    ("replay_worker_timeout", "replay_worker_timeout"),
    ("PRIVATE token", "replay_internal"),
    (None, "replay_internal"),
])
def test_replay_unknown_reason_is_closed_and_journalled(caplog, reason, expected):
    import logging
    from diagnostics_http_export import ProviderEvidenceArchive, ScopedHTTPArchive
    from cifereca.plugin_api.capture_vault import CaptureScope
    caplog.set_level(logging.INFO, logger="cifereca.plugin.ui.page.diagnostics")
    token = ScopedHTTPArchive("capture", CaptureScope("p", "i", "a", "o"),
                              "loans", "ref", (1,))
    controller = ProviderEvidenceArchive.__new__(ProviderEvidenceArchive)
    controller.closed = False
    controller.current = lambda: True
    controller.handle = None
    controller.tasks = Tasks()
    controller.glib = SimpleNamespace(idle_add=lambda fn: fn())
    controller.replay_consent = SimpleNamespace(get_active=lambda: True, set_active=Mock())
    controller.status = SimpleNamespace(set_label=Mock())
    controller.vault = SimpleNamespace(replay_provider_health=Mock(
        return_value={"outcome": "unknown", "reason": reason}))
    controller._selected = lambda: token
    controller._valid = lambda item: item == token
    controller._invalidate_exports = Mock()
    controller._controls = Mock()
    controller._replay()
    controller.tasks.run()
    terminal = [r for r in _receipt_records(caplog) if r["state"] == "terminal"]
    assert len(terminal) == 1 and terminal[0]["reason"] == expected
    assert "PRIVATE" not in caplog.text
    assert http_export._REPLAY_REASONS[expected] in controller.status.set_label.call_args.args[0]
