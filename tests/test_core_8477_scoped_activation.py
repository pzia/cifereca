"""#8477: offline full path from direct publication to scoped worker."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.config import Config
from cifereca.diagnostics import Diagnostics
from cifereca.models import Account, Loan
from cifereca.providers.base import (
    CredentialField, ProviderCapabilities, ProviderDescriptor, ProviderPlugin,
    ProviderSession,
)
from cifereca.services import LibraryService
from cifereca.storage import Storage


class Session(ProviderSession):
    def __init__(self, *, owner, events, hook, **kwargs):
        super().__init__(**kwargs)
        self.owner, self.events, self.hook = owner, events, hook
        self.closes = 0

    def connect(self):
        self.events.append(("connect", self.provider_id, self.credential_id))
        if self.hook:
            self.hook()
        self.connected = True
        self._accounts = [Account(
            unique_id="borrower-" + self.credential_id,
            display_name="Reader", provider_id=self.provider_id,
            credential_id=self.credential_id, identity_id=self.owner,
        )]
        return self.accounts

    def close(self):
        self.closes += 1
        self.connected = False
        self.events.append(("close", self.provider_id, self.credential_id))


class Adapter(ProviderPlugin):
    def __init__(self, provider, events, *, interactive=False, hook=None):
        self.descriptor = ProviderDescriptor(
            id=provider, display_name=provider, description="offline",
            state="ready", credential_fields=(CredentialField("secret", "Secret"),),
            capabilities=ProviderCapabilities(loans=True),
            interactive_authentication=interactive,
        )
        self.events, self.hook, self.created = events, hook, []

    def create_session(self, *, credential_id, label, credentials, options,
                       config, storage, diagnostics):
        self.events.append(("create", self.descriptor.id, credential_id))
        owner = next(row["identity_id"] for row in config.provider_accounts(enabled_only=True)
                     if row["provider"] == self.descriptor.id and row["id"] == credential_id)
        session = Session(descriptor=self.descriptor, credential_id=credential_id,
                          label=label, credentials=credentials, options=options,
                          owner=owner, events=self.events, hook=self.hook)
        self.created.append(session)
        return session


class Manager:
    def __init__(self, *adapters):
        self.adapters = {adapter.descriptor.id: adapter for adapter in adapters}
        self.callbacks = []

    def candidates(self, category):
        return [self.status(pid) for pid in sorted(self.adapters)] if category == "provider.library" else []

    def service(self, key):
        return self.adapters.get(key)

    def status(self, key):
        return NS(descriptor=NS(id=key, instantiation="multiple"),
                  enabled=key in self.adapters, state="ready" if key in self.adapters else "disabled")

    def subscribe_services(self, category, callback):
        assert category == "provider.collection"
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)


def loan(provider, credential, owner):
    return Loan(id=provider, provider=provider, medium="digital", record_id=provider,
                title=provider, source_provider=provider, source_credential=credential,
                source_account_id="borrower-" + credential, identity_id=owner)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "config.json")
    cfg.set("identities", [{"id": "alice", "label": "Alice"},
                           {"id": "bob", "label": "Bob"}])
    rows = [{"id": credential, "provider": provider, "identity_id": owner,
             "enabled": True, "credentials": {"secret": "fixture"}}
            for provider, credential, owner in (
                ("fixture-a", "a", "alice"), ("fixture-b", "b", "bob"),
                ("fixture-c", "c", "bob"), ("fixture-missing", "m", "alice"),
            )]
    cfg.set("providers.accounts", rows)
    service = LibraryService(cfg, Storage(tmp_path / "library.sqlite3"), Diagnostics())
    events = []
    a, b = Adapter("fixture-a", events), Adapter("fixture-b", events)
    manager = Manager(a, b)
    global_read = Mock(return_value=[])
    monkeypatch.setattr(service, "refresh_identity_loans", global_read)
    scoped_read = Mock(side_effect=lambda account, **kw: [
        loan(account.provider_id, account.credential_id, account.identity_id),
    ])
    monkeypatch.setattr(service, "_loans_for_account", scoped_read)
    try:
        service.attach_plugin_manager(manager)
        service.connect_configured()
        service.select_identity("bob")
        assert service.current_account.provider_id == "fixture-b"
        service.last_loans = [loan("fixture-b", "b", "bob")]
        service.last_history = [NS(source_provider="fixture-b")]
        service.last_bookings = [NS(source_provider="fixture-b")]
        global_read.reset_mock()
        events.clear()
        yield service, manager, events, a, b, global_read, scoped_read
    finally:
        service.close()


def activate(service):
    return service.connect_configured_with_caller(caller_category="plugin_activation")


def test_replacement_does_not_reconnect_or_read_other_profile(rig):
    service, manager, events, a, b, global_read, scoped_read = rig
    original_b = b.created[0]
    old_a = a.created[0]
    selected = service.current_account
    before_loans = list(service.last_loans)
    replacement = Adapter("fixture-a", events)
    manager.adapters["fixture-a"] = replacement
    service.attach_plugin_manager(manager)
    # Revocation and detachment happen before any worker/network action.
    assert "fixture-a::a" not in service._sessions
    assert old_a.closes == 0
    assert events == []
    result = activate(service)
    assert events == [("close", "fixture-a", "a"), ("create", "fixture-a", "a"),
                      ("connect", "fixture-a", "a")]
    assert service._sessions["fixture-a::a"] is replacement.created[0]
    assert service._sessions["fixture-b::b"] is original_b
    assert original_b.connected and original_b.closes == 0
    assert service.current_account is selected and service.current_identity.identity_id == "bob"
    assert service.last_loans == before_loans
    assert len(service.last_history) == len(service.last_bookings) == 1
    assert "fixture-missing::m" in result["errors"]
    global_read.assert_not_called()
    scoped_read.assert_not_called()
    events.clear()
    activate(service)
    assert events == []


def test_addition_coalesces_to_latest_publication_and_reads_only_new_borrower(rig):
    service, manager, events, _, b, global_read, scoped_read = rig
    first = Adapter("fixture-c", events)
    last = Adapter("fixture-c", events)
    manager.adapters["fixture-c"] = first
    service.attach_plugin_manager(manager)
    manager.adapters["fixture-c"] = last
    service.attach_plugin_manager(manager)
    result = activate(service)
    assert first.created == []
    assert events == [("create", "fixture-c", "c"), ("connect", "fixture-c", "c")]
    assert service._sessions["fixture-b::b"] is b.created[0]
    assert service.current_account.provider_id == "fixture-b"
    scoped_read.assert_called_once()
    account = scoped_read.call_args.args[0]
    assert (account.identity_id, account.provider_id, account.credential_id) == ("bob", "fixture-c", "c")
    assert scoped_read.call_args.kwargs["force"] is True
    assert {row.source_provider for row in service.last_loans} == {"fixture-b", "fixture-c"}
    assert "fixture-c::c" not in result["errors"] and "fixture-missing::m" in result["errors"]
    global_read.assert_not_called()


def test_removal_never_authenticates_retired_adapter_and_preserves_selection(rig):
    service, manager, events, a, b, global_read, scoped_read = rig
    del manager.adapters["fixture-a"]
    service.attach_plugin_manager(manager)
    assert service.registry.maybe_get("fixture-a") is None
    activate(service)
    assert events == [("close", "fixture-a", "a")]
    assert service._sessions["fixture-b::b"] is b.created[0]
    assert service.current_identity.identity_id == "bob"
    assert service.current_account.provider_id == "fixture-b"
    assert a.created[0].closes == 1
    global_read.assert_not_called()
    scoped_read.assert_not_called()
    events.clear()
    # The explicit full refresh still works, but cannot reuse a retired plugin.
    service.connect_configured_with_caller(caller_category="explicit_refresh")
    assert not any(event[1] == "fixture-a" for event in events)
    assert any(event[:2] == ("connect", "fixture-b") for event in events)
    global_read.assert_called_once()


def test_interactive_source_without_opt_in_is_not_authenticated(rig):
    service, manager, events, _, b, global_read, scoped_read = rig
    interactive = Adapter("fixture-c", events, interactive=True)
    manager.adapters["fixture-c"] = interactive
    service.attach_plugin_manager(manager)
    activate(service)
    assert events == [] and interactive.created == []
    assert service._sessions["fixture-b::b"] is b.created[0]
    global_read.assert_not_called()
    scoped_read.assert_not_called()


def test_new_publication_during_connect_rejects_stale_session_and_retries_latest(rig):
    service, manager, events, _, b, global_read, scoped_read = rig
    latest = Adapter("fixture-c", events)

    def replace_during_connect():
        manager.adapters["fixture-c"] = latest
        service.attach_plugin_manager(manager)

    stale = Adapter("fixture-c", events, hook=replace_during_connect)
    manager.adapters["fixture-c"] = stale
    service.attach_plugin_manager(manager)
    result = activate(service)
    assert result["inventory_partial"] is True
    assert stale.created[0].closes == 1
    assert "fixture-c::c" not in service._sessions
    assert all(row.provider_id != "fixture-c" for row in service.accounts)
    assert service._sessions["fixture-b::b"] is b.created[0]
    result = activate(service)
    assert result["inventory_partial"] is False
    assert service._sessions["fixture-c::c"] is latest.created[0]
    assert service._sessions["fixture-b::b"] is b.created[0]
    global_read.assert_not_called()
    scoped_read.assert_called_once()


@pytest.mark.parametrize("when", ["during_connect", "after_publish"])
def test_full_refresh_cannot_republish_a_retired_direct_session(rig, when):
    service, manager, events, a, b, global_read, scoped_read = rig
    latest = Adapter("fixture-a", events)

    def replace():
        manager.adapters["fixture-a"] = latest
        service.attach_plugin_manager(manager)

    # In the second case A connects first, then B's connect replaces A
    # before the full sweep publishes its account roster.
    (a if when == "during_connect" else b).hook = replace
    result = service.connect_configured_with_caller(caller_category="explicit_refresh")
    stale = a.created[-1]
    healthy = b.created[-1]
    assert "fixture-a::a" not in service._sessions
    assert "fixture-a::a" not in result["connected"]
    assert all(account.provider_id != "fixture-a" for account in service.accounts)
    assert service._sessions["fixture-b::b"] is healthy
    global_read.assert_called_once()

    result = activate(service)
    assert stale.closes == 1
    assert service._sessions["fixture-a::a"] is latest.created[0]
    assert service._sessions["fixture-b::b"] is healthy
    assert healthy.closes == 0
    assert "fixture-a::a" not in result["errors"]
    assert "fixture-missing::m" in result["errors"]
    global_read.assert_called_once()
    scoped_read.assert_not_called()
