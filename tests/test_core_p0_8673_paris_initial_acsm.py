"""#8673: real Paris loan normalization and first-ACSM staging, offline.

No live provider, ADEPT runtime, credentials, or borrow operation.
"""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
PARIS = ROOT / "src/plugins/provider-paris"
if str(PARIS) not in sys.path:
    sys.path.insert(0, str(PARIS))

from cifereca import acsm_cache
from cifereca.models import Account
from cifereca.plugin_api import ProviderConfigurationError
from cifereca_paris import ParisProviderSession
from cifereca_paris_normalize import normalize_loan
from tests.test_core_p0_3171_atomic_publication_v14 import new_source
from tests.test_core_p0_3121_initial_acsm_receipt import TOKEN


class DiagnosticSink:
    def add(self, *args, **kwargs):
        pass


class InventoryClient:
    def __init__(self):
        self.calls = []
        self.mode = "exact"
        self.raw = {
            "Id": "right-1", "RecordId": "edition-1",
            "Title": "Synthetic", "WhenBack": "/Date(4070908800000)/",
        }

    def loans(self, branch, borrower):
        self.calls.append((branch, borrower))
        if branch != "DILICOM":
            return []
        if self.mode == "unavailable":
            raise RuntimeError("synthetic outage")
        if self.mode == "absent":
            return []
        row = normalize_loan(dict(self.raw), branch)
        if self.mode == "foreign_identity":
            row.identity_id = "foreign-identity"
        if self.mode == "foreign_edition":
            row.record_id = "edition-2"
        if self.mode == "duplicate":
            return [row, replace(row)]
        return [row]

    def close(self):
        pass


def session_for(credential, identity):
    session = ParisProviderSession(
        credential_id=credential, label="Synthetic Paris",
        credentials={}, options={}, config={}, diagnostics=DiagnosticSink(),
    )
    session.client.close()
    session.client = InventoryClient()
    session._enrich_digital_loan_metadata = lambda _row: None
    session.connected = True
    account = Account(provider_id="paris", credential_id=credential,
                      unique_id="", identity_id=identity, is_primary=True)
    linked = replace(account, unique_id="linked-7",
                     identity_id=identity + "-linked", is_primary=False)
    session._accounts = [account, linked]
    return session, account, linked


@pytest.fixture
def connections():
    a = session_for("credential-A", "identity-A")
    b = session_for("credential-B", "identity-B")
    try:
        yield a, b
    finally:
        a[0].close()
        b[0].close()


def make_receipt(tmp_path, account):
    directory = tmp_path / "private"
    directory.mkdir()
    initial = directory / "initial.acsm"
    initial.write_bytes(TOKEN)
    # The receipt is produced by a confirmed explicit borrow. Only the later
    # inventory uses the provider normalizer under test.
    loan = normalize_loan({"Id": "right-1", "RecordId": "edition-1",
                           "Title": "Synthetic", "WhenBack": "/Date(4070908800000)/"},
                          "DILICOM")
    loan = replace(loan, identity_id=account.identity_id,
                   source_provider="paris", source_credential=account.credential_id,
                   source_account_id="primary")
    key, op = "loan.borrow.v1:" + "f" * 64, "synthetic-confirmed"
    claim = {key: dict(schema=1, operation="loan.borrow", status="confirmed",
                       operation_id=op, request_accepted=True,
                       verification="positive_active_loan", verified_loan_id=loan.id)}
    assert acsm_cache.remember_initial(initial, directory, loan,
                                      account.identity_id, "primary", borrow_claim=(key, op))
    service = SimpleNamespace(storage=SimpleNamespace(loan_borrow_state=claim.get),
                              _acquisition_work_dir=lambda *args: directory)
    source, _ = new_source(account.identity_id, provider="paris",
                           credential=account.credential_id, account="",
                           branch="dilicom", edition=loan.record_id, right=loan.id,
                           kind="loan")
    attempt = tmp_path / "run-exact"
    attempt.mkdir()
    return service, source, attempt, initial, claim


@pytest.mark.parametrize("index", [0, 1])
def test_first_receipt_uses_real_paris_legacy_inventory(connections, index, tmp_path):
    session, account, _ = connections[index]
    other = connections[1 - index][0]
    service, source, attempt, initial, _ = make_receipt(tmp_path, account)
    result = acsm_cache.stage_claimed_initial_acsm(service, session, account, source,
                                                 attempt=attempt, admission_current=lambda: True)
    assert result == attempt / "first-offer.acsm"
    assert result.read_bytes() == initial.read_bytes()
    assert result.stat().st_ino != initial.stat().st_ino
    assert session.client.calls == [("DILICOM", ""), ("SYRACUSE", "")]
    assert other.client.calls == []


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("linked", [False, True])
def test_legacy_and_typed_identity_scope_agree(connections, index, linked):
    session, primary, linked_account = connections[index]
    account = linked_account if linked else primary
    row, = session.loans(account)
    assert row.identity_id == account.identity_id
    assert row.source_credential == account.credential_id
    assert row.source_account_id == (account.unique_id or "primary")
    snap = session.loan_inventory_snapshot(account)
    assert len(snap.loans) == 1
    assert snap.loans[0].identity_id == row.identity_id
    assert snap.loans[0].source_account_id == row.source_account_id


@pytest.mark.parametrize("mode", ["foreign_identity", "foreign_edition", "duplicate", "absent", "unavailable"])
def test_first_receipt_remains_fail_closed(connections, mode, tmp_path):
    session, account, _ = connections[0]
    session.client.mode = mode
    service, source, attempt, initial, _ = make_receipt(tmp_path, account)
    with pytest.raises(ValueError, match="canonical_initial_loan_unverified"):
        acsm_cache.stage_claimed_initial_acsm(service, session, account, source,
                                            attempt=attempt, admission_current=lambda: True)
    assert list(attempt.iterdir()) == []
    assert initial.read_bytes() == TOKEN


def test_contradictory_identity_not_overwritten(connections):
    session, account, _ = connections[0]
    session.client.mode = "foreign_identity"
    row, = session.loans(account)
    assert row.identity_id == "foreign-identity"


def test_replacement_account_aborts_before_second_read(connections, tmp_path):
    session, account, linked = connections[0]
    service, source, attempt, _, _ = make_receipt(tmp_path, account)
    original = session.client.loans

    def read(branch, borrower):
        rows = original(branch, borrower)
        session._accounts = [replace(account), linked]
        return rows

    session.client.loans = read
    with pytest.raises(ProviderConfigurationError, match="account_scope_mismatch"):
        acsm_cache.stage_claimed_initial_acsm(service, session, account, source,
                                            attempt=attempt, admission_current=lambda: True)
    assert session.client.calls == [("DILICOM", "")]
    assert list(attempt.iterdir()) == []


def test_other_connection_is_rejected_before_inventory(connections, tmp_path):
    session, account, _ = connections[0]
    other = connections[1][0]
    service, source, attempt, _, _ = make_receipt(tmp_path, account)
    with pytest.raises(ProviderConfigurationError, match="account_scope_mismatch"):
        acsm_cache.stage_claimed_initial_acsm(service, other, account, source,
                                            attempt=attempt, admission_current=lambda: True)
    assert session.client.calls == other.client.calls == []
    assert list(attempt.iterdir()) == []


def test_linked_reader_never_consumes_primary_receipt(connections, tmp_path):
    session, account, linked = connections[0]
    service, _, attempt, _, _ = make_receipt(tmp_path, account)
    source, _ = new_source(linked.identity_id, provider="paris",
                           credential=linked.credential_id, account=linked.unique_id,
                           branch="dilicom", edition="edition-1", right="right-1",
                           kind="loan")
    assert acsm_cache.stage_claimed_initial_acsm(
        service, session, linked, source, attempt=attempt,
        admission_current=lambda: True,
    ) is None
    assert session.client.calls == []
    assert list(attempt.iterdir()) == []


def test_revoked_after_inventory_does_not_stage_receipt(connections, tmp_path):
    session, account, _ = connections[0]
    service, source, attempt, _, _ = make_receipt(tmp_path, account)
    with pytest.raises(ValueError, match="canonical_initial_loan_unverified"):
        acsm_cache.stage_claimed_initial_acsm(
            service, session, account, source, attempt=attempt,
            admission_current=lambda: not session.client.calls,
        )
    assert session.client.calls == [("DILICOM", ""), ("SYRACUSE", "")]
    assert list(attempt.iterdir()) == []
