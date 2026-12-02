"""#3252: BnF active loans -> positive-only rights-observation contract v1.

Synthetic HTML only. No SSO network, download/token/ACSM, SQLite or Core write.
"""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from cifereca.plugin_api import Loan, ProviderConfigurationError, ProviderCapabilityError
from cifereca_bnf_pret import BnfProviderSession


def activity(*pairs):
    rows = "".join(
        '<div class="js-loan">'
        f'<a href="/resources/{edition}">Synthetic book</a>'
        f'<a href="/loans/{right}">Synthetic loan</a>'
        '</div>'
        for edition, right in pairs
    )
    return '<section class="active-loans">' + rows + '</section>'


class Client:
    def __init__(self, html):
        self.html = html
        self.calls = []

    def login(self, username, password):
        self.calls.append("login")
        return activity()

    def activity(self):
        self.calls.append("activity")
        return self.html

    def clear(self):
        self.calls.append("clear")

    def close(self):
        self.calls.append("close")


class CoreOwnerBroker:
    def __init__(self, identities=("identity-A",)):
        self.identities = identities
        self.calls = 0
        self.requests = []

    def accounts(self, identity_id=None):
        self.calls += 1
        self.requests.append(identity_id)
        return [
            NS(provider_id="bnf-pret", account_id="credential-A",
               identity_id=identity)
            for identity in self.identities
            if identity_id is None or identity == identity_id
        ]


def fixture(html):
    client = Client(html)
    broker = CoreOwnerBroker()
    session = BnfProviderSession(
        client=client, credential_id="credential-A",
        label="Synthetic BnF", credentials={
            "username": "synthetic", "password": "synthetic",
        }, options={}, identity_broker=broker,
    )
    (account,) = session.connect()
    account.identity_id = "identity-A"
    return session, account, client


@pytest.mark.parametrize("pairs", [
    (), (("edition-1", "loan-1"),),
    (("edition-1", "loan-1"), ("edition-2", "loan-2")),
])
def test_bnf_positive_loan_rights_0_1_n_without_implicit_acquisition(pairs):
    session, account, client = fixture(activity(*pairs))
    try:
        result = session.rights_observation_snapshot(account)
        assert client.calls == ["login", "activity"]
        assert (result.scope.identity_id, result.scope.provider_id,
                result.scope.credential_id, result.scope.account_id) == (
                    "identity-A", "bnf-pret", "credential-A", "credential-A",
                )
        assert result.branch == "bnf_html"
        complete = True  # Official, scoped, unpaginated widget, including zero.
        assert result.status == ("success" if complete else "partial")
        assert result.coverage == ("complete" if complete else "partial")
        assert result.pagination_complete is complete
        assert result.claims_complete_branch is complete
        assert not result.authorizes_mutation
        assert not result.authorizes_negative_reconciliation
        assert [(r.edition_id, r.right_id) for r in result.rights] == list(pairs)
        for edition_id, right_id in pairs:
            right = result.exact(edition_id, right_id, "loan")
            assert right is not None
            assert right.provider_attested and right.state == "active"
            assert right.kind == "loan"
            assert right.evidence_ref == "bnf_html.active_loans"
            assert right.delivery == "unknown"
            assert right.delivery_offer_id == ""
            assert not right.authorizes_mutation
            assert result.exact(edition_id, right_id, "purchase") is None
    finally:
        session.close()


@pytest.mark.parametrize("change", [
    "identity_changed", "credential_changed", "account_replaced",
])
def test_bnf_changed_borrower_during_activity_cannot_publish_rights(change):
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    original = session._read_live_loans_locked

    def changed_during_read(borrower):
        rows = original(borrower)
        if change == "identity_changed":
            account.identity_id = "identity-B"
        elif change == "credential_changed":
            account.credential_id = "credential-B"
        else:
            session._accounts = [replace(account)]
        return rows

    session._read_live_loans_locked = changed_during_read
    try:
        with pytest.raises(ProviderConfigurationError, match="account_scope_mismatch"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


def test_bnf_exact_core_account_copy_is_valid_without_rebinding_live_account():
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    copy = replace(account)
    assert copy is not session._accounts[0]
    try:
        result = session.rights_observation_snapshot(copy)
        assert result.scope.identity_id == "identity-A"
        assert [(right.edition_id, right.right_id) for right in result.rights] == [
            ("edition-1", "loan-1"),
        ]
        assert client.calls == ["login", "activity"]
        assert session._accounts[0] is account
    finally:
        session.close()


@pytest.mark.parametrize("field,foreign", [
    ("identity_id", "identity-B"),
    ("provider_id", "paris"),
    ("credential_id", "other-credential"),
    ("unique_id", "other-account"),
])
def test_bnf_foreign_core_account_copy_is_rejected_without_private_get(field, foreign):
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    copy = replace(account, **{field: foreign})
    try:
        with pytest.raises((ProviderConfigurationError, ProviderCapabilityError)):
            session.rights_observation_snapshot(copy)
        assert client.calls == ["login"]
    finally:
        session.close()


@pytest.mark.parametrize("change", [
    "live_account_replaced", "live_account_rebound", "caller_copy_rebound",
])
def test_bnf_account_copy_rebinding_during_get_cannot_publish_rights(change):
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    copy = replace(account)
    original = client.activity

    def during_activity():
        html = original()
        if change == "live_account_replaced":
            session._accounts = [replace(account)]
        elif change == "live_account_rebound":
            account.identity_id = "identity-B"
        else:
            copy.identity_id = "identity-B"
        return html

    client.activity = during_activity
    try:
        with pytest.raises(ProviderConfigurationError, match="account_scope_mismatch"):
            session.rights_observation_snapshot(copy)
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


@pytest.mark.parametrize("owners", [
    (), ("identity-B",), ("identity-A", "identity-A"),
])
def test_bnf_owner_missing_foreign_or_ambiguous_is_refused_before_activity(owners):
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    session.identity_broker.identities = owners
    try:
        with pytest.raises(ProviderCapabilityError, match="bnf_rights_owner_unverified"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login"]  # no private activity GET
    finally:
        session.close()


def test_bnf_rights_foreign_identity_sharing_upstream_account_is_not_ambiguous():
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    broker = session.identity_broker
    broker.identities = ("identity-A", "identity-B")
    try:
        rights = session.rights_observation_snapshot(account)
        assert [(right.edition_id, right.right_id) for right in rights.rights] == [
            ("edition-1", "loan-1"),
        ]
        assert rights.scope.identity_id == "identity-A"
        assert broker.requests and set(broker.requests) == {"identity-A"}
        assert client.calls == ["login", "activity"]
        assert not rights.authorizes_negative_reconciliation
    finally:
        session.close()


def test_bnf_foreign_identity_arriving_during_activity_preserves_exact_scope():
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    broker = session.identity_broker
    original = client.activity

    def arrival():
        html = original()
        broker.identities = ("identity-A", "identity-B")
        return html

    client.activity = arrival
    try:
        report = session.rights_observation_snapshot(account)
        assert [right.right_id for right in report.rights] == ["loan-1"]
        assert report.scope.identity_id == "identity-A"
        assert set(broker.requests) == {"identity-A"}
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


def test_bnf_rights_need_broker_but_legacy_loan_inventory_stays_supported():
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    session.identity_broker = None
    try:
        with pytest.raises(ProviderCapabilityError, match="bnf_rights_owner_unverified"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login"]
        inventory = session.loan_inventory_snapshot(account)
        assert len(inventory.loans) == 1
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


@pytest.mark.parametrize("race", [
    "identity_reassigned", "broker_swapped_same_owner", "owner_duplicated",
])
def test_bnf_owner_rebind_during_activity_cannot_publish_rights(race):
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    broker = session.identity_broker
    original = client.activity

    def during_activity():
        html = original()
        if race == "identity_reassigned":
            broker.identities = ("identity-B",)
        elif race == "broker_swapped_same_owner":
            session.identity_broker = CoreOwnerBroker(("identity-A",))
        else:
            broker.identities = ("identity-A", "identity-A")
        return html

    client.activity = during_activity
    try:
        with pytest.raises(ProviderConfigurationError, match="account_scope_mismatch"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


def test_bnf_pre_read_identity_rebind_is_rejected_without_private_activity():
    session, account, client = fixture(activity(("edition-1", "loan-1")))
    account.identity_id = "identity-B"  # Core still owns identity-A
    try:
        with pytest.raises(ProviderCapabilityError, match="bnf_rights_owner_unverified"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login"]
    finally:
        session.close()


def test_bnf_plugin_activation_injects_core_identity_broker_into_new_sessions():
    from cifereca_bnf_pret import BnfProviderPlugin

    broker = CoreOwnerBroker()
    plugin = BnfProviderPlugin()
    plugin.activate(NS(broker=lambda name: broker if name == "identities" else None))
    session = plugin.create_session(
        credential_id="credential-A", label="Synthetic BnF",
        credentials={"username": "synthetic", "password": "synthetic"},
        options={}, config=None, storage=None, diagnostics=None,
    )
    try:
        assert session.identity_broker is broker
        plugin.deactivate()
        assert plugin._identity_broker is None
        # An already created session retains the exact broker instance to
        # allow an in-flight rights read to detect replacement rather than
        # silently adopting a newly activated context.
        assert session.identity_broker is broker
    finally:
        session.close()


@pytest.mark.parametrize("foreign_owner", ["identity-A", "identity-B"])
def test_bnf_rights_core_v2_filters_same_upstream_account_by_credential(foreign_owner):
    session, account, client = fixture(activity(("edition-A", "loan-A")))
    session.identity_broker.accounts = lambda identity_id=None: [
        NS(provider_id="bnf-pret", account_id="credential-A",
           identity_id="identity-A", credential_id="credential-A",
           scope_version=2),
        NS(provider_id="bnf-pret", account_id="credential-A",
           identity_id=foreign_owner, credential_id="credential-B",
           scope_version=2),
    ]
    try:
        rights = session.rights_observation_snapshot(account)
        assert [(x.edition_id, x.right_id) for x in rights.rights] == [
            ("edition-A", "loan-A"),
        ]
        assert rights.scope.credential_id == "credential-A"
        assert client.calls == ["login", "activity"]
        assert not rights.authorizes_negative_reconciliation
    finally:
        session.close()


@pytest.mark.parametrize("refs", [
    [NS(provider_id="bnf-pret", account_id="credential-A",
        identity_id="identity-A", credential_id="credential-B",
        scope_version=2)],
    [NS(provider_id="bnf-pret", account_id="credential-A",
        identity_id="identity-A", credential_id="", scope_version=2)],
    [NS(provider_id="bnf-pret", account_id="credential-A",
        identity_id="identity-A", credential_id="credential-A",
        scope_version=2),
     NS(provider_id="bnf-pret", account_id="credential-A",
        identity_id="identity-A")],
])
def test_bnf_rights_v2_foreign_or_mixed_credential_refuses_before_get(refs):
    session, account, client = fixture(activity(("edition-A", "loan-A")))
    session.identity_broker.accounts = lambda identity_id=None: refs
    try:
        with pytest.raises(ProviderCapabilityError, match="bnf_rights_owner_unverified"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login"]
    finally:
        session.close()


def test_bnf_rights_v2_credential_rebound_during_get_refuses_published_loan():
    session, account, client = fixture(activity(("edition-A", "loan-A")))
    broker_credential = ["credential-A"]
    session.identity_broker.accounts = lambda identity_id=None: [
        NS(provider_id="bnf-pret", account_id="credential-A",
           identity_id="identity-A", credential_id=broker_credential[0],
           scope_version=2),
    ]
    original = client.activity

    def rebound():
        html = original()
        broker_credential[0] = "credential-B"
        return html

    client.activity = rebound
    try:
        with pytest.raises(ProviderConfigurationError, match="account_scope_mismatch"):
            session.rights_observation_snapshot(account)
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


def test_bnf_conflicting_loan_id_quarantines_only_that_right_and_cannot_get_token(
    tmp_path,
):
    html = activity(
        ("edition-a", "ambiguous"),
        ("edition-safe", "loan-safe"),
        ("edition-b", "ambiguous"),
        ("edition-a", "ambiguous"),  # a later repeat cannot resurrect it
        ("edition-extra", "loan-extra"),
    )
    session, account, client = fixture(html)
    try:
        result = session.rights_observation_snapshot(account)
        assert [(x.edition_id, x.right_id) for x in result.rights] == [
            ("edition-safe", "loan-safe"), ("edition-extra", "loan-extra"),
        ]
        assert result.status == result.coverage == "partial"
        assert not result.authorizes_negative_reconciliation
        assert result.exact("edition-a", "ambiguous", "loan") is None
        assert result.exact("edition-b", "ambiguous", "loan") is None
        assert session._observed_loans == {
            "loan-safe": "edition-safe", "loan-extra": "edition-extra",
        }
        assert client.calls == ["login", "activity"]
        foreign = Loan(
            id="ambiguous", record_id="edition-a",
            title="Synthetic ambiguous", provider="BNF_PRET",
            medium="digital", state="active",
            source_provider=session.provider_id,
            source_credential=session.credential_id,
            source_account_id=account.unique_id,
            identity_id=account.identity_id,
        )
        with pytest.raises(ProviderConfigurationError, match="loan_not_observed"):
            session.download_digital(
                foreign, account, tmp_path, explicit_user_action=True,
            )
        assert client.calls == ["login", "activity"]  # NO token/ACSM network
    finally:
        session.close()


def test_bnf_single_conflicting_right_is_only_partial_not_revoked():
    session, account, client = fixture(
        activity(("edition-a", "ambiguous"), ("edition-b", "ambiguous")),
    )
    try:
        result = session.rights_observation_snapshot(account)
        assert result.rights == ()
        assert result.status == result.coverage == "partial"
        assert not result.authorizes_negative_reconciliation
        assert session._observed_loans == {}
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


@pytest.mark.parametrize("bad_coordinate", [
    ("edition-" + "x" * 257, "loan-bad"),
    ("edition-bad", "loan-" + "x" * 257),
    ("edition-bad", "loan\nbad"),
    ("edition\x00bad", "loan-bad"),
])
def test_bnf_invalid_typed_loan_coordinates_keep_valid_sibling(bad_coordinate):
    """A malformed typed row is not allowed to erase independently valid rights.

    The live HTML parser is stricter (128 ASCII route characters). This test
    also fences future typed adapters, without assuming any absent loan was
    revoked or allowing a new token/network operation.
    """
    from cifereca.plugin_api import LoanInventoryScope

    session, account, client = fixture(activity())
    try:
        def typed_loan(edition_id, right_id):
            return Loan(
                id=right_id, record_id=edition_id, title="Synthetic",
                provider="BNF_PRET", medium="digital", state="active",
                source_provider=session.provider_id,
                source_credential=session.credential_id,
                source_account_id=account.unique_id,
                identity_id=account.identity_id,
            )

        session._loan_inventory_snapshot_locked = lambda bound: NS(
            scope=LoanInventoryScope.for_account(bound),
            loans=(
                typed_loan("edition-valid", "loan-valid"),
                typed_loan(*bad_coordinate),
                typed_loan("edition-second", "loan-second"),
            ),
        )
        result = session.rights_observation_snapshot(account)
        assert [(row.edition_id, row.right_id) for row in result.rights] == [
            ("edition-valid", "loan-valid"),
            ("edition-second", "loan-second"),
        ]
        assert result.status == result.coverage == "partial"
        assert not result.authorizes_negative_reconciliation
        assert not result.authorizes_mutation
        assert client.calls == ["login"]  # typed projection adds no HTTP
    finally:
        session.close()


@pytest.mark.parametrize("pairs", [
    (), (("edition-1", "loan-1"),),
    (("edition-1", "loan-1"), ("edition-2", "loan-2")),
])
def test_bnf_rights_v2_adaptor_preserves_only_attested_branch_coverage(pairs):
    session, account, client = fixture(activity(*pairs))
    try:
        # Exactly one authenticated activity GET; no token, ACSM, ADEPT,
        # download, borrow or return, including the unknown-offer branch.
        snap = session.downloadable_resource_snapshot(account)
        complete = True  # Explicitly qualified zero is exhaustive.
        assert snap.status == ("success" if complete else "partial")
        assert snap.coverage == ("complete" if complete else "partial")
        assert snap.pagination_complete is complete
        assert len(snap.resources) == len(pairs)
        assert not snap.authorizes_negative_reconciliation
        assert not snap.authorizes_acquisition
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


def test_bnf_incomplete_html_maintains_partial_on_both_legacy_and_v2():
    # A pagination marker is not trustworthy merely because the first
    # visible loan is valid: do not pronounce the source fully observed.
    html = activity(("edition-1", "loan-1")).replace(
        "</section>", '<a rel="next" href="/my_profile/activity?page=2">Suite</a></section>',
    )
    session, account, client = fixture(html)
    try:
        snap = session.rights_observation_snapshot(account)
        assert len(snap.rights) == 1
        assert snap.status == snap.coverage == "partial"
        assert snap.pagination_complete is False
        assert not snap.claims_complete_branch
        assert not snap.authorizes_negative_reconciliation
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


@pytest.mark.parametrize("pairs", [
    (), (("edition-1", "loan-1"),),
    (("edition-1", "loan-1"), ("edition-2", "loan-2")),
])
def test_4480_zero_remaining_quota_is_not_zero_active_loans(pairs):
    # The banner wording was reported in #4480. This HTML is entirely
    # synthetic; the banner does not attest the official empty-inventory DOM.
    banner = "<p>Vous avez encore droit à 0 prêt</p>"
    session, account, client = fixture(banner + activity(*pairs))
    try:
        inventory = session.loan_inventory_snapshot(account)
        rights = session.rights_observation_snapshot(account)
        resources = session.downloadable_resource_snapshot(account)
        assert [(loan.record_id, loan.id) for loan in inventory.loans] == list(pairs)
        assert [(right.edition_id, right.right_id) for right in rights.rights] == list(pairs)
        assert inventory.status == "success"  # Closed zero-card widget is complete.
        assert rights.coverage == "complete"
        assert not rights.authorizes_mutation
        assert not rights.authorizes_negative_reconciliation
        assert resources.scope == rights.scope
        assert resources.branch == rights.branch == "bnf_html"
        assert len(resources.resources) == len(pairs)
        assert resources.coverage == rights.coverage
        assert not resources.authorizes_acquisition
        assert not resources.authorizes_negative_reconciliation
        assert all(right.delivery == "unknown" and not right.delivery_offer_id
                   for right in rights.rights)
        assert client.calls == ["login", "activity", "activity", "activity"]
    finally:
        session.close()


def test_8540_qualified_empty_between_positive_observations_stays_complete():
    pairs = (("edition-1", "loan-1"),)
    session, account, client = fixture(activity(*pairs))
    try:
        first = session.rights_observation_snapshot(account)
        assert first.coverage == "complete"
        client.html = '<p>Vous avez encore droit à 0 prêt</p>' + activity()
        empty = session.rights_observation_snapshot(account)
        assert empty.scope == first.scope
        assert empty.rights == ()
        assert empty.status == "success"
        assert empty.coverage == "complete"
        assert empty.pagination_complete
        assert empty.claims_complete_branch
        assert not empty.authorizes_negative_reconciliation
        client.html = activity(*pairs)
        again = session.rights_observation_snapshot(account)
        assert again.scope == first.scope
        assert again.coverage == "complete"
        assert [(right.edition_id, right.right_id) for right in again.rights] == list(pairs)
        assert not again.authorizes_mutation
        assert client.calls == ["login", "activity", "activity", "activity"]
    finally:
        session.close()


@pytest.mark.parametrize("layer", ["inventory", "rights"])
@pytest.mark.parametrize("pairs", [(), (("edition-1", "loan-1"),)])
def test_4480_reconnect_after_inner_read_cannot_publish_stale_snapshot(layer, pairs):
    """Synthetic same-account epoch change after successful inner read."""
    session, account, client = fixture(activity(*pairs))
    try:
        if layer == "inventory":
            name = "_read_live_loans_locked"
            read = session.loan_inventory_snapshot
        else:
            name = "_loan_inventory_snapshot_locked"
            read = session.rights_observation_snapshot
        original = getattr(session, name)

        def reconnected(borrower):
            result = original(borrower)
            session._epoch = "synthetic-reconnected-epoch"
            return result

        setattr(session, name, reconnected)
        with pytest.raises(ProviderConfigurationError,
                           match="session_closed|account_scope_mismatch"):
            read(account)
        assert client.calls == ["login", "activity"]
    finally:
        session.close()


@pytest.mark.parametrize("entrypoint", [
    "rights_observation_snapshot", "downloadable_resource_snapshot",
])
@pytest.mark.parametrize("failure", [
    "missing_widget", "hidden_widget", "auth_html", "http_failure", "auth_failure", "not_executed",
])
def test_4480_failed_activity_never_publishes_empty_rights(entrypoint, failure):
    from cifereca_bnf_pret_http import ReaderHTTPError

    session, account, client = fixture(activity(("edition-1", "loan-1")))
    try:
        first = getattr(session, entrypoint)(account)
        assert first.coverage == "complete"
        assert session._observed_loans == {"loan-1": "edition-1"}
        if failure == "missing_widget":
            client.html = "<html><p>Unknown activity</p></html>"
        elif failure == "hidden_widget":
            client.html = '<div hidden><section class="active-loans"></section></div>'
        elif failure == "auth_html":
            client.html = '<input type="password" name="password">'
        elif failure == "not_executed":
            session.connected = False
        else:
            def refused():
                client.calls.append("activity")
                raise ReaderHTTPError("access_denied" if failure == "auth_failure"
                                      else "http_unavailable")
            client.activity = refused
        with pytest.raises((ProviderConfigurationError, ProviderCapabilityError)):
            getattr(session, entrypoint)(account)
        assert client.calls.count("activity") == (1 if failure == "not_executed" else 2)
        if failure != "not_executed":
            assert session._observed_loans == {}
            assert session._last_loan_inventory_evidence is None
    finally:
        session.close()


@pytest.mark.parametrize("html", [
    '<section class="active-loans" aria-busy="true"></section>',
    '<section class="active-loans"><div class="js-loan"></div></section>',
    '<section class="active-loans"><div class="load-more"></div></section>',
    '<section class="active-loans"><div><span></section>',
])
def test_4480_incomplete_empty_activity_remains_partial_across_projections(html):
    session, account, client = fixture(html)
    try:
        inventory = session.loan_inventory_snapshot(account)
        rights = session.rights_observation_snapshot(account)
        resources = session.downloadable_resource_snapshot(account)
        assert inventory.status == rights.status == resources.status == "partial"
        assert not inventory.loans and not rights.rights and not resources.resources
        assert not inventory.branch_claims_complete("bnf_html", "digital")
        assert rights.coverage == resources.coverage == "partial"
        assert not rights.pagination_complete and not resources.pagination_complete
        assert not rights.authorizes_negative_reconciliation
        assert not resources.authorizes_negative_reconciliation
        assert not resources.authorizes_acquisition
        assert client.calls == ["login", "activity", "activity", "activity"]
    finally:
        session.close()
