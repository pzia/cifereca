"""#2433: real La Rochelle provider + explicit Core Sync, synthetic CAS only."""
from datetime import datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

import pytest

from cifereca.core.sync_coordination import synchronize_account_source
from tests.test_sync_state_contract import _service
from tests.test_core_p0_3171_atomic_publication_v14 import register


@pytest.fixture
def cas_fixture(monkeypatch):
    # Reuse the provider's existing synthetic CAS client instead of duplicating
    # a transport contract. Load by exact path to avoid the two tests packages.
    plugin = Path(__file__).resolve().parents[1] / "src/plugins/provider-biblioaccess"
    monkeypatch.syspath_prepend(str(plugin))
    spec = spec_from_file_location(
        "_cifereca_2433_myloans_fixture", plugin / "tests/test_biblioaccess_sso.py")
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("mode,expected_reads", [
    ("normal", 1), ("partial", 2), ("scheduled", 2),
    ("revoked_after_persistence", 2),
])
def test_myloans_explicit_sync_uses_only_admitted_inventory(
    tmp_path, monkeypatch, cas_fixture, mode, expected_reads,
):
    service = _service(tmp_path)
    row = cas_fixture._canonical_row(offer=False)
    row.due_at_local = (datetime.now() + timedelta(days=30)).strftime("%d/%m/%Y %H:%M:%S")
    session, _, calls = cas_fixture._synced_session(
        rows=[row],
        pagination=mode == "partial",
    )
    try:
        account, = session.connect()
        account.identity_id = "default"
        service.accounts = [account]
        service._sessions[service._session_key(account.provider_id, account.credential_id)] = session
        register(service.storage, account.identity_id, account.provider_id,
                 account.credential_id, account=account.unique_id)
        for name in (
            "cifereca.core.sync_coordination.acquisition_lock_file",
            "cifereca.core.convergence_execution.acquisition_lock_file",
            "cifereca.core.canonical_recovery.acquisition_lock_file",
        ):
            monkeypatch.setattr(name, lambda: tmp_path / "acquisition.lock")
        if mode == "revoked_after_persistence":
            from cifereca.core import library_mutation
            original = library_mutation._persist_active_loans

            def persist(*args, **kwargs):
                result = original(*args, **kwargs)
                session._loan_inventory_mutation_token = object()
                return result

            monkeypatch.setattr(library_mutation, "_persist_active_loans", persist)
        before = calls.count("live_loans")
        placements = service.storage.placements()
        result = synchronize_account_source(
            service, account, inventory_only=mode == "scheduled")
        assert result["loans"] == 1
        assert result["canonical_rights"]["observed"] == 1
        assert calls.count("live_loans") - before == expected_reads
        assert calls.count("post") == 1
        assert service.storage.placements() == placements
    finally:
        service.close()
        if not session._closed:
            session.close()
