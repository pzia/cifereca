"""#8477: a failed account registration must not publish a live session."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
import logging

import pytest

from cifereca.core import provider_sessions
from tests.test_core_p0_1143_provider_connect_privacy import _rig, SECRET


@pytest.mark.parametrize("failure_phase", ["connection", "account"])
def test_failed_registration_isolates_source_and_keeps_other_connection(failure_phase):
    state, failed, plugin = _rig(succeeds=True)
    first, = state.config.provider_accounts(enabled_only=True)
    second = {**first, "id": "second-credential", "identity_id": "identity-two"}
    state.config.provider_accounts = lambda **kw: [first, second]
    account = NS(provider_id="provider.test", credential_id=second["id"],
                 unique_id="second-account", identity_id=second["identity_id"],
                 display_name="Second", is_primary=True, barcode="")
    healthy = NS(connected=False, close=Mock())
    def connect_healthy():
        healthy.connected = True
        return [account]
    healthy.connect = Mock(side_effect=connect_healthy)
    plugin.create_session.side_effect = [failed, healthy]
    failed_key = state._session_key("provider.test", SECRET)
    healthy_key = state._session_key("provider.test", second["id"])
    observed = []

    def put_connection(row):
        key = state._session_key(row["provider_id"], row["credential_id"])
        observed.append(("connection", key, key in state._sessions))
        if key == failed_key and failure_phase == "connection":
            raise ValueError("synthetic connection registration failure")
        return 1 if key == failed_key else 2

    def put_account(row):
        key = state._session_key(row["provider_id"], row["credential_id"])
        observed.append(("account", key, key in state._sessions))
        if key == failed_key and failure_phase == "account":
            raise ValueError("synthetic borrower registration failure")

    state.storage.provider_connection_put = put_connection
    state.storage.provider_account_put = put_account
    result = provider_sessions.connect_configured(
        state, logger=logging.getLogger("cifereca"),
    )
    assert observed
    assert all(not published for _, _, published in observed)
    assert failed.connect.call_count == healthy.connect.call_count == 1
    failed.close.assert_called_once()
    healthy.close.assert_not_called()
    assert state._sessions == {healthy_key: healthy}
    assert result["connected"] == [healthy_key]
    assert set(result["errors"]) == {failed_key}
    assert result["accounts"] == [account]
    assert state.current_account is state.primary is account
    assert state._active_session_key == healthy_key
