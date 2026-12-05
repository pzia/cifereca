"""Entirely synthetic SSO transitions; never fixtures from a private trace."""
import importlib.util
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "cifereca_biblioaccess.py"
spec = importlib.util.spec_from_file_location("cifereca_biblioaccess", MODULE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


@pytest.mark.parametrize(("url", "status", "expected"), [
    ("https://www.biblioaccess.com/1409/Account/Login", 302, "redirect_to_idp"),
    ("https://mediatheques.agglo-larochelle.fr/login?service=fake", 200, "interactive_login_page"),
    ("https://mediatheques.agglo-larochelle.fr/cas/login?service=fake", 302, "cas_redirect_unverified"),
    ("https://www.biblioaccess.com/1409/?ticket=SYNTHETIC", 200, "landing_unverified"),
    ("https://www.biblioaccess.com/1409/Catalog/MyLoans", 200, "loans_page_unverified"),
    ("https://www.biblioaccess.com/1717/Account/Login", 302, "unsupported"),
    ("https://evil.example/1409/Account/Login", 302, "unsupported"),
    ("http://www.biblioaccess.com/1409/Account/Login", 302, "unsupported"),
    ("https://www.biblioaccess.com.evil.example/1409/Account/Login", 302, "unsupported"),
    ("https://user:secret@www.biblioaccess.com/1409/Account/Login", 302, "unsupported"),
    ("https://www.biblioaccess.com:444/1409/Account/Login", 302, "unsupported"),
    ("https://www.biblioaccess.com/1409/Account/Login#fragment", 302, "unsupported"),
    ("https://www.biblioaccess.com/1409/Account/Login", 401, "unsupported"),
    ("https://www.biblioaccess.com/1409/Catalog/MyLoans", 403, "unsupported"),
])
def test_synthetic_routes(url, status, expected):
    assert mod.classify_sso_transition(url, status) == expected


def test_configurable_account_probe_opt_in_no_automatic_network():
    p = mod.PLUGIN
    assert p.descriptor.state == "ready"
    assert p.descriptor.interactive_authentication
    assert p.descriptor.capabilities.loans is True
    assert p.descriptor.background_authentication_option_key == "authenticated_sync"
    assert [f.key for f in p.descriptor.credential_fields] == ["username", "password"]
    assert p.descriptor.credential_fields[1].secret
    session = p.create_session(
        credential_id="fake-credential", label="fake",
        credentials={"username": "SYNTHETIC", "password": "PRIVATE-SYNTHETIC"},
        options={"experimental_http_probe": "off"},
        config=None, storage=None, diagnostics=None,
    )
    assert session.provider_id == "biblioaccess.la-rochelle"
    assert session.credential_id == "fake-credential"
    assert session.credentials["username"] == "SYNTHETIC"
    with pytest.raises(mod.ProviderCapabilityError, match="probe_opt_in_required"):
        session.connect()
    assert session.accounts == []
    assert not session.connected
    session.close()
    assert not session.connected
    assert session.credentials == {}


def test_opt_in_get_probe_reports_stages_but_never_connects():
    class Stage:
        def __init__(self, phase, status):
            self.phase, self.status = phase, status

    class Preflight:
        script_count = 2
        same_origin_script_paths = ("/scripts/login.js",)
        external_script_count = 1
        field_names = ("username", "password")
        inline_identifier_names = ("_dc",)
 
    class FakeClient:
        calls = []
        def observe_entry_once(self):
            self.calls.append("entry")
            return Stage("entry_redirect_unverified", 302)
        def observe_login_once(self):
            self.calls.append("login")
            return Stage("login_html_unverified", 200)
        def login_preflight(self):
            self.calls.append("preflight")
            return Preflight()
        def close(self):
            self.calls.append("close")

    class Diagnostics:
        def __init__(self):
            self.events = []
        def add(self, category, operation, status, *, detail):
            self.events.append((category, operation, status, detail))

    client = FakeClient()
    diagnostics = Diagnostics()
    session = mod.PLUGIN.create_session(
        credential_id="cred-1", label="reader",
        credentials={"username": "PRIVATE-USER", "password": "PRIVATE-PASS"},
        options={"experimental_http_probe": "on"}, config=None, storage=None,
        diagnostics=diagnostics,
    )
    session._client_factory = lambda: client
    with pytest.raises(mod.ProviderCapabilityError, match="completed_login_not_attempted"):
        session.connect()
    assert client.calls == ["entry", "login", "preflight", "close"]
    assert not session.connected and session.accounts == []
    assert session.diagnostic_state()["probe_phase"] == "login_html_unverified"
    assert [x[2] for x in diagnostics.events] == [
        "started", "observed", "started", "observed", "observed"]
    assert diagnostics.events[-1][3]["field_names"] == ["username", "password"]
    assert diagnostics.events[-1][3]["challenge_resolved"] is False
    assert "PRIVATE-PASS" not in repr(diagnostics.events)
    with pytest.raises(mod.ProviderCapabilityError, match="already_attempted"):
        session.connect()
    assert client.calls == ["entry", "login", "preflight", "close"]
    session.close()


def test_probe_failure_logged_but_no_account_promoted():
    class BadClient:
        calls = []
        def observe_entry_once(self):
            self.calls.append("entry")
            raise ValueError("cas_entry_redirect_refused")
        def close(self):
            self.calls.append("close")
    class Diagnostics:
        events = []
        def add(self, category, operation, status, *, detail):
            self.events.append((status, detail))
    client = BadClient()
    diag = Diagnostics()
    session = mod.PLUGIN.create_session(
        credential_id="cred-1", label="reader",
        credentials={"username": "x", "password": "y"},
        options={"experimental_http_probe": "on"}, config=None, storage=None,
        diagnostics=diag,
    )
    session._client_factory = lambda: client
    with pytest.raises(mod.ProviderConfigurationError, match="biblioaccess_probe_http_failure"):
        session.connect()
    assert client.calls == ["entry", "close"]
    assert not session.connected and session.accounts == []
    assert diag.events[-1][1]["error_code"] == "biblioaccess_probe_http_failure"
    session.close()

def test_no_query_or_ticket_retained():
    classification = mod.classify_sso_transition(
        "https://www.biblioaccess.com/1409/?ticket=SYNTHETIC-PRIVATE", 200
    )
    assert classification == "landing_unverified"
    assert "SYNTHETIC-PRIVATE" not in classification


def _post_options():
    return {
        "experimental_http_probe": "post",
        "ajax_change_user": "false",
        "ajax_provider": "SYNTHETIC-IDP",
        "ajax_dc": "SYNTHETIC-FRESH-DYNAMIC",
        "ajax_remember_me": "false",
        "ajax_captcha": "",
        "ajax_captcha_check_value": "SYNTHETIC-FRESH-CHALLENGE",
    }


def _post_session(options, client=None, diagnostics=None):
    session = mod.PLUGIN.create_session(
        credential_id="synthetic-credential", label="fake-reader",
        credentials={"username": "SYNTHETIC-USERNAME",
                     "password": "PRIVATE-SYNTHETIC-PASSWORD"},
        options=options, config=None, storage=None, diagnostics=diagnostics,
    )
    if client is not None:
        session._client_factory = lambda: client
    return session


def test_post_mode_never_gets_network_when_dynamic_input_missing():
    for missing in ("ajax_dc", "ajax_captcha_check_value",
                    "ajax_remember_me", "ajax_provider", "ajax_captcha"):
        options = _post_options()
        options.pop(missing)
        session = _post_session(options, client=lambda: pytest.fail("no HTTP"))
        try:
            with pytest.raises(mod.ProviderConfigurationError,
                               match="post_inputs_required"):
                session.connect()
            assert not session.connected
            assert session.accounts == []
            assert not session.diagnostic_state()["probe_attempted"]
        finally:
            session.close()


def test_post_mode_invalid_dynamic_field_never_gets_network():
    options = _post_options()
    options["ajax_dc"] = "SYNTHETIC" + chr(10) + "INVALID"
    session = _post_session(options)
    try:
        with pytest.raises(mod.ProviderConfigurationError, match="shape_mismatch"):
            session.connect()
        assert not session.diagnostic_state()["probe_attempted"]
    finally:
        session.close()


def test_realistic_post_cas_myloans_diagnostics_still_never_connect():
    class Stage:
        def __init__(self, phase, status):
            self.phase, self.status = phase, status
    class Preflight:
        script_count = 1
        same_origin_script_paths = ("/login.js",)
        external_script_count = 1
        field_names = ("username", "password")
        inline_identifier_names = ("_dc", "captchaCheckValue")
    class AjaxResult:
        status = 200
        outcome = "success_reported"
    class Client:
        def __init__(self):
            self.calls = []
        def observe_entry_once(self):
            self.calls.append("entry")
            return Stage("entry_redirect_unverified", 302)
        def observe_login_once(self):
            self.calls.append("login")
            return Stage("login_html_unverified", 200)
        def login_preflight(self):
            self.calls.append("preflight")
            return Preflight()
        def submit_once(self, *, query, fields, consent):
            self.calls.append("post")
            assert consent is True
            assert query == {
                "changeUser": "false", "provider": "SYNTHETIC-IDP",
                "_dc": "SYNTHETIC-FRESH-DYNAMIC",
            }
            assert fields == {
                "username": "SYNTHETIC-USERNAME",
                "password": "PRIVATE-SYNTHETIC-PASSWORD",
                "rememberMe": "false", "captcha": "",
                "captchaCheckValue": "SYNTHETIC-FRESH-CHALLENGE",
            }
            return AjaxResult()
        def observe_cas_once(self):
            self.calls.append("cas")
            return Stage("landing_unverified", 200)
        def observe_loans_once(self):
            self.calls.append("loans")
            return Stage("loans_html_unverified", 200)
        def close(self):
            self.calls.append("close")
    class Diagnostics:
        def __init__(self):
            self.events = []
        def add(self, category, operation, status, *, detail):
            self.events.append((category, operation, status, detail))

    diagnostics = Diagnostics()
    client = Client()
    session = _post_session(_post_options(), client=client, diagnostics=diagnostics)
    try:
        with pytest.raises(mod.ProviderCapabilityError,
                           match="completed_identity_unverified"):
            session.connect()
        assert client.calls == [
            "entry", "login", "preflight", "post", "cas", "loans", "close"]
        assert session.accounts == [] and not session.connected
        assert session.diagnostic_state()["probe_phase"] == "loans_html_unverified"
        phases = [x[3]["phase"] for x in diagnostics.events]
        assert phases == [
            "entry", "entry", "institution_login", "institution_login",
            "login_preflight", "ajax_logon", "ajax_logon",
            "cas_return", "cas_return", "loans_page", "loans_page"]
        for secret in (
            "PRIVATE-SYNTHETIC-PASSWORD", "SYNTHETIC-FRESH-CHALLENGE",
            "SYNTHETIC-FRESH-DYNAMIC", "SYNTHETIC-USERNAME",
        ):
            assert secret not in repr(diagnostics.events)
        with pytest.raises(mod.ProviderCapabilityError, match="already_attempted"):
            session.connect()
        assert len(client.calls) == 7
    finally:
        session.close()


def test_reported_failed_ajax_does_not_fetch_cas_or_loans():
    class Stage:
        def __init__(self, phase, status):
            self.phase, self.status = phase, status
    class Preflight:
        script_count = 0
        same_origin_script_paths = ()
        external_script_count = 0
        field_names = ()
        inline_identifier_names = ()
    class Result:
        status = 200
        outcome = "failure_reported"
    class Client:
        def __init__(self):
            self.calls = []
        def observe_entry_once(self):
            self.calls.append("entry")
            return Stage("entry_redirect_unverified", 302)
        def observe_login_once(self):
            self.calls.append("login")
            return Stage("login_html_unverified", 200)
        def login_preflight(self):
            self.calls.append("preflight")
            return Preflight()
        def submit_once(self, **kwargs):
            self.calls.append("post")
            return Result()
        def observe_cas_once(self):
            pytest.fail("CAS must not be called after denied POST")
        def observe_loans_once(self):
            pytest.fail("MyLoans must not be called after denied POST")
        def close(self):
            self.calls.append("close")
    client = Client()
    session = _post_session(_post_options(), client=client)
    try:
        with pytest.raises(mod.ProviderCapabilityError,
                           match="completed_identity_unverified"):
            session.connect()
        assert client.calls == ["entry", "login", "preflight", "post", "close"]
        assert not session.connected
    finally:
        session.close()


def test_post_exception_is_not_echoed_in_journal():
    class Stage:
        def __init__(self, phase, status):
            self.phase, self.status = phase, status
    class Preflight:
        script_count = 0
        same_origin_script_paths = ()
        external_script_count = 0
        field_names = ()
        inline_identifier_names = ()
    class Client:
        def observe_entry_once(self):
            return Stage("entry_redirect_unverified", 302)
        def observe_login_once(self):
            return Stage("login_html_unverified", 200)
        def login_preflight(self):
            return Preflight()
        def submit_once(self, **kwargs):
            raise ValueError("SECRET-RAW-ERROR-DATA")
        def close(self):
            pass
    class Diagnostics:
        def __init__(self):
            self.events = []
        def add(self, category, operation, status, *, detail):
            self.events.append(detail)
    diagnostics = Diagnostics()
    session = _post_session(_post_options(), client=Client(), diagnostics=diagnostics)
    try:
        with pytest.raises(mod.ProviderConfigurationError,
                           match="biblioaccess_probe_http_failure"):
            session.connect()
        assert "SECRET-RAW-ERROR-DATA" not in repr(diagnostics.events)
        assert session.accounts == []
    finally:
        session.close()


def test_optional_catalogue_probe_logs_partial_read_without_rights(monkeypatch):
    from types import SimpleNamespace
    import sys
    observed = []
    class Catalogue:
        def __init__(self):
            observed.append("new")
        def search(self, query, *, max_pages):
            assert query == "un roman"
            assert max_pages == 1
            observed.append("search")
            return SimpleNamespace(status="page_budget_exhausted",
                                   book_ids=("123",), pages_observed=1)
        def read_observed_notice(self, book_id):
            assert book_id == "123"
            observed.append("detail")
            return SimpleNamespace(title="SYNTHETIC PRIVATE UNUSED")
        def close(self):
            observed.append("close")
    monkeypatch.setitem(sys.modules, "biblioaccess_catalogue_http",
                        SimpleNamespace(BiblioAccessCatalogueHTTP=Catalogue,
                                        CatalogueHTTPError=ValueError))
    events = []
    class Diagnostics:
        def add(self, cat, op, status, *, detail):
            events.append((status, detail))
    s = mod.LaRochelleSession(
        credential_id="test", label="test", credentials={},
        options={"experimental_catalogue_query": "un roman"},
        diagnostics=Diagnostics(),
    )
    try:
        s._probe_public_catalogue()
        assert observed == ["new", "search", "detail", "close"]
        assert [entry[1]["phase"] for entry in events] == [
            "catalogue_search", "catalogue_search",
            "catalogue_detail", "catalogue_detail"]
        assert events[1][1]["book_ids_observed"] == 1
        assert events[1][1]["completeness"] == "partial"
        assert events[3][1]["entitlements_verified"] is False
        assert "SYNTHETIC PRIVATE UNUSED" not in repr(events)
        assert not s.connected and s.accounts == []
    finally:
        s.close()


def test_no_catalogue_query_means_no_http_or_catalogue_client(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "biblioaccess_catalogue_http",
                        None)
    s = mod.LaRochelleSession(
        credential_id="test", label="test", credentials={},
        options={"experimental_catalogue_query": ""},
    )
    try:
        s._probe_public_catalogue()  # must return before any import
        assert not s.connected
    finally:
        s.close()


@pytest.mark.parametrize("script_path", [
    "https://mediatheques.agglo-larochelle.fr/assets/logon.js",
    "//evil.example/logon.js",
    "/assets/logon.js?token=SECRET",
    "/assets/logon.js#frag",
    "/assets/secret js",
    "/assets/\u00e9tape.js",
    "/" + "a" * 300,
])
def test_selected_script_path_invalid_before_any_network(script_path):
    session = mod.PLUGIN.create_session(
        credential_id="cred", label="test",
        credentials={"username": "SYNTHETIC", "password": "PRIVATE"},
        options={"experimental_http_probe": "on",
                 "experimental_login_script_path": script_path},
        config=None, storage=None, diagnostics=None)
    session._client_factory = lambda: pytest.fail("must fail before network")
    try:
        with pytest.raises(mod.ProviderConfigurationError, match="script_path_invalid"):
            session.connect()
        assert not session.diagnostic_state()["probe_attempted"]
    finally:
        session.close()


def test_explicit_script_probe_uses_observed_path_and_logs_only_structure():
    from types import SimpleNamespace
    recorded = []
    events = []

    class Client:
        def observe_entry_once(self):
            recorded.append("entry")
            return SimpleNamespace(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            recorded.append("login")
            return SimpleNamespace(phase="login_html_unverified", status=200)
        def login_preflight(self):
            recorded.append("preflight")
            return SimpleNamespace(
                script_count=1,
                same_origin_script_paths=("/assets/logon.js",),
                external_script_count=1,
                field_names=("username",), inline_identifier_names=())
        def inspect_login_script_once(self, *, path, consent):
            recorded.append("script")
            assert consent is True and path == "/assets/logon.js"
            return SimpleNamespace(
                identifier_names=("_dc", "captchaCheckValue"),
                ajax_endpoint_referenced=True, executable=False,
                value_provenance_verified=False)
        def close(self):
            recorded.append("close")

    class Diagnostics:
        def add(self, category, operation, status, *, detail):
            events.append((status, detail))

    session = mod.PLUGIN.create_session(
        credential_id="cred", label="test",
        credentials={"username": "PRIVATE-USER", "password": "PRIVATE-PASS"},
        options={"experimental_http_probe": "on",
                 "experimental_login_script_path": "/assets/logon.js"},
        config=None, storage=None, diagnostics=Diagnostics())
    session._client_factory = Client
    try:
        with pytest.raises(mod.ProviderCapabilityError, match="completed_login_not_attempted"):
            session.connect()
        assert recorded == ["entry", "login", "preflight", "script", "close"]
        phases = [detail["phase"] for _, detail in events]
        assert phases[-2:] == ["login_script", "login_script"]
        last = events[-1][1]
        assert last["identifier_names"] == ["_dc", "captchaCheckValue"]
        assert last["ajax_endpoint_referenced"] is True
        assert last["value_provenance_verified"] is False
        assert last["challenge_resolved"] is False
        assert "PRIVATE-PASS" not in repr(events)
        assert not session.connected and session.accounts == []
    finally:
        session.close()


def test_explicit_script_probe_failure_never_sends_post():
    from types import SimpleNamespace
    calls = []
    details = []
    class Client:
        def observe_entry_once(self):
            calls.append("entry")
            return SimpleNamespace(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            calls.append("login")
            return SimpleNamespace(phase="login_html_unverified", status=200)
        def login_preflight(self):
            calls.append("preflight")
            return SimpleNamespace(
                script_count=1, same_origin_script_paths=("/assets/other.js",),
                external_script_count=1, field_names=(),
                inline_identifier_names=())
        def inspect_login_script_once(self, *, path, consent):
            from biblioaccess_ajax_cas import AjaxCasError
            calls.append("script")
            raise AjaxCasError("cas_script_unobserved")
        def submit_once(self, **kwargs):
            pytest.fail("POST must not run if explicit JS probe fails")
        def close(self):
            calls.append("close")
    class Diagnostics:
        def add(self, category, operation, status, *, detail):
            details.append(detail)

    options = _post_options()
    options["experimental_login_script_path"] = "/assets/logon.js"
    session = _post_session(options, client=Client(), diagnostics=Diagnostics())
    try:
        with pytest.raises(mod.ProviderConfigurationError, match="cas_script_unobserved"):
            session.connect()
        assert calls == ["entry", "login", "preflight", "script", "close"]
        assert details[-1]["error_code"] == "cas_script_unobserved"
        assert "logon.js" not in repr(details[-1])
        assert not session.connected and session.accounts == []
    finally:
        session.close()


def test_unique_pagespeed_logon_is_selected_without_manual_account_option():
    from types import SimpleNamespace
    found = "/ui/250297600004/plug-in/logon/logon.js.pagespeed.ce.E1q2XCAAyC.js"
    calls = []
    diagnostics = []
    class Client:
        def observe_entry_once(self):
            calls.append("entry")
            return SimpleNamespace(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            calls.append("login")
            return SimpleNamespace(phase="login_html_unverified", status=200)
        def login_preflight(self):
            calls.append("preflight")
            return SimpleNamespace(
                script_count=3,
                same_origin_script_paths=("/scripts/vendor.js", found, "/assets/app.js"),
                external_script_count=3,
                field_names=("username", "password"),
                inline_identifier_names=())
        def inspect_login_script_once(self, *, path, consent):
            assert consent is True and path == found
            calls.append("script")
            return SimpleNamespace(
                identifier_names=("_dc", "captchaCheckValue"),
                ajax_endpoint_referenced=True)
        def close(self):
            calls.append("close")
    class Diagnostics:
        def add(self, category, operation, status, *, detail):
            diagnostics.append(detail)
    s = mod.PLUGIN.create_session(
        credential_id="synthetic", label="reader",
        credentials={"username": "PRIVATE-USER", "password": "PRIVATE-PASS"},
        options={"experimental_http_probe": "on"},
        config=None, storage=None, diagnostics=Diagnostics())
    s._client_factory = Client
    try:
        with pytest.raises(mod.ProviderCapabilityError, match="completed_login_not_attempted"):
            s.connect()
        assert calls == ["entry", "login", "preflight", "script", "close"]
        assert diagnostics[-1]["phase"] == "login_script"
        assert diagnostics[-1]["selection"] == "auto"
        assert diagnostics[-1]["ajax_endpoint_referenced"] is True
        assert s.diagnostic_state()["probe_phase"] == "script_structure_unverified"
        assert found not in repr(diagnostics[-1])
        assert not s.connected and s.accounts == []
    finally:
        s.close()


@pytest.mark.parametrize("paths", [
    (),
    ("/assets/app.js",),
    ("/scripts/logon.js", "/plugins/logon.js"),
    ("/scripts/logon.js", "/plugins/logon.js.pagespeed.ce.AA.js"),
])
def test_auto_logon_skips_absent_or_ambiguous_sources(paths):
    assert mod._observed_logon_script(paths) == ""


def test_auto_logon_picks_plain_static_script_too():
    assert mod._observed_logon_script(
        ("/assets/jquery.js", "/plug-in/logon/logon.js")
    ) == "/plug-in/logon/logon.js"


def test_auto_post_mode_reuses_one_session_without_manual_ajax_options():
    from types import SimpleNamespace
    events = []
    calls = []
    class Client:
        def observe_entry_once(self):
            calls.append("entry")
            return SimpleNamespace(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            calls.append("login")
            return SimpleNamespace(phase="login_html_unverified", status=200)
        def login_preflight(self):
            calls.append("preflight")
            return SimpleNamespace(
                script_count=0, same_origin_script_paths=(),
                external_script_count=0, field_names=("username",),
                inline_identifier_names=())
        def submit_observed_login_once(self, *, username, password, consent):
            calls.append("auto_post")
            assert consent is True
            assert username == "PRIVATE-SYNTHETIC-USER"
            assert password == "PRIVATE-SYNTHETIC-PASSWORD"
            return SimpleNamespace(status=200, outcome="failure_reported")
        def observe_cas_once(self):
            pytest.fail("no CAS for unsuccessful AJAX response")
        def close(self):
            calls.append("close")
    class Diagnostics:
        def add(self, category, operation, status, *, detail):
            events.append(detail)
    s = mod.PLUGIN.create_session(
        credential_id="cred", label="reader",
        credentials={"username": "PRIVATE-SYNTHETIC-USER",
                     "password": "PRIVATE-SYNTHETIC-PASSWORD"},
        options={"experimental_http_probe": "auto-post"},
        config=None, storage=None, diagnostics=Diagnostics())
    s._client_factory = Client
    try:
        with pytest.raises(mod.ProviderCapabilityError, match="completed_identity_unverified"):
            s.connect()
        assert calls == ["entry", "login", "preflight", "auto_post", "close"]
        assert any(e["phase"] == "ajax_logon" and e.get("outcome") == "failure_reported"
                   for e in events)
        assert "PRIVATE-SYNTHETIC" not in repr(events)
        assert not s.connected and s.accounts == []
    finally:
        s.close()


@pytest.mark.parametrize(("failure_step", "expected_phase"), [
    ("entry", "entry"),
    ("login", "institution_login"),
    ("preflight", "login_preflight"),
    ("post", "ajax_logon"),
    ("cas", "cas_return"),
    ("loans", "loans_page"),
])
def test_error_diagnostic_reports_failing_ssostep_not_generic_preflight(
    failure_step, expected_phase,
):
    from types import SimpleNamespace
    events, calls = [], []

    class Client:
        def step(self, name):
            calls.append(name)
            if name == failure_step:
                raise ValueError("SYNTHETIC-PRIVATE-DETAIL")
        def observe_entry_once(self):
            self.step("entry")
            return SimpleNamespace(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            self.step("login")
            return SimpleNamespace(phase="login_html_unverified", status=200)
        def login_preflight(self):
            self.step("preflight")
            return SimpleNamespace(
                script_count=0, same_origin_script_paths=(),
                external_script_count=0, field_names=(), inline_identifier_names=())
        def submit_observed_login_once(self, **kwargs):
            self.step("post")
            return SimpleNamespace(
                outcome="success_reported", status=200,
                error_count=0, message_present=False)
        def observe_cas_once(self):
            self.step("cas")
            return SimpleNamespace(phase="landing_unverified", status=200)
        def observe_loans_once(self):
            self.step("loans")
            return SimpleNamespace(phase="loans_html_unverified", status=200)
        def close(self):
            calls.append("closed")

    class Diagnostics:
        def add(self, category, operation, status, *, detail):
            events.append((status, detail))

    session = mod.PLUGIN.create_session(
        credential_id="synthetic", label="reader",
        credentials={"username": "SYNTHETIC", "password": "SYNTHETIC"},
        options={"experimental_http_probe": "auto-post"},
        config=None, storage=None, diagnostics=Diagnostics())
    session._client_factory = Client
    try:
        with pytest.raises(mod.ProviderConfigurationError, match="biblioaccess_probe_http_failure"):
            session.connect()
        status, detail = events[-1]
        assert status == "error"
        assert detail["phase"] == expected_phase
        assert detail["error_code"] == "biblioaccess_probe_http_failure"
        assert "SYNTHETIC-PRIVATE-DETAIL" not in repr(events)
        assert calls[-1] == "closed"
        assert not session.connected and session.accounts == []
    finally:
        session.close()


def test_ajax_failure_diagnostic_reports_only_json_presence_and_error_count():
    from types import SimpleNamespace
    events = []

    class Client:
        def observe_entry_once(self):
            return SimpleNamespace(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            return SimpleNamespace(phase="login_html_unverified", status=200)
        def login_preflight(self):
            return SimpleNamespace(
                script_count=0, same_origin_script_paths=(),
                external_script_count=0, field_names=(), inline_identifier_names=())
        def submit_observed_login_once(self, **kwargs):
            return SimpleNamespace(
                status=200, outcome="failure_reported",
                error_count=2, message_present=True)
        def close(self):
            pass

    class Diagnostics:
        def add(self, category, operation, status, *, detail):
            events.append(detail)

    session = mod.PLUGIN.create_session(
        credential_id="synthetic", label="reader",
        credentials={"username": "SYNTHETIC", "password": "SYNTHETIC"},
        options={"experimental_http_probe": "auto-post"},
        config=None, storage=None, diagnostics=Diagnostics())
    session._client_factory = Client
    try:
        with pytest.raises(mod.ProviderCapabilityError, match="completed_identity_unverified"):
            session.connect()
        answer = next(x for x in events if x["phase"] == "ajax_logon"
                      and x.get("outcome") == "failure_reported")
        assert answer["reported_error_count"] == 2
        assert answer["response_message_present"] is True
        assert answer["identity_verified"] is False
        assert session.accounts == [] and not session.connected
    finally:
        session.close()


def _synced_session(*, rows=None, logout=True, expired=False, credential="cred-a",
                    partial_rows=0, pagination=False, status=200):
    """No real cookie, title, identifier or private capture enters the tests."""
    from types import SimpleNamespace as NS

    if rows is None:
        rows = [NS(
            product_ref="10001", book_id="20002",
            title="SYNTHETIC-BOOK", due_at_local="08/11/2026 12:30:00",
            acsm_offer_present=True,
        )]
    calls = []

    class Client:
        def __init__(self):
            self.closed = False
        def observe_entry_once(self):
            calls.append("entry")
            return NS(phase="entry_redirect_unverified", status=302)
        def observe_login_once(self):
            calls.append("login")
            return NS(phase="login_html_unverified", status=200)
        def login_preflight(self):
            calls.append("preflight")
            return NS(
                script_count=0, same_origin_script_paths=(),
                external_script_count=0, field_names=(),
                inline_identifier_names=())
        def submit_observed_login_once(self, *, username, password, consent):
            assert username == "SYNTHETIC-USER"
            assert password == "SYNTHETIC-SECRET" and consent is True
            calls.append("post")
            return NS(
                outcome="success_reported", status=200,
                error_count=0, message_present=False)
        def observe_cas_once(self):
            calls.append("cas")
            return NS(phase="landing_unverified", status=200)
        def observe_loans_once(self):
            calls.append("initial_loans")
            return NS(
                phase="loans_html_unverified", status=status,
                page_book_link_count=len(rows),
                page_book_unique_count=len(rows),
                page_loan_row_count=len(rows),
                page_loan_row_partial_count=partial_rows,
                logout_form_observed=logout,
                pagination_observed=pagination,
                _loan_rows=tuple(rows))
        def read_authenticated_loans(self):
            calls.append("live_loans")
            if expired:
                raise RuntimeError("PRIVATE-SYNTHETIC-SESSION-CLOSED")
            return self.observe_loans_once()
        def close(self):
            self.closed = True
            calls.append("close")
    client = Client()
    session = mod.PLUGIN.create_session(
        credential_id=credential, label="SYNTHETIC-READER",
        credentials={"username": "SYNTHETIC-USER", "password": "SYNTHETIC-SECRET"},
        options={"authenticated_sync": "on", "experimental_http_probe": "off"},
        config=None, storage=None, diagnostics=None,
    )
    session._client_factory = lambda: client
    return session, client, calls


def test_background_auth_promotes_only_positive_cookie_scoped_account_and_loan():
    from cifereca.plugin_api import read_loan_inventory

    session, http, calls = _synced_session()
    accounts = session.connect()
    assert session.connected is True
    assert len(accounts) == 1
    account = accounts[0]
    assert account is session.accounts[0] and account.unique_id == "primary"
    assert account.credential_id == "cred-a"
    assert not http.closed
    account.identity_id = "identity-a"  # Core does this on registration
    observed = read_loan_inventory(session, account)
    assert observed.status == "success" and observed.reason_code is None
    assert observed.branch_claims_complete("biblioaccess", "digital")
    assert len(observed.loans) == 1
    loan = observed.loans[0]
    assert loan.id == "biblioaccess:1409:10001"
    assert loan.record_id == "20002" and loan.title == "SYNTHETIC-BOOK"
    assert loan.medium == "digital"
    assert loan.due_at.startswith("2026-11-08T12:30:00+01:00")
    assert loan.source_provider == mod.PROVIDER_ID
    assert loan.source_credential == "cred-a"
    assert loan.source_account_id == "primary"
    assert loan.identity_id == "identity-a"
    assert loan.ebook_url is None and loan.can_return is False
    assert calls.count("post") == 1
    assert calls.count("live_loans") == 1
    assert "PRIVATE" not in repr(observed)
    session.close()
    assert http.closed and not session.connected and session.accounts == []


def test_background_sync_rejects_missing_logout_form_without_retaining_session():
    session, http, calls = _synced_session(logout=False)
    with pytest.raises(mod.ProviderConfigurationError, match="authenticated_page_unverified"):
        session.connect()
    assert not session.connected and not session.accounts and http.closed
    assert calls.count("post") == 1
    session.close()


def test_background_synced_authenticated_empty_page_is_complete_but_not_return_permission():
    from cifereca.plugin_api import read_loan_inventory

    session, http, calls = _synced_session(rows=[])
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        observation = read_loan_inventory(session, account)
        assert observation.status == "success"
        assert observation.loans == ()
        assert observation.branch_claims_complete("biblioaccess", "digital")
        # Core still requires an explicit provider opt-in declaration before
        # using absence as a negative observation for a local loan.
        from cifereca.core.sync_coordination import _complete_digital_loan_scope
        assert _complete_digital_loan_scope(account, observation, session) is None
        assert calls.count("post") == 1
    finally:
        session.close()


@pytest.mark.parametrize(("partial_rows", "pagination", "status", "reason"), [
    (1, False, 200, "inventory_not_exhaustive"),
    (0, True, 200, "pagination_incomplete"),
    (0, False, 206, "inventory_not_exhaustive"),
])
def test_inventory_does_not_claim_complete_when_page_is_unqualified(
        partial_rows, pagination, status, reason):
    from cifereca.plugin_api import read_loan_inventory
    session, client, calls = _synced_session(
        partial_rows=partial_rows, pagination=pagination, status=status)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        result = read_loan_inventory(session, account)
        assert result.status == "partial"
        assert result.reason_code == reason
        assert len(result.loans) == 1  # valid positive rows are preserved
        assert not result.branch_claims_complete("biblioaccess", "digital")
        assert calls.count("live_loans") == 1
        assert calls.count("post") == 1
    finally:
        session.close()


def test_five_complete_myloans_rows_claim_single_digital_branch():
    from cifereca.plugin_api import read_loan_inventory
    from types import SimpleNamespace as NS
    rows = [
        NS(product_ref=str(10000 + n), book_id=str(20000 + n),
           title="SYNTHETIC-" + str(n),
           due_at_local="08/11/2026 12:30:00",
           acsm_offer_present=True)
        for n in range(5)
    ]
    session, client, calls = _synced_session(rows=rows)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        observed = read_loan_inventory(session, account)
        assert observed.status == "success" and len(observed.loans) == 5
        assert len(observed.branches) == 1
        branch, = observed.branches
        assert (branch.upstream, branch.medium, branch.completeness,
                branch.pagination_complete) == (
                    "biblioaccess", "digital", "complete", True)
        assert calls.count("live_loans") == 1 and calls.count("post") == 1
    finally:
        session.close()


@pytest.mark.parametrize("armed,expired", [(True, False), (False, False), (True, True)])
def test_myloans_trace_boundary_wraps_only_the_existing_read(armed, expired):
    from cifereca.diagnostic_task_context import (
        arm_loan_inventory_trace, diagnostic_task_reference, diagnostic_task_scope,
        finish_loan_inventory_trace,
    )

    session, client, calls = _synced_session(expired=expired)
    account, = session.connect()
    account.identity_id = "identity-a"
    read = client.read_authenticated_loans
    observed_refs = []

    def observe_read():
        observed_refs.append(diagnostic_task_reference())
        return read()

    client.read_authenticated_loans = observe_read
    try:
        with diagnostic_task_scope():
            parent = diagnostic_task_reference()
            if armed:
                arm_loan_inventory_trace(parent)
            if expired:
                with pytest.raises(mod.ProviderCapabilityError, match="loan_inventory_unavailable"):
                    session.loan_inventory_snapshot(account)
            else:
                result = session.loan_inventory_snapshot(account)
                assert result.status == "success" and len(result.loans) == 1

            read_ref, = observed_refs
            assert diagnostic_task_reference() == parent
            assert (read_ref != parent) is armed
            expected_ref = read_ref if armed and not expired else None
            assert finish_loan_inventory_trace(parent) == (armed, expected_ref)
        assert calls.count("live_loans") == 1 and calls.count("post") == 1
    finally:
        session.close()


def test_in_flight_account_identity_change_fails_closed_and_revokes_jar():
    session, client, calls = _synced_session()
    account, = session.connect()
    account.identity_id = "identity-a"
    original = client.read_authenticated_loans

    def drift_during_get():
        answer = original()
        account.identity_id = "identity-b"
        return answer

    client.read_authenticated_loans = drift_during_get
    with pytest.raises(mod.ProviderCapabilityError, match="loan_inventory_unavailable"):
        session.loan_inventory_snapshot(account)
    assert not session.connected and client.closed
    assert calls.count("live_loans") == 1 and calls.count("post") == 1
    session.close()


def test_login_session_expiry_revokes_borrower_and_never_reuses_cookie():
    from cifereca.plugin_api import read_loan_inventory

    session, http, calls = _synced_session(expired=True)
    account, = session.connect()
    account.identity_id = "identity-a"
    observation = read_loan_inventory(session, account)
    assert observation.status == "failed"
    assert observation.reason_code == "read_failed"
    assert not session.connected and session.accounts == []
    assert http.closed
    with pytest.raises(mod.ProviderCapabilityError, match="loan_account_unbound"):
        session.loans(account)
    assert calls.count("post") == 1
    session.close()


def test_loan_binding_rejects_other_credential_and_different_account_object():
    from cifereca.plugin_api import read_loan_inventory
    from dataclasses import replace

    one, client_one, calls_one = _synced_session(credential="cred-one")
    two, client_two, calls_two = _synced_session(credential="cred-two")
    try:
        a, = one.connect()
        b, = two.connect()
        a.identity_id = "identity-one"
        b.identity_id = "identity-two"
        with pytest.raises(mod.ProviderCapabilityError, match="loan_account_unbound"):
            one.loan_inventory_snapshot(replace(a))
        with pytest.raises(mod.ProviderCapabilityError, match="loan_account_unbound"):
            one.loan_inventory_snapshot(b)
    finally:
        # Validation failure may disconnect one, but never the other.
        assert two.connected is True and b.credential_id == "cred-two"
        assert calls_two.count("post") == 1
        one.close()
        two.close()
    assert client_one.closed and client_two.closed


def test_background_sync_requires_literal_opt_in_even_for_valid_probe_options():
    session, client, calls = _synced_session()
    session.options["authenticated_sync"] = "true"
    session.options["experimental_http_probe"] = "auto-post"
    with pytest.raises(mod.ProviderCapabilityError, match="completed_identity_unverified"):
        session.connect()
    assert client.closed and not session.connected and session.accounts == []
    session.close()


def test_authenticated_sync_does_not_get_stale_experimental_js():
    """Legacy diagnostic JS cannot block background auth or add a GET."""
    session, http, calls = _synced_session()
    session.options["experimental_http_probe"] = "on"
    session.options["experimental_login_script_path"] = "/scripts/old.pagespeed.js"
    try:
        accounts = session.connect()
        assert len(accounts) == 1 and session.connected is True
        assert calls.count("post") == 1
        assert calls == [
            "entry", "login", "preflight", "post", "cas", "initial_loans"]
    finally:
        session.close()


def test_live_loan_inventory_diagnostic_reports_only_counts_and_qualified_coverage():
    from cifereca.plugin_api import read_loan_inventory

    class Diagnostics:
        def __init__(self):
            self.events = []
        def add(self, category, operation, status, *, detail):
            self.events.append((category, operation, status, detail))

    session, http, calls = _synced_session()
    diagnostics = Diagnostics()
    session._diagnostics = diagnostics
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        observed = read_loan_inventory(session, account)
        assert observed.status == "success"
        live_events = [
            (status, detail) for _, _, status, detail in diagnostics.events
            if detail.get("phase") == "loan_inventory"
        ]
        assert len(live_events) == 1
        status, detail = live_events[0]
        assert status == "observed"
        assert detail["page_loan_row_count"] == 1
        assert detail["page_loan_row_partial_count"] == 0
        assert detail["completeness"] == "complete"
        assert detail["connected"] is True
        assert detail["session_revoked"] is False
        assert detail["probe"] == "authenticated_sync"
        assert "credential_id" not in detail
        assert session.diagnostic_state()["probe_phase"] == "loan_inventory_observed"
        for secret in ("SYNTHETIC-BOOK", "SYNTHETIC-USER", "SYNTHETIC-SECRET"):
            assert secret not in repr(live_events)
        assert calls.count("post") == 1
    finally:
        session.close()


def test_expired_inventory_emits_closed_public_code_and_revokes_cookies():
    from cifereca.plugin_api import read_loan_inventory

    class Diagnostics:
        def __init__(self):
            self.events = []
        def add(self, category, operation, status, *, detail):
            self.events.append((status, detail))

    session, http, calls = _synced_session(expired=True)
    session._diagnostics = diag = Diagnostics()
    account, = session.connect()
    account.identity_id = "identity-a"
    observed = read_loan_inventory(session, account)
    assert observed.status == "failed"
    assert not session.connected and http.closed
    assert session.diagnostic_state()["probe_phase"] == "loan_inventory_failed"
    errors = [d for status, d in diag.events
              if status == "error" and d.get("phase") == "loan_inventory"]
    assert len(errors) == 1
    assert errors[0]["error_code"] == "biblioaccess_loan_inventory_unavailable"
    assert errors[0]["session_revoked"] is True
    assert errors[0]["connected"] is False
    assert "PRIVATE-SYNTHETIC-SESSION-CLOSED" not in repr(diag.events)
    assert calls.count("post") == 1
    session.close()


def test_known_cas_expiry_code_remains_classified_without_leaking_url():
    from cifereca.plugin_api import read_loan_inventory
    from biblioaccess_ajax_cas import AjaxCasError

    class Diagnostics:
        def __init__(self):
            self.events = []
        def add(self, _category, _operation, status, *, detail):
            self.events.append((status, detail))

    session, http, calls = _synced_session()
    session._diagnostics = diag = Diagnostics()
    account, = session.connect()
    account.identity_id = "identity-a"
    def expired():
        calls.append("live_loans")
        raise AjaxCasError("cas_authenticated_page_unverified")
    http.read_authenticated_loans = expired
    result = read_loan_inventory(session, account)
    assert result.status == "failed"
    assert session.connected is False and http.closed
    failures = [d for status, d in diag.events
                if status == "error" and d.get("phase") == "loan_inventory"]
    assert len(failures) == 1
    assert failures[0]["error_code"] == "cas_authenticated_page_unverified"
    assert failures[0]["session_revoked"] is True
    assert calls.count("post") == 1
    session.close()


def test_diagnostic_sink_failure_never_leaks_private_traceback(caplog):
    import logging
    from cifereca.plugin_api import read_loan_inventory

    class BrokenDiagnostics:
        def add(self, category, operation, status, *, detail):
            raise RuntimeError("PRIVATE-SYNTHETIC-ACSM-TOKEN-NEVER-LOG")

    session, http, calls = _synced_session()
    session._diagnostics = BrokenDiagnostics()
    try:
        with caplog.at_level(logging.WARNING, logger="cifereca.plugin.biblioaccess"):
            account, = session.connect()
            account.identity_id = "identity-a"
            snapshot = read_loan_inventory(session, account)
        assert snapshot.status == "success" and len(snapshot.loans) == 1
        assert "biblioaccess_probe_diagnostic_sink_failed" in caplog.text
        assert "PRIVATE-SYNTHETIC-ACSM-TOKEN-NEVER-LOG" not in caplog.text
        assert calls.count("post") == 1
    finally:
        session.close()


def test_production_account_declaration_has_no_stale_ajax_or_manual_diagnostic_fields():
    descriptor = mod.PLUGIN.descriptor
    assert [field.key for field in descriptor.credential_fields] == [
        "username", "password"]
    assert [field.key for field in descriptor.account_options] == [
        "authenticated_sync", "manual_loan_limit"]
    assert not any(field.key.startswith(("ajax_", "experimental_http_probe"))
                   for field in descriptor.account_options)
    assert descriptor.account_options[0].default == "off"
    assert descriptor.background_authentication_option_key == "authenticated_sync"
    assert descriptor.interactive_authentication is True
    assert descriptor.capabilities.loans is True


def test_legacy_technical_options_are_still_supported_when_already_persisted():
    """Retiring Settings rows must not silently delete a legacy probe path."""
    session = mod.PLUGIN.create_session(
        credential_id="SYNTHETIC-CREDENTIAL",
        label="SYNTHETIC",
        credentials={"username": "SYNTHETIC-USER", "password": "SYNTHETIC-PASS"},
        options={
            "authenticated_sync": "off",
            "experimental_http_probe": "post",
            "ajax_change_user": "false",
            "ajax_provider": "SYNTHETIC-IDP",
            "ajax_dc": "SYNTHETIC-FRESH-DYNAMIC",
            "ajax_remember_me": "false",
            "ajax_captcha": "",
            "ajax_captcha_check_value": "SYNTHETIC-CHALLENGE",
        },
        config=None, storage=None, diagnostics=None,
    )
    try:
        query, fields = session._post_payload()
        assert query["provider"] == "SYNTHETIC-IDP"
        assert fields["username"] == "SYNTHETIC-USER"
        assert fields["captchaCheckValue"] == "SYNTHETIC-CHALLENGE"
        assert session.connected is False
    finally:
        session.close()


def test_active_loan_acsm_download_uses_fresh_signed_action_on_every_call(
    monkeypatch, tmp_path,
):
    """Core does not receive or persist the signed URL; re-download allowed."""
    from types import SimpleNamespace as NS
    from cifereca.plugin_api import read_loan_inventory
    import biblioaccess_acsm_delivery

    signed = (
        "https://entrepot2r.numilog.com/fulfillment/URLLink.acsm"
        "?code=PRIVATE-SYNTHETIC-URL-TOKEN"
    )
    row = NS(
        product_ref="10001", book_id="20002", title="SYNTHETIC-BOOK",
        due_at_local="08/11/2026 12:30:00", acsm_offer_present=True,
        acsm_url=signed,
    )
    session, client, calls = _synced_session(rows=[row])
    received = []
    def stage(url, folder):
        received.append(url)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("offer-" + str(len(received)) + ".acsm")
        path.write_bytes(b"SYNTHETIC-ACSM-CONTENT")
        return path
    monkeypatch.setattr(biblioaccess_acsm_delivery, "stage_loan_acsm", stage)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        loan, = read_loan_inventory(session, account).loans
        assert loan.raw == {"acsm_offer_present": True}
        assert loan.ebook_url is None
        for attempt in range(2):
            path, returned_url = session.download_digital(loan, account, tmp_path)
            assert returned_url == ""
            assert path.read_bytes() == b"SYNTHETIC-ACSM-CONTENT"
            assert path.suffix == ".acsm"
        assert received == [signed, signed]
        assert calls.count("post") == 1  # No repeat auth on re-download.
        assert calls.count("live_loans") == 3  # One inventory + two fresh offers.
        assert "PRIVATE-SYNTHETIC-URL-TOKEN" not in repr(loan)
        assert session.connected is True
    finally:
        session.close()
    assert client.closed


def test_signed_acsm_cannot_be_downloaded_for_another_credential_or_book(
    monkeypatch, tmp_path,
):
    from dataclasses import replace
    from types import SimpleNamespace as NS
    import biblioaccess_acsm_delivery

    row = NS(
        product_ref="10001", book_id="20002", title="SYNTHETIC-BOOK",
        due_at_local="08/11/2026 12:30:00", acsm_offer_present=True,
        acsm_url="https://entrepot2r.numilog.com/fulfillment/URLLink.acsm?x=secret",
    )
    session, client, calls = _synced_session(rows=[row])
    monkeypatch.setattr(biblioaccess_acsm_delivery, "stage_loan_acsm",
                        lambda *args: pytest.fail("unexpected delivery"))
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        loan, = session.loans(account)
        with pytest.raises(mod.ProviderCapabilityError, match="loan_account_unbound"):
            session.download_digital(
                replace(loan, source_credential="other"), account, tmp_path)
        assert client.closed is False
        with pytest.raises(mod.ProviderCapabilityError, match="acsm_offer_unavailable"):
            session.download_digital(
                replace(loan, record_id="other"), account, tmp_path)
        # The CAS session remains usable; the user can re-download later.
        assert client.closed is False and session.connected
        assert calls.count("post") == 1
    finally:
        session.close()


def test_no_signed_offer_produces_a_visible_loan_but_no_auto_download():
    from types import SimpleNamespace as NS

    row = NS(
        product_ref="10001", book_id="20002", title="SYNTHETIC-BOOK",
        due_at_local="08/11/2026 12:30:00",
        acsm_offer_present=False, acsm_url=None,
    )
    session, client, calls = _synced_session(rows=[row])
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        loan, = session.loans(account)
        assert loan.raw == {} and loan.ebook_url is None
        assert loan.medium == "digital"
        assert session.capabilities.digital_download
        assert session.capabilities.opening_loan_auto_acquisition
    finally:
        session.close()


def test_transient_acsm_403_keeps_cas_session_for_redownload(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS
    import biblioaccess_acsm_delivery

    row = NS(
        product_ref="10001", book_id="20002", title="SYNTHETIC-BOOK",
        due_at_local="08/11/2026 12:30:00", acsm_offer_present=True,
        acsm_url="https://entrepot2r.numilog.com/fulfillment/URLLink.acsm"
                 "?token=PRIVATE-SYNTHETIC-RETRY",
    )
    session, http, calls = _synced_session(rows=[row])
    attempts = []
    def stage(url, folder):
        attempts.append(url)
        if len(attempts) == 1:
            raise biblioaccess_acsm_delivery.ACSMDeliveryError(
                "biblioaccess_acsm_denied")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "fresh.acsm"
        path.write_bytes(b"SYNTHETIC")
        return path
    monkeypatch.setattr(biblioaccess_acsm_delivery, "stage_loan_acsm", stage)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        loan, = session.loans(account)
        with pytest.raises(mod.ProviderCapabilityError, match="acsm_stage_unavailable"):
            session.download_digital(loan, account, tmp_path)
        assert session.connected and not http.closed
        path, used_url = session.download_digital(loan, account, tmp_path)
        assert path.exists() and used_url == ""
        assert calls.count("post") == 1
        assert len(attempts) == 2
    finally:
        session.close()


def test_myloans_exact_row_image_is_display_only_not_a_new_delivery_right():
    """#6168: one authenticated loan observation, one independent cover."""
    from types import SimpleNamespace as NS
    from cifereca.plugin_api import read_loan_inventory

    url = "https://www.biblioaccess.com/1409/Covers/synthetic-cover.png"
    synthetic = NS(
        product_ref="10001", book_id="20002",
        title="SYNTHETIC-BOOK", due_at_local="08/11/2026 12:30:00",
        acsm_offer_present=False, thumbnail_url=url,
    )
    session, _client, calls = _synced_session(rows=[synthetic])
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        inventory = read_loan_inventory(session, account)
        assert inventory.status == "success"
        loan, = inventory.loans
        assert loan.thumbnail_url == url
        assert loan.identity_id == "identity-a"
        assert loan.source_provider == mod.PROVIDER_ID
        assert loan.source_credential == "cred-a"
        assert loan.source_account_id == "primary"
        assert loan.ebook_url is None
        assert loan.raw == {}
        assert loan.can_return is False and loan.renewable is False
        assert calls.count("live_loans") == 1
        # A descriptive image never authorizes download or return.
        assert not loan.raw.get("acsm_offer_present")
    finally:
        session.close()


def test_older_myloans_rows_without_image_remain_accepted():
    """#6168: historical fake/provider rows without the optional field."""
    from cifereca.plugin_api import read_loan_inventory

    session, _client, _calls = _synced_session()
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        inventory = read_loan_inventory(session, account)
        assert inventory.status == "success"
        assert inventory.loans[0].thumbnail_url is None
    finally:
        session.close()


def _canonical_row(*, offer=True, book="20002"):
    from types import SimpleNamespace as NS
    return NS(product_ref="10001", book_id=book, title="SYNTHETIC",
              due_at_local="08/11/2026 12:30:00", acsm_offer_present=offer,
              acsm_url=("https://entrepot2r.numilog.com/fulfillment/URLLink.acsm"
                        "?code=PRIVATE-SYNTHETIC-OFFER") if offer else None)


def test_canonical_biblioaccess_observation_and_guarded_delivery(monkeypatch, tmp_path):
    from cifereca.plugin_api import DeliveryCandidate
    import biblioaccess_acsm_delivery

    row = _canonical_row()
    session, _, calls = _synced_session(rows=[row])
    staged = []
    def stage(url, folder, *, admission_current):
        assert admission_current() is True
        assert url == row.acsm_url
        path = folder / "staged.acsm"
        path.write_bytes(b"SYNTHETIC")
        staged.append(path)
        return path
    monkeypatch.setattr(biblioaccess_acsm_delivery, "stage_loan_acsm", stage)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        snapshot = session.downloadable_resource_snapshot(account)
        observed, = snapshot.resources
        assert snapshot.status == "success"
        assert snapshot.coverage == "complete"
        assert snapshot.pagination_complete is True
        assert not snapshot.authorizes_negative_reconciliation
        assert observed.source.scope.identity_id == "identity-a"
        assert observed.source.edition_id == "20002"
        assert observed.source.resource_id == "biblioaccess:1409:10001"
        assert observed.capability.downloadable
        assert observed.right is None
        assert not snapshot.authorizes_acquisition
        assert "PRIVATE-SYNTHETIC-OFFER" not in repr(snapshot)
        args = dict(edition_id=observed.source.edition_id,
                    resource_id=observed.source.resource_id, kind="loan",
                    branch="biblioaccess", explicit_user_action=True)
        selected = session.downloadable_selected_offer_snapshot(account, **args)
        assert selected.status == selected.coverage == "partial"
        assert selected.resources[0].capability == observed.capability
        assert not staged
        assert calls.count("live_loans") == 2
        result = session.downloadable_selected_delivery_candidate_guarded(
            account, **args, selected_offer_id=observed.capability.offer_id,
            target_dir=tmp_path, admission_current=lambda: True,
        )
        assert type(result) is DeliveryCandidate
        assert result.source == observed.source
        assert result.selected_offer_id == observed.capability.offer_id
        assert result.path == staged[0] and result.provider_hint == ""
        assert result.authorizes_publication is False
        assert calls.count("live_loans") == 3
    finally:
        session.close()


@pytest.mark.parametrize("attack", ["revoked", "wrong_offer", "wrong_edition",
                                   "rebound", "withdrawn", "duplicate",
                                   "revoked_during_myloans"])
def test_canonical_biblioaccess_never_gets_unadmitted_offer(
    monkeypatch, tmp_path, attack,
):
    import biblioaccess_acsm_delivery

    rows = [_canonical_row()]
    session, client, calls = _synced_session(rows=rows)
    monkeypatch.setattr(biblioaccess_acsm_delivery, "stage_loan_acsm",
                        lambda *a, **kw: pytest.fail("unadmitted signed GET"))
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        row, = session.downloadable_resource_snapshot(account).resources
        args = dict(edition_id=row.source.edition_id,
                    resource_id=row.source.resource_id, kind="loan",
                    branch="biblioaccess", explicit_user_action=True,
                    selected_offer_id=row.capability.offer_id,
                    target_dir=tmp_path)
        live = [True]
        if attack == "revoked":
            live[0] = False
        elif attack == "wrong_offer":
            args["selected_offer_id"] = "wrong"
        elif attack == "wrong_edition":
            args["edition_id"] = "99999"
        elif attack == "rebound":
            account.identity_id = "identity-b"
        elif attack == "withdrawn":
            rows[:] = [_canonical_row(offer=False)]
        elif attack == "duplicate":
            rows.append(_canonical_row(book="99999"))
            assert session.downloadable_resource_snapshot(account).resources == ()
        else:
            original = client.read_authenticated_loans
            def read_then_revoke():
                value = original()
                live[0] = False
                return value
            monkeypatch.setattr(client, "read_authenticated_loans", read_then_revoke)
        before = calls.count("live_loans")
        with pytest.raises(mod.ProviderCapabilityError):
            session.downloadable_selected_delivery_candidate_guarded(
                account, **args, admission_current=lambda: live[0])
        expected = 0 if attack in {"revoked", "wrong_offer", "wrong_edition", "rebound"} else 1
        assert calls.count("live_loans") - before == expected
        assert list(tmp_path.iterdir()) == []
    finally:
        session.close()


def test_canonical_biblioaccess_loan_without_offer_is_observable_not_downloadable():
    session, _, _ = _synced_session(rows=[_canonical_row(offer=False)])
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        row, = session.downloadable_resource_snapshot(account).resources
        assert row.capability.state == "unknown"
        assert row.capability.offer_id == ""
        with pytest.raises(mod.ProviderCapabilityError, match="offer_unavailable"):
            session.downloadable_selected_offer_snapshot(
                account, edition_id=row.source.edition_id,
                resource_id=row.source.resource_id, kind="loan",
                branch="biblioaccess", explicit_user_action=True)
    finally:
        session.close()


def test_3104_myloans_parsed_cover_reaches_exact_core_decision():
    """Offline parser -> actual session inventory -> Core N1; no GTK or terrain."""
    import sys

    from cifereca.core.book_cover_diagnostics import diagnose_exact_loan_cover
    from cifereca.plugin_api import read_loan_inventory

    root = MODULE.parent
    for name in ("biblioaccess_observations", "biblioaccess_delivery_url",
                 "biblioaccess_loans_page"):
        if name not in sys.modules:
            loader = importlib.util.spec_from_file_location(name, root / (name + ".py"))
            module = importlib.util.module_from_spec(loader)
            sys.modules[name] = module
            loader.loader.exec_module(module)
    from biblioaccess_loans_page import inspect_myloans_html

    def row(product, book, image):
        return (
            f'<div class="JSProductRow-{product}">'
            f'<a href="/1409/Catalog/Book/{book}/notice">'
            f'<img src="{image}"></a>'
            '<p class="titleLoans">SYNTHETIC-SAME-TITLE</p>'
            '<span class="jsDateEnd">08/11/2026 12:30:00</span></div>'
        )

    url = "https://www.biblioaccess.com/1409/Covers/first.png"
    parsed = inspect_myloans_html(
        '<form id="logoutForm" method="post" action="/1409/Account/LogOff"></form>'
        + row("10001", "20002", "/1409/Covers/first.png")
        + row("10002", "20003", "/1409/Covers/second.png?token=PRIVATE")
    )
    assert parsed.page_loan_row_count == 2
    assert parsed.page_loan_row_partial_count == 0
    assert parsed.logout_form_observed
    session, _client, calls = _synced_session(rows=parsed._loan_rows)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        inventory = read_loan_inventory(session, account)
        assert inventory.status == "success"
        first, second = sorted(inventory.loans, key=lambda loan: loan.record_id)
        assert first.title == second.title == "SYNTHETIC-SAME-TITLE"
        assert (first.record_id, second.record_id) == ("20002", "20003")
        assert (first.thumbnail_url, second.thumbnail_url) == (url, None)
        for loan in (first, second):
            assert loan.identity_id == "identity-a"
            assert loan.source_provider == mod.PROVIDER_ID
            assert loan.source_credential == "cred-a"
            assert loan.source_account_id == "primary"
            assert loan.raw == {} and loan.ebook_url is None
            assert not loan.can_return and not loan.renewable
        # An unlinked Library image of the other edition cannot rescue a
        # missing loan image, even when the titles are identical.
        library_row = {
            "identity_id": "identity-a",
            "provider_id": mod.PROVIDER_ID,
            "item_id": first.record_id,
            "title": first.title,
            "thumbnail_url": url,
            "metadata": {"cover_resolution": {
                "status": "selected", "tier": "catalog", "url": url,
            }},
        }
        selected, report_a = diagnose_exact_loan_cover(
            first, (library_row,), revision=1, snapshot_complete=True,
        )
        missing, report_b = diagnose_exact_loan_cover(
            second, (library_row,), revision=1, snapshot_complete=True,
        )
        assert selected.status == "selected" and selected.uri == url
        assert report_a.reason == "supplier_catalogue_only"
        assert missing.status == "missing" and missing.uri == ""
        assert report_b.reason == "no_admissible_evidence"
        assert selected.scope != missing.scope
        for loan in (first, second):
            pending, report = diagnose_exact_loan_cover(
                loan, (), revision=2, snapshot_complete=False,
            )
            assert pending.status == "pending" and pending.uri == ""
            assert report.reason == "partial_snapshot"
            assert not report.exact_loan_proof_selected
        assert calls.count("post") == calls.count("live_loans") == 1
        assert "PRIVATE" not in repr(inventory)
    finally:
        session.close()


def test_2433_myloans_shared_projection_uses_original_observation_and_fresh_offer():
    from cifereca.plugin_api import read_loan_inventory
    session, _, calls = _synced_session(rows=[_canonical_row()])
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        assert type(session).__dict__["explicit_loan_inventory_projection_v1"] is True
        generation = session._loan_inventory_mutation_token
        inventory = read_loan_inventory(session, account)
        assert session._loan_inventory_mutation_token is generation
        assert inventory.status == "success" and inventory.observed_at
        shared = session.downloadable_resource_snapshot_from_loan_inventory(
            account, loan_inventory=inventory,
        )
        assert shared.status == "success"
        assert shared.coverage == "complete"
        assert shared.pagination_complete is True
        assert not shared.authorizes_negative_reconciliation
        assert shared.observed_at == inventory.observed_at
        resource, = shared.resources
        assert resource.observed_at == inventory.observed_at
        assert resource.capability.downloadable
        assert calls.count("live_loans") == 1
        with pytest.raises(mod.ProviderCapabilityError, match="same_cycle_inventory_unverified"):
            session.downloadable_resource_snapshot_from_loan_inventory(
                account, loan_inventory=inventory,
            )
        assert calls.count("live_loans") == 1
        fresh = session.downloadable_selected_offer_snapshot(
            account, edition_id=resource.source.edition_id,
            resource_id=resource.source.resource_id, kind="loan",
            branch="biblioaccess", explicit_user_action=True,
        )
        assert fresh.resources[0].source == resource.source
        assert fresh.resources[0].capability == resource.capability
        assert calls.count("live_loans") == 2 and calls.count("post") == 1
        assert session._loan_inventory_mutation_token is generation
    finally:
        session.close()
    assert session._loan_inventory_mutation_token is not generation


@pytest.mark.parametrize("attack", ["row", "offer", "timestamp", "new_read", "same_clock", "client", "ttl", "partial", "generation"])
def test_2433_myloans_shared_projection_rejects_stale_or_altered_proof(monkeypatch, attack):
    from dataclasses import replace
    from cifereca.plugin_api import read_loan_inventory
    session, client, calls = _synced_session(
        rows=[_canonical_row()], pagination=attack == "partial",
    )
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        inventory = read_loan_inventory(session, account)
        if attack == "row":
            inventory.loans[0].record_id = "99999"
        elif attack == "offer":
            inventory.loans[0].raw.clear()
        elif attack == "timestamp":
            inventory = replace(inventory, observed_at="2026-01-01T00:00:00+00:00")
        elif attack == "new_read":
            session.downloadable_resource_snapshot(account)
        elif attack == "same_clock":
            from datetime import datetime
            stamp = datetime.fromisoformat(inventory.observed_at)

            class Frozen(datetime):
                @classmethod
                def now(cls, tz=None):
                    return stamp

            monkeypatch.setattr(mod, "datetime", Frozen)
            newer = session.loan_inventory_snapshot(account)
            assert newer.observed_at == inventory.observed_at
        elif attack == "client":
            from types import SimpleNamespace
            session._http = SimpleNamespace(close=lambda: None)
        elif attack == "generation":
            session._loan_inventory_mutation_token = object()
        elif attack == "ttl":
            expired_at = session._last_typed_loan_marker[5] + 61
            monkeypatch.setattr(mod, "monotonic", lambda: expired_at)
        before = calls.count("live_loans")
        with pytest.raises(mod.ProviderCapabilityError, match="same_cycle_inventory_unverified"):
            session.downloadable_resource_snapshot_from_loan_inventory(
                account, loan_inventory=inventory,
            )
        assert calls.count("live_loans") == before
        assert session._last_typed_loan_marker is None
    finally:
        session._http = client
        session.close()


@pytest.mark.parametrize("count", [0, 1, 5])
def test_8540_myloans_complete_projection_with_unknown_offers(count):
    from cifereca.plugin_api import read_loan_inventory
    from cifereca.core.sync_coordination import _complete_digital_loan_scope

    rows = [_canonical_row(offer=False) for _ in range(count)]
    for i, row in enumerate(rows):
        row.product_ref = str(10001 + i)
        row.book_id = str(20002 + i)
    session, _, calls = _synced_session(rows=rows)
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        inventory = read_loan_inventory(session, account)
        shared = session.downloadable_resource_snapshot_from_loan_inventory(
            account, loan_inventory=inventory,
        )
        assert calls.count("live_loans") == 1
        assert inventory.branch_claims_complete("biblioaccess", "digital")
        assert shared.status == "success" and shared.coverage == "complete"
        assert shared.pagination_complete is True
        assert shared.snapshot_ref == "biblioaccess.myloans.authenticated"
        assert len(shared.resources) == count
        assert all(not row.capability.downloadable and row.right is None
                   for row in shared.resources)
        assert not shared.authorizes_acquisition
        assert not shared.authorizes_negative_reconciliation
        assert _complete_digital_loan_scope(account, inventory, session) is None
        fresh = session.downloadable_resource_snapshot(account)
        assert fresh.status == shared.status and fresh.coverage == shared.coverage
        assert tuple(row.source for row in fresh.resources) == tuple(
            row.source for row in shared.resources)
        assert calls.count("live_loans") == 2 and calls.count("post") == 1
    finally:
        session.close()


@pytest.mark.parametrize("case", ["pagination", "rejected", "invalid_id", "duplicate"])
def test_8540_myloans_incomplete_projection_never_promoted(case):
    rows = [_canonical_row()]
    if case == "invalid_id":
        rows[0].book_id = "invalid"
    elif case == "duplicate":
        rows.append(_canonical_row(book="20003"))
    session, _, calls = _synced_session(
        rows=rows, pagination=case == "pagination",
        partial_rows=int(case == "rejected"),
    )
    try:
        account, = session.connect()
        account.identity_id = "identity-a"
        snap = session.downloadable_resource_snapshot(account)
        assert snap.status == snap.coverage == "partial"
        assert snap.pagination_complete is False
        assert len(snap.resources) == (0 if case in ("invalid_id", "duplicate") else 1)
        assert not snap.authorizes_negative_reconciliation
        assert not snap.authorizes_acquisition
        assert calls.count("live_loans") == 1
    finally:
        session.close()
