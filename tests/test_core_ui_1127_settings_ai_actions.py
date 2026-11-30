"""Headless behavior of extracted Settings AI callbacks (P0 #1127)."""
from __future__ import annotations

from types import SimpleNamespace

from cifereca.gui.settings_ai_actions import bind_settings_ai_callbacks
from cifereca.gui.settings_lifetime import SettingsPageLifetime


class Widget:
    def __init__(self, text="", active=False):
        self.text, self.active = text, active
        self.handlers = {}

    def connect(self, signal, callback):
        self.handlers.setdefault(signal, []).append(callback)

    def emit(self, signal, *args):
        for handler in self.handlers.get(signal, []):
            handler(*args)

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text
        self.emit("notify::text", self)

    def get_active(self):
        return self.active

    def set_active(self, active):
        self.active = active
        self.emit("notify::active", self)

    def set_sensitive(self, active):
        self.sensitive = active

    def grab_focus(self):
        self.focused = True


class Dialog:
    instances = []

    @classmethod
    def new(cls, *args):
        dialog = cls()
        cls.instances.append(dialog)
        return dialog

    def add_response(self, *args):
        pass

    def set_default_response(self, *args):
        pass

    def set_close_response(self, *args):
        pass

    def connect(self, signal, callback):
        assert signal == "response"
        self.response = callback

    def present(self):
        self.presented = True

    def respond(self, choice):
        self.response(self, choice)


class Runner:
    def __init__(self):
        self.jobs = []

    def submit(self, *args, **kwargs):
        self.jobs.append((args, kwargs))


class Window:
    def __init__(self):
        self.runner = Runner()

    def get_focus(self):
        return None


def _bind(*, remote=False, profiles=False):
    ui = SimpleNamespace(
        enabled=Widget(active=True),
        endpoint=Widget("https://example.org/v1/chat/completions" if remote
                        else "http://127.0.0.1:11434/v1/chat/completions"),
        model=Widget("local-model"),
        remote=Widget(active=remote),
        key_env=Widget("LOCAL_TEST_KEY"),
        timeout=Widget("5"),
        input_limit=Widget("4000"),
        output_limit=Widget("256"),
        status=Widget("Configuré"),
        test_button=Widget(),
        reset_button=Widget(),
        preset_button=Widget(),
    )
    window = Window()
    lifetime = SettingsPageLifetime()
    saved = {
        "enabled": True, "endpoint": ui.endpoint.get_text(),
        "model": "local-model", "allow_remote": remote,
        "api_key_env": "LOCAL_TEST_KEY",
        "timeout_seconds": "5", "max_input_chars": "4000", "max_output_tokens": "256",
    }
    if profiles:
        ui.profile_name = Widget()
        ui.profile_info = Widget()
        ui.profile_add = Widget()
        ui.profile_select = Widget()
        ui.profile_delete = Widget()
    capture = bind_settings_ai_callbacks(
        window, ai_ui=ui, ai_cfg=saved, page_lifetime=lifetime,
        settings_state=SimpleNamespace(reset=lambda _tab: None, mark_dirty=lambda _tab: True),
        update_settings_actions=lambda: None,
        Adw=SimpleNamespace(MessageDialog=Dialog),
        TaskPriority=SimpleNamespace(USER_ACTION="user"),
    )
    return window, ui, lifetime, capture


def test_endpoint_edit_revokes_remote_consent_and_stale_confirmation():
    Dialog.instances.clear()
    window, ui, _lifetime, capture = _bind(remote=True)
    ui.test_button.emit("clicked", ui.test_button)
    assert len(Dialog.instances) == 1
    assert window.runner.jobs == []

    ui.endpoint.set_text("http://127.0.0.1:11434/v1/chat/completions")
    assert capture()["allow_remote"] is False
    Dialog.instances[-1].respond("accept")
    assert window.runner.jobs == []
    assert "renouveler la confirmation" in ui.status.text


def test_local_probe_is_lazy_and_late_result_cannot_change_disposed_view():
    Dialog.instances.clear()
    window, ui, lifetime, capture = _bind()
    assert capture()["provider"] == "openai-compatible"
    assert window.runner.jobs == []
    ui.test_button.emit("clicked", ui.test_button)
    assert len(window.runner.jobs) == 1
    assert Dialog.instances == []
    args, kwargs = window.runner.jobs[0]
    assert kwargs["kind"] == "settings"
    assert callable(args[1])  # Work scheduled, not executed by the constructor.
    status = ui.status.text
    lifetime.dispose()
    args[2]("Test réussi")
    args[3](RuntimeError("private-backend-error"))
    assert ui.status.text == status


def test_probe_logs_one_safe_terminal_event_per_executed_job(caplog, monkeypatch):
    import logging
    from cifereca.gui.llm_settings import LLMProbeResult

    window, ui, lifetime, _capture = _bind()
    secrets = (
        "SECRET_API_BEARER", "ENV_SECRET_NAME",
        "https://remote.example/secret?token=PRIVATE",
        "private-model-name", "Camille Dupont",
    )
    ui.key_env.set_text("ENV_SECRET_NAME")
    ui.model.set_text("private-model-name")
    outcomes = iter(("auth_refused", "success"))
    def probe(settings, *, remote_confirmed):
        assert settings["api_key_env"] == "ENV_SECRET_NAME"
        assert remote_confirmed is False
        status = next(outcomes)
        return LLMProbeResult(status, "Authentification refusée" if status == "auth_refused" else "Test réussi")

    monkeypatch.setattr(
        "cifereca.gui.settings_ai_actions.probe_llm_connection_result", probe,
    )
    with caplog.at_level(logging.INFO, logger="cifereca"):
        ui.test_button.emit("clicked", ui.test_button)
        first = window.runner.jobs[0][0]
        assert "operation=llm_connection_probe" not in caplog.text
        # First worker has really executed, even if its UI callback arrives late.
        result1 = first[1]()
        assert result1.status == "auth_refused"
        ui.model.set_text("new-model-name")
        ui.test_button.emit("clicked", ui.test_button)
        second = window.runner.jobs[1][0]
        result2 = second[1]()
        first[2](result1)  # Stale completion must not overwrite the latest test.
        assert ui.status.text == "Test synthétique en cours…"
        second[2](result2)
        assert "Test réussi" in ui.status.text
        lifetime.dispose()
        assert caplog.text.count("operation=llm_connection_probe") == 2
        assert "status=auth_refused" in caplog.text
        assert "status=success" in caplog.text
        assert "destination=local" in caplog.text
        for value in secrets:
            assert value not in caplog.text


def test_probe_exception_is_classified_without_str_or_repr(caplog, monkeypatch):
    import logging
    class HostileException(RuntimeError):
        def __str__(self):
            return "Bearer PRIVATE_TOKEN username=Camille"
        def __repr__(self):
            raise AssertionError("raw exception repr attempted")

    def raise_hostile(*_a, **_kw):
        raise HostileException("https://private.example/secret/model")

    monkeypatch.setattr(
        "cifereca.gui.settings_ai_actions.probe_llm_connection_result", raise_hostile,
    )
    window, ui, _life, _capture = _bind()
    with caplog.at_level(logging.INFO, logger="cifereca"):
        ui.test_button.emit("clicked", ui.test_button)
        args, _kwargs = window.runner.jobs[0]
        outcome = args[1]()
        assert outcome.status == "internal_error"
        args[2](outcome)
    assert "Test non concluant" in ui.status.text
    assert caplog.text.count("operation=llm_connection_probe") == 1
    assert "status=internal_error" in caplog.text
    assert "PRIVATE_TOKEN" not in caplog.text
    assert "private.example" not in caplog.text
    assert "Camille" not in caplog.text


def test_completed_probe_logs_after_page_disposal_even_when_ui_is_inert(caplog, monkeypatch):
    import logging
    from cifereca.gui.llm_settings import LLMProbeResult
    monkeypatch.setattr(
        "cifereca.gui.settings_ai_actions.probe_llm_connection_result",
        lambda *_a, **_kw: LLMProbeResult("timeout", "Délai de connexion dépassé"),
    )
    window, ui, lifetime, _capture = _bind()
    ui.test_button.emit("clicked", ui.test_button)
    args, _kwargs = window.runner.jobs[0]
    before = ui.status.text
    lifetime.dispose()
    with caplog.at_level(logging.INFO, logger="cifereca"):
        result = args[1]()
        args[2](result)
    assert ui.status.text == before
    assert caplog.text.count("operation=llm_connection_probe") == 1
    assert "status=timeout" in caplog.text


def test_preflight_rejection_and_refused_remote_consent_do_not_claim_executed_probe(caplog):
    import logging
    with caplog.at_level(logging.INFO, logger="cifereca"):
        window, ui, _life, _capture = _bind()
        ui.model.set_text("")
        ui.test_button.emit("clicked", ui.test_button)
        assert window.runner.jobs == []
        Dialog.instances.clear()
        remote_window, remote_ui, _life, _capture = _bind(remote=True)
        remote_ui.test_button.emit("clicked", remote_ui.test_button)
        assert len(Dialog.instances) == 1
        Dialog.instances[-1].respond("cancel")
        assert remote_window.runner.jobs == []
    assert "operation=llm_connection_probe" not in caplog.text


def test_probe_rejects_injected_labels_and_untrusted_status_in_log_and_ui(caplog, monkeypatch):
    import logging
    from cifereca.gui.llm_settings import LLMProbeResult

    sentinel = "TOKEN_PRIVATE_MODEL_PATH"
    for fake in (
        LLMProbeResult("auth_refused", sentinel),  # Valid status, hostile UI label.
        LLMProbeResult("Bearer " + sentinel, sentinel),
        LLMProbeResult([sentinel], sentinel),  # Annotation cannot validate types.
        SimpleNamespace(status="success", label=sentinel),
    ):
        window, ui, _lifetime, _capture = _bind()
        monkeypatch.setattr(
            "cifereca.gui.settings_ai_actions.probe_llm_connection_result",
            lambda *_args, **_kwargs: fake,
        )
        with caplog.at_level(logging.INFO, logger="cifereca"):
            ui.test_button.emit("clicked", ui.test_button)
            args, _kwargs = window.runner.jobs[-1]
            outcome = args[1]()
            args[2](outcome)
        expected = "auth_refused" if fake is not None and type(fake) is LLMProbeResult and fake.status == "auth_refused" else "inconclusive"
        assert outcome.status == expected
        assert ui.status.text.startswith(outcome.label)
        assert sentinel not in caplog.text
        assert sentinel not in ui.status.text
        assert caplog.text.count("operation=llm_connection_probe") >= 1
        caplog.clear()


def test_late_injected_callback_label_is_normalized_before_render():
    from cifereca.gui.llm_settings import LLMProbeResult
    window, ui, lifetime, _capture = _bind()
    ui.test_button.emit("clicked", ui.test_button)
    args, _kwargs = window.runner.jobs[0]
    args[2](LLMProbeResult("success", "URL_TOKEN_MUST_NOT_RENDER"))
    assert ui.status.text.startswith("Test réussi")
    assert "URL_TOKEN_MUST_NOT_RENDER" not in ui.status.text
    lifetime.dispose()


def test_cooperative_probe_cancel_is_logged_as_cancelled_not_internal_error(
    caplog, monkeypatch,
):
    import logging
    from cifereca.plugin_api import Cancelled

    marker = "TOKEN_MUST_NOT_BE_LOGGED"
    def cancelled(*_args, **_kwargs):
        raise Cancelled("private account bearer " + marker)

    monkeypatch.setattr(
        "cifereca.gui.settings_ai_actions.probe_llm_connection_result",
        cancelled,
    )
    window, ui, lifetime, _capture = _bind()
    with caplog.at_level(logging.INFO, logger="cifereca"):
        ui.test_button.emit("clicked", ui.test_button)
        args, _kwargs = window.runner.jobs[0]
        result = args[1]()
        args[2](result)
    assert result.status == "cancelled"
    assert result.label == "Test annulé"
    assert ui.status.text.startswith("Test annulé")
    assert caplog.text.count("operation=llm_connection_probe") == 1
    assert "status=cancelled" in caplog.text
    assert "status=internal_error" not in caplog.text
    assert marker not in caplog.text
    lifetime.dispose()


def test_cancelled_probe_result_is_recorded_even_after_page_disposal(
    caplog, monkeypatch,
):
    import logging
    from cifereca.plugin_api import Cancelled

    def cancelled(*_args, **_kwargs):
        raise Cancelled("private token DO_NOT_EXPORT")

    monkeypatch.setattr(
        "cifereca.gui.settings_ai_actions.probe_llm_connection_result",
        cancelled,
    )
    window, ui, lifetime, _capture = _bind()
    ui.test_button.emit("clicked", ui.test_button)
    args, _kwargs = window.runner.jobs[0]
    status_before = ui.status.text
    lifetime.dispose()
    with caplog.at_level(logging.INFO, logger="cifereca"):
        outcome = args[1]()
        args[2](outcome)
    assert outcome.status == "cancelled"
    assert ui.status.text == status_before
    assert caplog.text.count("operation=llm_connection_probe") == 1
    assert "status=cancelled" in caplog.text
    assert "DO_NOT_EXPORT" not in caplog.text


def test_named_profile_create_clone_delete_and_select_without_implicit_activation():
    window, ui, lifetime, capture = _bind(profiles=True)

    def action(name, button):
        ui.profile_name.set_text(name)
        button.emit("clicked", button)

    action("first", ui.profile_add)
    cfg = capture()
    assert cfg["active_profile"] == "first" and not cfg["enabled"]
    assert cfg["profiles"]["legacy"]["model"] == "local-model"
    ui.model.set_text("second-model")
    action("second", ui.profile_add)
    cfg = capture()
    assert cfg["profiles"]["first"]["model"] == "local-model"
    assert cfg["profiles"]["second"]["model"] == "second-model"
    action("second", ui.profile_delete)
    cfg = capture()
    assert cfg["active_profile"] is None and not cfg["enabled"]
    ui.endpoint.set_text("http://127.0.0.1:11434/v1/chat/completions")
    ui.model.set_text("third-model")
    action("third", ui.profile_add)
    assert capture()["active_profile"] == "third"
    action("first", ui.profile_select)
    assert ui.model.get_text() == "local-model"
    assert not capture()["enabled"]
    assert window.runner.jobs == []
    lifetime.dispose()


def test_queued_probe_of_superseded_profile_never_calls_transport(monkeypatch):
    window, ui, lifetime, _capture = _bind(profiles=True)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("superseded probe contacted backend")
    monkeypatch.setattr("cifereca.gui.settings_ai_actions.probe_llm_connection_result", forbidden)
    ui.test_button.emit("clicked", ui.test_button)
    job = window.runner.jobs[0][0]
    ui.profile_name.set_text("copy")
    ui.profile_add.emit("clicked", ui.profile_add)
    assert job[1]().status == "cancelled"
    lifetime.dispose()


def test_probe_http_status_visible_in_ui_and_trace_without_free_error_text(caplog, monkeypatch):
    import logging
    from cifereca.gui.llm_settings import LLMProbeResult

    monkeypatch.setattr(
        "cifereca.gui.settings_ai_actions.probe_llm_connection_result",
        lambda *_a, **_kw: LLMProbeResult("billing_required", "PRIVATE_BEARER", 402),
    )
    window, ui, _life, _capture = _bind()
    with caplog.at_level(logging.INFO, logger="cifereca"):
        ui.test_button.emit("clicked", ui.test_button)
        args, _kwargs = window.runner.jobs[0]
        result = args[1]()
        args[2](result)
    assert "HTTP 402" in ui.status.text
    assert "status=billing_required" in caplog.text
    assert "status_http=402" in caplog.text
    assert "PRIVATE_BEARER" not in ui.status.text + caplog.text
