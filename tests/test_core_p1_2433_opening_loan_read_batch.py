"""Real SQLite + kernel locks; only the network endpoint is synthetic."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from cifereca import services
from cifereca.core.local_placement_open_guard import local_reader_lease
from cifereca.locking import InterProcessLock, LockBusyError
from cifereca.models import Account, Loan
from cifereca.plugin_api.loan_inventory import LoanInventorySnapshot, LoanInventoryScope
from cifereca.providers.base import ProviderDescriptor, ProviderCapabilities, ProviderSession
from cifereca.providers import ProviderConfigurationError
from tests.test_sync_state_contract import _service
from tests.test_core_p0_8524_pilot_manifest import pilot_core


class _Reader(ProviderSession):
    def __init__(self, account, entered, release, *, mutator=False):
        super().__init__(
            descriptor=ProviderDescriptor(
                id=account.provider_id, display_name="Test source",
                description="Synthetic pure reader", state="ready",
                capabilities=ProviderCapabilities(loans=True, borrow=mutator),
            ),
            credential_id=account.credential_id, label="", credentials={}, options={},
        )
        self._accounts = [account]
        self.connected = True
        self._epoch = 1
        self.entered, self.release = entered, release
        self.calls = 0

    def connect(self):
        return self.accounts

    def close(self):
        self.connected = False

    def loan_inventory_snapshot(self, account):
        self.calls += 1
        self.entered.set()
        assert self.release.wait(10)
        loan = Loan(
            id="loan-" + account.credential_id, provider="fixture", medium="digital",
            record_id="edition", title="Test", due_at="2099-01-01T00:00:00Z",
            source_provider=account.provider_id, source_credential=account.credential_id,
            source_account_id=account.unique_id, identity_id=account.identity_id,
        )
        return LoanInventorySnapshot(
            scope=LoanInventoryScope.for_account(account), loans=(loan,), status="success",
        )


def _attach(service, index, entered, release, *, mutator=False):
    account = Account(
        provider_id="fixture-" + str(index), credential_id="card-" + str(index),
        unique_id="reader", identity_id=service.current_identity.identity_id, is_primary=True,
    )
    row = dict(identity_id=account.identity_id, provider_id=account.provider_id,
               credential_id=account.credential_id, enabled=True)
    cid = service.storage.provider_connection_put(row)
    service.storage.provider_account_put({**row, "connection_id": cid,
                                          "account_id": account.unique_id, "is_primary": True})
    session = _Reader(account, entered, release, mutator=mutator)
    service.accounts.append(account)
    service._sessions[service._session_key(account.provider_id, account.credential_id)] = session
    return account, session


@pytest.mark.parametrize("revoke", ["none", "epoch", "sqlite"])
def test_opening_two_reads_overlap_local_consumer_and_revalidate_before_commit(tmp_path, monkeypatch, revoke):
    service = _service(tmp_path)
    release, a_entered, b_entered = Event(), Event(), Event()
    path = tmp_path / "local-acquisition.lock"
    monkeypatch.setattr(services, "acquisition_lock_file", lambda: path)
    monkeypatch.setattr("cifereca.paths.acquisition_lock_file", lambda: path)
    a, sa = _attach(service, 1, a_entered, release)
    b, sb = _attach(service, 2, b_entered, release)
    commit_seen = []
    original = service._persist_active_loans

    def persist(identity, loans):
        if loans:
            with pytest.raises(LockBusyError):
                with InterProcessLock(path):
                    pytest.fail("exclusive writer was not held during commit")
            commit_seen.extend(row.id for row in loans)
        return original(identity, loans)

    monkeypatch.setattr(service, "_persist_active_loans", persist)
    monkeypatch.setattr(service, "_reconcile_identity_adept_inventory", lambda _id: {})
    monkeypatch.setattr(service, "mirror_personal_libraries", lambda: {})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(service.opening_sync)
            try:
                assert a_entered.wait(5) and b_entered.wait(5)
                assert not future.done()
                # Real existing consumer lease, not a new reader authority.
                with local_reader_lease() as reader:
                    assert reader.consumer_current()
                    with pytest.raises(LockBusyError):
                        with InterProcessLock(path, existing_nofollow=True):
                            pytest.fail("native writer admitted during handoff")
                with pytest.raises(ProviderConfigurationError, match="déjà en cours"):
                    service.opening_sync()
                if revoke == "epoch":
                    service._source_context_epoch += 1
                elif revoke == "sqlite":
                    service.storage.metadata_set("fixture.revision", "changed")
            finally:
                release.set()
            result = future.result(timeout=20)
        assert sa.calls == sb.calls == 1
        assert result["opening_loan_read_stage"]["sources"] == 2
        if revoke == "none":
            default = next(row for row in result["identities"] if row["identity_id"] == "default")
            assert default["status"] == "partial"  # detached positive-only coverage
            assert result["opening_loan_read_stage"]["consumed"] == 2
            assert len(commit_seen) == 2
            assert len(service.storage.entitlements(state="active")) == 2
        else:
            assert result["opening_loan_read_stage"]["rejected"] == 2
            assert commit_seen == []
            assert not service.storage.entitlements(state="active")
    finally:
        release.set()
        service.close()


def test_mutation_capable_source_keeps_serialized_path(tmp_path, monkeypatch):
    service = _service(tmp_path)
    entered, release = Event(), Event()
    path = tmp_path / "local-acquisition.lock"
    monkeypatch.setattr(services, "acquisition_lock_file", lambda: path)
    _, session = _attach(service, 1, entered, release, mutator=True)
    monkeypatch.setattr(service, "_reconcile_identity_adept_inventory", lambda _id: {})
    monkeypatch.setattr(service, "mirror_personal_libraries", lambda: {})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(service.opening_sync)
            try:
                assert entered.wait(5)
                with pytest.raises(LockBusyError):
                    with InterProcessLock(path, consumer=True):
                        pytest.fail("mutation-capable source escaped the writer lease")
            finally:
                release.set()
            result = future.result(timeout=20)
        assert "opening_loan_read_stage" not in result
        assert session.calls == 1
    finally:
        release.set()
        service.close()


def test_opening_success_does_not_certify_old_unobserved_possession(tmp_path, monkeypatch):
    service = _service(tmp_path)
    try:
        # This is the zero-remote-source case, not an unsuccessful read of
        # the initial local pseudo-account without a provider session.
        service.accounts = []
        service.storage.entitlement_put({
            "identity_id": "default", "provider_id": "fixture",
            "credential_id": "retired-card", "account_id": "reader",
            "item_id": "edition", "entitlement_type": "owned", "state": "active",
        })
        monkeypatch.setattr(service, "_reconcile_identity_adept_inventory", lambda _id: {})
        monkeypatch.setattr(service, "mirror_personal_libraries", lambda: {})
        result = service.opening_sync()
        assert all(row["status"] == "success" for row in result["identities"])
        assert result["library_projection_complete"] is False
    finally:
        service.close()


def test_ephemeral_batch_closes_only_its_worker_connections(tmp_path):
    from cifereca.core.opening_loan_read_batch import OpeningLoanReadBatch
    service = _service(tmp_path)
    release = Event()
    release.set()
    _attach(service, 1, Event(), release)
    _attach(service, 2, Event(), release)
    try:
        with service.storage._lock, service.storage._connect() as main:
            before = set(service.storage._connections)
        for _ in range(3):
            batch = OpeningLoanReadBatch.prepare(service)
            assert batch is not None
            batch.read()
            assert set(service.storage._connections) == before
            batch.readmit(service)
            for account in service.accounts:
                if batch.contains(account):
                    session = service._sessions[service._session_key(account.provider_id, account.credential_id)]
                    assert batch.consume(service, account, session).loans
                    assert type(batch.observed_wall_at(account)) is int
            with service.storage._lock, service.storage._connect() as db:
                assert db is main
                assert db.execute("SELECT 1").fetchone() == (1,)
        assert set(service.storage._connections) == before
    finally:
        service.close()


def test_local_open_callback_during_detached_read_and_exclusive_commit(pilot_core, monkeypatch):
    """Actual GTK controller callback, real local Placement/lease, fake OS launcher."""
    from cifereca.gui.local_book_action_controller import add_local_book_actions
    from tests.test_core_ui_1129_local_book_actions import _environment
    core, root, source, path = pilot_core
    service = core.library
    owner = service.current_identity.identity_id
    entered, release = Event(), Event()
    committing, finish = Event(), Event()
    service.accounts = []
    _, session = _attach(service, 1, entered, release)
    placement = core.storage.placement_for_path(source)
    item = {"placement_id": placement["placement_id"], "identity_id": owner,
            "provider_id": "local", "item_id": "isolated-local-occurrence", "local": True}
    window, _, detail, actions, events, _, launched, deps = _environment(
        item=item, identities=(owner,),
    )
    window.service = service
    def launch(uri, _context):
        assert uri == source.as_uri()
        assert (path.parent / "organizer-external-reader-held").read_bytes() == b"external-reader-lifetime-unverified-v1\n"
        launched.append(uri)
    deps["Gio"].AppInfo.launch_default_for_uri = launch
    add_local_book_actions(window, detail, item, **deps)
    opening = next(button for button in actions if button._cifereca_action_id == "open-local")
    original = service._persist_active_loans
    def persist(identity, loans):
        if loans:
            committing.set()
            assert finish.wait(10)
        return original(identity, loans)
    monkeypatch.setattr(service, "_persist_active_loans", persist)
    monkeypatch.setattr(service, "_reconcile_identity_adept_inventory", lambda _id: {})
    monkeypatch.setattr(service, "mirror_personal_libraries", lambda: {})
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.opening_sync)
        try:
            assert entered.wait(5)
            opening.click()
            assert launched == [source.as_uri()]
            assert not future.done()
            release.set()
            assert committing.wait(5)
            opening.click()
            assert launched == [source.as_uri()]
            assert events[-1] == ("error", "Ouverture du livre impossible")
        finally:
            release.set()
            finish.set()
        result = future.result(timeout=20)
    opening.click()
    assert launched == [source.as_uri(), source.as_uri()]
    assert session.calls == 1
    assert result["opening_loan_read_stage"]["consumed"] == 1
