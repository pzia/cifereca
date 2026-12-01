"""#2433 startup connection: real coordinator, synthetic isolated clients."""
from __future__ import annotations

import logging
from threading import Event, get_ident
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.core import provider_sessions, startup_parallel_connect
from cifereca.models import Account
from cifereca.providers import ProviderSession
from tests.test_core_p0_1143_provider_connect_privacy import _rig


class _Session(ProviderSession):
    startup_parallel_connect_v1 = True

    def __init__(self, plugin, credential, callback):
        super().__init__(descriptor=plugin.descriptor, credential_id=credential,
                         label=credential, credentials={}, options={})
        self.client = object()
        self.callback = callback
        self.calls = 0
        self.closes = 0

    def connect(self):
        self.calls += 1
        self.callback(self)
        self._accounts = [Account(provider_id=self.provider_id,
                                  credential_id=self.credential_id,
                                  unique_id="" if self.provider_id == "paris" else self.credential_id)]
        self.connected = True
        return self.accounts

    def close(self):
        self.closes += 1
        self.connected = False


class _Plugin:
    startup_parallel_connect_v1 = True

    def __init__(self, provider, callback):
        self.descriptor = NS(id=provider, display_name=provider, state="ready",
                             credential_fields=("password",),
                             existing_primary_loan_account_alias="primary" if provider == "paris" else None)
        self.callback = callback
        self.sessions = []
        self.creation_threads = []

    def create_session(self, *, credential_id, **kwargs):
        self.creation_threads.append(get_ident())
        session = _Session(self, credential_id, self.callback)
        self.sessions.append(session)
        return session


def _pair(callbacks):
    service, _, _ = _rig()
    owner = "identity-private"
    plugins = {p: _Plugin(p, callback) for p, callback in callbacks.items()}
    rows = [{"provider": p, "id": p + "-card", "identity_id": owner,
             "enabled": True, "credentials": {"password": "synthetic"}} for p in plugins]
    service.config.provider_accounts = lambda **kwargs: list(rows)
    service.registry.all = lambda: list(plugins.values())
    service.registry.maybe_get = plugins.get
    manager = NS(service=plugins.get, status=lambda p: NS(enabled=True, state="ready"))
    service._direct_provider_manager = manager
    service._attached_direct_providers = {p: (p, plugin, "multiple") for p, plugin in plugins.items()}
    service._provider_enabled_for_identity = lambda p, i: True
    service.storage.identity_for_connection = lambda p, c: owner
    service._provider_plugin_status = lambda p: NS(descriptor=NS(instantiation="multiple"))
    service.accounts_for_identity = lambda i: list(service.accounts)
    service.sync_source_enabled = lambda a: True
    service.refresh_identity_loans = Mock(return_value=[])
    return service, plugins, rows


def _run(service, caller="startup/connect_configured"):
    return provider_sessions.connect_configured(service, logger=logging.getLogger("cifereca"),
                                                caller_category=caller)


@pytest.mark.parametrize("fail_bnf", [False, True])
def test_overlap_primary_empty_id_order_and_failure_isolation(fail_bnf):
    paris_entered, bnf_entered = Event(), Event()
    coordinator = get_ident()

    def paris(session):
        assert get_ident() != coordinator
        paris_entered.set()
        assert bnf_entered.wait(5)

    def bnf(session):
        assert get_ident() != coordinator
        bnf_entered.set()
        assert paris_entered.wait(5)
        if fail_bnf:
            raise RuntimeError("synthetic login failure")

    service, plugins, _ = _pair({"paris": paris, "bnf-pret": bnf})
    result = _run(service)
    assert paris_entered.is_set() and bnf_entered.is_set()
    assert result["connected"] == (["paris:paris-card"] if fail_bnf else
                                   ["paris:paris-card", "bnf-pret:bnf-pret-card"])
    assert result["accounts"][0].unique_id == ""
    assert service.primary is result["accounts"][0]
    assert service.storage.provider_account_put.call_args_list[0].args[0]["account_id"] == ""
    assert service.storage.provider_account_put.call_count == (1 if fail_bnf else 2)
    assert all(p.creation_threads == [coordinator] and p.sessions[0].calls == 1
               for p in plugins.values())
    assert plugins["bnf-pret"].sessions[0].closes == int(fail_bnf)
    service.refresh_identity_loans.assert_not_called()


@pytest.mark.parametrize("invalidate", ["config", "plugin", "epoch"])
def test_revocation_during_connect_closes_unpublished_session(invalidate):
    paris_entered, release = Event(), Event()
    holder = {}

    def paris(session):
        paris_entered.set()
        assert release.wait(5)

    def bnf(session):
        assert paris_entered.wait(5)
        service, _, rows = holder["rig"]
        if invalidate == "config":
            rows[0]["enabled"] = False
        elif invalidate == "plugin":
            service._attached_direct_providers.pop("paris")
        else:
            service._source_context_epoch += 1
        release.set()

    service, plugins, rows = holder["rig"] = _pair({"paris": paris, "bnf-pret": bnf})
    result = _run(service)
    assert "paris:paris-card" not in result["connected"]
    assert plugins["paris"].sessions[0].closes == 1
    assert plugins["paris"].sessions[0].calls == 1
    assert all(c.args[0]["provider_id"] != "paris"
               for c in service.storage.provider_account_put.call_args_list)


@pytest.mark.parametrize("caller", ["explicit_refresh", "profile_change", "other"])
def test_non_startup_is_serial(caller):
    coordinator = get_ident()
    seen = []

    def callback(session):
        assert get_ident() == coordinator
        seen.append(session.provider_id)

    service, _, _ = _pair({"paris": callback, "bnf-pret": callback})
    assert _run(service, caller)["errors"] == {}
    assert seen == ["paris", "bnf-pret"]
    service.refresh_identity_loans.assert_called_once()


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (0, 2, 1)])
def test_multiple_exact_credentials_keep_same_provider_serial(order):
    coordinator = get_ident()
    paris_entered, bnf_entered = Event(), Event()
    paris_finished, bnf_finished = Event(), Event()

    def paris(session):
        if session.credential_id == "paris-other-card":
            assert get_ident() == coordinator
            assert paris_finished.is_set() and bnf_finished.is_set()
        else:
            assert get_ident() != coordinator
            paris_entered.set()
            assert bnf_entered.wait(5)
            paris_finished.set()

    def bnf(session):
        assert get_ident() != coordinator
        bnf_entered.set()
        assert paris_entered.wait(5)
        bnf_finished.set()

    service, plugins, rows = _pair({"paris": paris, "bnf-pret": bnf})
    original = [rows[0], dict(rows[0], id="paris-other-card"), rows[1]]
    rows[:] = [original[i] for i in order]
    result = _run(service)
    assert result["errors"] == {}
    assert result["connected"] == [r["provider"] + ":" + r["id"] for r in rows]
    assert [a.credential_id for a in result["accounts"]] == [r["id"] for r in rows]
    assert service.primary is result["accounts"][0]
    assert all(s.calls == 1 for p in plugins.values() for s in p.sessions)
    assert len({id(s.client) for p in plugins.values() for s in p.sessions}) == 3
    assert service.storage.provider_account_put.call_count == 3
    service.refresh_identity_loans.assert_not_called()


@pytest.mark.parametrize("invalid", ["duplicate", "legacy", "owner"])
def test_ambiguous_sibling_preserves_serial_fallback(invalid):
    service, _, rows = _pair({"paris": None, "bnf-pret": None})
    sibling = dict(rows[0], id="paris-other-card")
    if invalid == "duplicate":
        sibling["id"] = rows[0]["id"]
    elif invalid == "legacy":
        sibling.pop("enabled")
    else:
        sibling["identity_id"] = ""
    rows.insert(1, sibling)
    assert startup_parallel_connect._candidates(service, rows) == {}


def test_reconnect_startup_with_existing_session_is_serial():
    coordinator = get_ident()
    seen = []

    def callback(session):
        assert get_ident() == coordinator
        seen.append(session.provider_id)

    service, _, _ = _pair({"paris": callback, "bnf-pret": callback})
    service._sessions["old"] = NS(close=Mock())
    assert _run(service)["errors"] == {}
    assert seen == ["paris", "bnf-pret"]
