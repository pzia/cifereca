"""#2433: real typed Core lease, no network or publication authority."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from cifereca.models import Account
from cifereca.plugin_api.loan_inventory import (
    LoanInventoryScope, LoanInventorySnapshot, LoanBranchCoverage,
)
from cifereca.core import explicit_loan_inventory_capture as capture
from cifereca.core.same_cycle_loan_inventory import current_scoped_loan_inventory


@pytest.fixture
def rig():
    account = Account(identity_id="identity-A", provider_id="test-seller",
                      credential_id="card-A", unique_id="reader-A")

    class Session:
        explicit_loan_inventory_projection_v1 = True

        def downloadable_resource_snapshot_from_loan_inventory(self, *args, **kwargs):
            pytest.fail("The capture itself never reads a provider")

    session = Session()
    session._accounts = [account]
    session.connected = True
    session.client = object()
    session.identity_broker = object()
    session._loan_inventory_mutation_token = object()
    service = NS(accounts=[account], storage=object(), _source_context_epoch=0,
                 _sessions={(account.provider_id, account.credential_id): session},
                 _session_key=lambda provider, credential: (provider, credential))
    snapshot = LoanInventorySnapshot(
        scope=LoanInventoryScope.for_account(account), loans=(), status="success",
        branches=(LoanBranchCoverage(upstream="test", medium="digital",
                                     completeness="complete", pagination_complete=True),),
    )
    return service, account, session, snapshot


def stage(rig, guard=lambda: True):
    service, account, session, snapshot = rig
    capture.begin_explicit_loan_read(service, account, session, scope_current=guard)
    capture.stage_explicit_loan_read(service, account, session, snapshot)
    capture.complete_explicit_loan_read(service, account, session)


def test_one_offer_and_commit_fence_never_calls_owner_guard(rig):
    service, account, session, snapshot = rig
    checks = []
    def owner():
        checks.append(True)
        return True

    with capture.capture_explicit_loan_inventory(service, account, session, enabled=True):
        stage(rig, owner)
        with capture.offer_explicit_loan_read(service, account):
            observed = current_scoped_loan_inventory(service, account, session)
            assert observed == snapshot and observed is not snapshot
            before = len(checks)
            assert capture.explicit_loan_memory_current(service, account, session)
            assert len(checks) == before
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert not pool.submit(copy_context().run, capture.explicit_loan_memory_current,
                                       service, account, session).result(timeout=5)
            session._loan_inventory_mutation_token = object()
            assert not capture.explicit_loan_memory_current(service, account, session)
            with pytest.raises(ValueError, match="detached_loan_inventory_revoked"):
                current_scoped_loan_inventory(service, account, session)
        with capture.offer_explicit_loan_read(service, account):
            assert current_scoped_loan_inventory(service, account, session) is None
    assert capture._CURRENT.get() is None


@pytest.mark.parametrize("change", ["mutation", "borrower", "client", "core_epoch", "expired"])
def test_revocation_after_persistence_never_retries(rig, monkeypatch, change):
    service, account, session, _snapshot = rig
    with capture.capture_explicit_loan_inventory(service, account, session, enabled=True):
        stage(rig)
        if change == "mutation":
            session._loan_inventory_mutation_token = None
        elif change == "borrower":
            session._accounts[0] = replace(account)
        elif change == "client":
            session.client = object()
        elif change == "core_epoch":
            service._source_context_epoch += 1
        else:
            monkeypatch.setattr(capture, "monotonic", lambda: 1e30)
        with pytest.raises(ValueError, match="detached_loan_inventory_revoked"):
            with capture.offer_explicit_loan_read(service, account):
                pytest.fail("Revoked evidence must not be offered")


def test_copied_context_does_not_replay_aborted_capture(rig):
    service, account, session, _snapshot = rig
    with capture.capture_explicit_loan_inventory(service, account, session, enabled=True):
        stage(rig)
        escaped = copy_context()

    def replay():
        with capture.offer_explicit_loan_read(service, account):
            assert current_scoped_loan_inventory(service, account, session) is None
        stage(rig)
        with capture.offer_explicit_loan_read(service, account):
            assert current_scoped_loan_inventory(service, account, session) is None

    escaped.run(replay)
    assert capture._CURRENT.get() is None
