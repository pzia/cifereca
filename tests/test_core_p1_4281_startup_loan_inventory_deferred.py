"""P1 #4281 — startup display inventory is deferred to opening Sync.

The first GUI connection schedules an opening Sync with fresh typed reads.
Do not trigger an extra loan GET before it, and do not reuse stale rights.
Explicit reconnect, CLI and targeted connection keep the existing fresh read.
All connections are synthetic; no actual Paris/BnF network is invoked.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.core import provider_sessions
from tests.test_core_p0_1143_provider_connect_privacy import _rig, SECRET


def _covered_by_opening_sync(service, *, enabled=True):
    service.accounts_for_identity = lambda identity_id: [
        account for account in service.accounts
        if account.identity_id == identity_id
    ]
    service.sync_source_enabled = Mock(return_value=enabled)


@pytest.mark.parametrize("caller_category,read_expected", [
    ("startup/connect_configured", False),
    ("explicit_refresh", True),
    ("profile_change", True),
    ("other", True),
])
def test_startup_is_only_global_connection_that_defers_forced_loan_read(
    caller_category, read_expected,
):
    service, session, _plugin = _rig(succeeds=True)
    _covered_by_opening_sync(service)
    refreshed = [NS(id="synthetic-loan")]
    service.refresh_identity_loans = Mock(return_value=refreshed)
    # No previous snapshot may survive a reconnect, even if the worker
    # intentionally defers its inventory for the first opening Sync.
    service.last_loans = [NS(id="old-account-loan")]
    result = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category=caller_category,
    )
    assert result["connected"] == ["provider.test:" + SECRET]
    assert session.connect.call_count == 1
    assert len(result["accounts"]) == 1
    if read_expected:
        service.refresh_identity_loans.assert_called_once_with(
            force=True, identity_id="identity-private",
        )
        assert result["loans"] is refreshed
    else:
        service.refresh_identity_loans.assert_not_called()
        assert result["loans"] == []
        assert service.last_loans == []


def test_subsequent_explicit_reconnect_still_performs_fresh_inventory():
    service, session, _plugin = _rig(succeeds=True)
    _covered_by_opening_sync(service)
    observed = [NS(id="synthetic-fresh")]
    service.refresh_identity_loans = Mock(return_value=observed)
    first = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="startup/connect_configured",
    )
    assert first["loans"] == []
    service.refresh_identity_loans.assert_not_called()
    second = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="explicit_refresh",
    )
    assert session.connect.call_count == 2
    service.refresh_identity_loans.assert_called_once_with(
        force=True, identity_id="identity-private",
    )
    assert second["loans"] is observed
    assert service.last_loans == []  # facade fake does not publish loans


def test_targeted_connection_is_not_treated_as_gui_startup():
    service, session, _plugin = _rig(succeeds=True)
    _covered_by_opening_sync(service)
    service.refresh_identity_loans = Mock(return_value=[])
    result = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="startup/connect_configured",
        source_scope=("identity-private", "provider.test", SECRET),
    )
    assert len(result["accounts"]) == 1
    service.refresh_identity_loans.assert_called_once_with(
        force=True, identity_id="identity-private",
    )


def test_failed_connection_does_not_create_deferred_private_read():
    service, session, _plugin = _rig(succeeds=False)
    service.refresh_identity_loans = Mock(return_value=[])
    result = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="startup/connect_configured",
    )
    assert not result["connected"]
    assert result["loans"] == []
    assert service.last_loans == []
    service.refresh_identity_loans.assert_not_called()


@pytest.mark.parametrize("enabled", [False, None])
def test_connected_source_not_covered_by_opening_sync_keeps_startup_loan_refresh(
    enabled,
):
    service, _session, _plugin = _rig(succeeds=True)
    _covered_by_opening_sync(service, enabled=enabled)
    service.refresh_identity_loans = Mock(return_value=[])
    provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="startup/connect_configured",
    )
    service.refresh_identity_loans.assert_called_once_with(
        force=True, identity_id="identity-private",
    )


def test_startup_unknown_source_sync_coverage_falls_back_to_forced_read():
    service, _session, _plugin = _rig(succeeds=True)
    _covered_by_opening_sync(service)
    service.sync_source_enabled.side_effect = RuntimeError(
        "synthetic unavailable source policy"
    )
    service.refresh_identity_loans = Mock(return_value=[])
    provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="startup/connect_configured",
    )
    service.refresh_identity_loans.assert_called_once_with(
        force=True, identity_id="identity-private",
    )


@pytest.mark.parametrize("switch_back", [False, True])
def test_startup_fallback_keeps_connected_owner_after_policy_check_navigation(
    switch_back,
):
    service, _session, _plugin = _rig(succeeds=True)
    _covered_by_opening_sync(service)
    foreign = NS(
        identity_id="identity-B", provider_id="provider.test",
        credential_id="card-B", unique_id="reader-B",
    )
    reads = []

    def policy(account):
        # This exact synchronous barrier is between selection publication
        # and the fallback refresh. No thread timing or real HTTP is needed.
        assert account.identity_id == "identity-private"
        service.current_account = foreign
        service.current_identity = NS(identity_id="identity-B")
        if switch_back:
            service.current_account = account
            service.current_identity = NS(identity_id="identity-private")
        return False

    def refresh(*, force, identity_id=None):
        reads.append((force, identity_id or service.current_identity.identity_id))
        return [NS(id="synthetic-loan", identity_id=reads[-1][1])]

    service.sync_source_enabled.side_effect = policy
    service.refresh_identity_loans = Mock(side_effect=refresh)
    result = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="startup/connect_configured",
    )
    assert reads == [(True, "identity-private")]
    service.refresh_identity_loans.assert_called_once_with(
        force=True, identity_id="identity-private",
    )
    assert result["loans"][0].identity_id == "identity-private"
    assert service.current_identity.identity_id == (
        "identity-private" if switch_back else "identity-B"
    )


def test_unresolved_connected_owner_never_refreshes_selected_foreign_identity():
    service, _session, _plugin = _rig(succeeds=True)
    service.identity_by_id = lambda _identity_id: None
    service.current_identity = NS(identity_id="identity-B")
    service.refresh_identity_loans = Mock(return_value=[])
    result = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="explicit_refresh",
    )
    assert result["loans"] == []
    service.refresh_identity_loans.assert_not_called()


def test_activation_without_verified_publication_cannot_fall_back_to_global_sweep():
    service, session, plugin = _rig(succeeds=True)
    service.refresh_identity_loans = Mock(return_value=[])
    service.disconnect_configured = Mock(side_effect=AssertionError("global disconnect"))
    result = provider_sessions.connect_configured(
        service, logger=logging.getLogger("cifereca"),
        caller_category="plugin_activation",
    )
    assert result["connected"] == []
    session.connect.assert_not_called()
    plugin.create_session.assert_not_called()
    service.refresh_identity_loans.assert_not_called()
    service.disconnect_configured.assert_not_called()
