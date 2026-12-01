"""#5135 Paris: one ephemeral provider-side proof during one Core Sync.

Real ParisProviderSession, typed snapshots and content staging with synthetic
DILICOM/SYRACUSE. No upstream HTTP, credentials, new borrow or Core mutation.
"""
from dataclasses import replace

import pytest

from cifereca.plugin_api import ProviderCapabilityError, read_loan_inventory
from tests.test_p0_3252_paris_download_scope import SIGNED, prepare
from tests.test_p1_3252_paris_selected_right_freshness import raw_loan


def _selected(session, account, directory, offer):
    return session.rights_selected_delivery_candidate(
        account, edition_id="edition-1", right_id="loan-1",
        kind="loan", branch="dilicom", delivery_offer_id=offer,
        target_dir=directory, explicit_user_action=True,
    )


def test_same_cycle_attested_offer_survives_intermediate_timeout_without_reborrow(
    tmp_path, monkeypatch,
):
    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    original = client.loans
    # Once A has been attested, an independent DILICOM ListLoans is broken.
    phase = {"attested": False, "attempts": 0}
    def intermittent(upstream, borrower):
        if upstream == "DILICOM":
            phase["attempts"] += 1
            if phase["attested"]:
                raise TimeoutError("SYNTHETIC_PRIVATE_TOKEN")
        return original(upstream, borrower)
    client.loans = intermittent
    try:
        with session.source_sync_inventory(account):
            observed = session.rights_observation_snapshot(account)
            assert observed.status == "success"
            right = observed.exact("edition-1", "loan-1", "loan")
            assert right is not None and right.delivery_attested
            phase["attested"] = True
            offer = session.rights_selected_delivery_offer_snapshot(
                account, edition_id="edition-1", right_id="loan-1",
                kind="loan", branch="dilicom", explicit_user_action=True,
            )
            assert offer.rights[0].delivery_offer_id == right.delivery_offer_id
            path, hint = _selected(session, account, tmp_path, right.delivery_offer_id)
            assert path.is_file() and hint == ""
            assert gets == [SIGNED]
            assert phase["attempts"] == 1  # no redundant DILICOM GET
            assert client.calls == [
                ("DILICOM", "reader-A"), ("SYRACUSE", "reader-A"),
            ]
        # No reuse once the source Sync exits, despite identical inputs.
        with pytest.raises(ProviderCapabilityError):
            session.rights_selected_delivery_offer_snapshot(
                account, edition_id="edition-1", right_id="loan-1",
                kind="loan", branch="dilicom", explicit_user_action=True,
            )
        assert phase["attempts"] == 2 and gets == [SIGNED]
        assert session._source_sync_offer_lease.get() is None
    finally:
        session.close()


def test_success_then_empty_full_branch_does_not_erase_proof_in_same_cycle(
    tmp_path, monkeypatch,
):
    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    try:
        with session.source_sync_inventory(account):
            first = session.rights_observation_snapshot(account)
            old = first.rights[0]
            # Outside the lease this is a valid *new* observation with no
            # entitlement; within the same committed source cycle, the
            # attested offer is pinned to its initial source-scoped evidence.
            client.digital = []
            offer = session.rights_selected_delivery_offer_snapshot(
                account, edition_id="edition-1", right_id="loan-1",
                kind="loan", branch="dilicom", explicit_user_action=True,
            )
            assert offer.rights[0].delivery_offer_id == old.delivery_offer_id
            assert len(client.calls) == 2
        with pytest.raises(ProviderCapabilityError, match="paris_selected_offer_unobserved"):
            session.rights_selected_delivery_offer_snapshot(
                account, edition_id="edition-1", right_id="loan-1",
                kind="loan", branch="dilicom", explicit_user_action=True,
            )
        assert len(client.calls) == 4 and gets == []
    finally:
        session.close()


@pytest.mark.parametrize("change", ["credential", "edition", "right", "account_replace", "epoch"])
def test_cycle_lease_fails_closed_on_cross_scope_or_rebind(
    tmp_path, monkeypatch, change,
):
    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    try:
        with session.source_sync_inventory(account):
            prior = session.rights_observation_snapshot(account).rights[0]
            assert prior.delivery_attested
            client.calls.clear()
            if change == "credential":
                account.credential_id = "other"
            elif change == "account_replace":
                session._accounts = [replace(account)]
            elif change == "epoch":
                session._epoch = getattr(session, "_epoch", 0) + 1
            edition = "wrong-edition" if change == "edition" else "edition-1"
            right = "wrong-right" if change == "right" else "loan-1"
            with pytest.raises(ProviderCapabilityError):
                session.rights_selected_delivery_offer_snapshot(
                    account, edition_id=edition, right_id=right,
                    kind="loan", branch="dilicom", explicit_user_action=True,
                )
            assert gets == []
    finally:
        session.close()


def test_partial_cycle_never_mints_reusable_delivery_proof(tmp_path, monkeypatch):
    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    original = client.loans
    def fail_syracuse(upstream, borrower):
        if upstream == "SYRACUSE":
            raise TimeoutError("SYNTHETIC")
        return original(upstream, borrower)
    client.loans = fail_syracuse
    try:
        with session.source_sync_inventory(account):
            report = session.rights_observation_snapshot(account)
            assert report.rights and report.status == "success"
            assert session._source_sync_offer_lease.get()["rights"] is None
            before = len(client.calls)
            session.rights_selected_delivery_offer_snapshot(
                account, edition_id="edition-1", right_id="loan-1",
                kind="loan", branch="dilicom", explicit_user_action=True,
            )
            # The fake transport records only successful DILICOM responses:
            # SYRACUSE fails before it can append a call.
            assert len(client.calls) == before + 1
            assert gets == []
    finally:
        session.close()

def test_shared_A_never_seeds_selected_offer_lease(tmp_path, monkeypatch):
    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    try:
        with session.source_sync_inventory(account):
            inventory = read_loan_inventory(session, account)
            report = session.downloadable_resource_snapshot_from_loan_inventory(
                account, loan_inventory=inventory,
            )
            assert report.status == "success" and len(client.calls) == 2
            lease = session._current_source_sync_offer_lease(account)
            assert lease["inventory"] is lease["rights"] is None
            client.digital = [raw_loan(SIGNED.replace("synthetic=1", "synthetic=2"))]
            selected = session.rights_selected_delivery_offer_snapshot(
                account, edition_id="edition-1", right_id="loan-1",
                kind="loan", branch="dilicom", explicit_user_action=True,
            )
            assert selected.rights[0].delivery_attested and len(client.calls) == 4
            assert lease["rights"] is not None
            assert gets == []
    finally:
        session.close()


@pytest.mark.parametrize("failure", [False, True])
def test_renew_revokes_prior_inventory_and_offer_before_post(tmp_path, monkeypatch, failure):
    session, account, loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    physical = replace(loan, provider="SYRACUSE", medium="physical", renewable=True,
                       raw={"Id": loan.id, "CanRenew": True})
    try:
        with session.source_sync_inventory(account):
            snapshot = read_loan_inventory(session, account)
            token = session._loan_inventory_mutation_token
            assert session._last_typed_loan_marker is not None
            def post(*args):
                assert session._loan_inventory_mutation_token is not token
                assert session._last_typed_loan_marker is None
                assert session._current_source_sync_offer_lease(account) is None
                if failure:
                    raise TimeoutError("synthetic uncertain POST")
                return {"Renewed": True}
            client.renew_loan = post
            if failure:
                with pytest.raises(TimeoutError):
                    session.renew(physical, account)
            else:
                assert session.renew(physical, account)["Renewed"]
            with pytest.raises(ProviderCapabilityError, match="same_cycle_inventory_stale"):
                session.downloadable_resource_snapshot_from_loan_inventory(account, loan_inventory=snapshot)
            assert len(client.calls) == 2 and gets == []
    finally:
        session.close()


@pytest.mark.parametrize("route", ["fallback", "redirect", "nonmutating"])
def test_historical_delivery_only_revokes_when_route_can_mutate(tmp_path, monkeypatch, route):
    session, account, loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    try:
        snapshot = read_loan_inventory(session, account)
        token = session._loan_inventory_mutation_token
        if route == "fallback":
            loan.ebook_url = None
            client.pnb_preferences = lambda: {"ReaderId": "synthetic"}
            def post(*args):
                assert session._loan_inventory_mutation_token is not token
                assert session._last_typed_loan_marker is None
                return SIGNED
            client.download_digital_document = post
        elif route == "redirect":
            loan.ebook_url = "https://bibliotheques.paris.fr/numerique/ASSARedirect.ashx"
        original = client._get_pnb_response
        def get(url):
            assert (session._loan_inventory_mutation_token is token) is (route == "nonmutating")
            return original(url)
        client._get_pnb_response = get
        session.download_digital(loan, account, tmp_path)
        assert len(gets) == 1
        if route == "nonmutating":
            assert session.downloadable_resource_snapshot_from_loan_inventory(
                account, loan_inventory=snapshot).status == "success"
        else:
            with pytest.raises(ProviderCapabilityError, match="same_cycle_inventory_stale"):
                session.downloadable_resource_snapshot_from_loan_inventory(account, loan_inventory=snapshot)
        assert len(client.calls) == 2
    finally:
        session.close()

def test_overlapping_mutations_never_publish_intermediate_generation(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    entered, leave = Event(), Event()
    def worker():
        with session._loan_mutation():
            entered.set()
            assert leave.wait(5)
    try:
        snapshot = read_loan_inventory(session, account)
        token = session._loan_inventory_mutation_token
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker)
            try:
                assert entered.wait(5)
                assert session._loan_inventory_mutation_token is None
                with session._loan_mutation():
                    assert session._loan_inventory_mutation_token is None
                    session._invalidate_loan_observation()
                    assert session._loan_inventory_mutation_token is None
                assert session._loan_inventory_mutation_token is None
                # The inventory lock is not held by the outstanding mutation.
                during = read_loan_inventory(session, account)
                assert during.status == "success"
                assert session._last_typed_loan_marker is None
                with pytest.raises(ProviderCapabilityError, match="same_cycle_inventory_stale"):
                    session.downloadable_resource_snapshot_from_loan_inventory(account, loan_inventory=snapshot)
            finally:
                leave.set()
                future.result(timeout=5)
        assert type(session._loan_inventory_mutation_token) is object
        assert session._loan_inventory_mutation_token is not token
        assert session._last_typed_loan_marker is None
        assert gets == []
    finally:
        session.close()


@pytest.mark.parametrize("operation", ["close", "reconnect"])
def test_session_transition_revokes_generation_and_marker(tmp_path, monkeypatch, operation):
    session, account, _loan, client, gets = prepare(tmp_path, monkeypatch)
    client.digital = [raw_loan()]
    try:
        read_loan_inventory(session, account)
        token = session._loan_inventory_mutation_token
        assert session._last_typed_loan_marker is not None
        if operation == "close":
            session.close()
        else:
            from cifereca.plugin_api import ProviderConfigurationError
            # Fixture has no credentials; refuse without any real login.
            with pytest.raises(ProviderConfigurationError):
                session.connect()
        assert session._loan_inventory_mutation_token is not token
        assert session._last_typed_loan_marker is None
        assert gets == []
    finally:
        session.close()
