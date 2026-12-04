"""#4747: use the actual #6002 account/descriptor/loan producer."""
from types import SimpleNamespace as NS

from cifereca.core.consultation_capacity_read import read_consultation_loan_capacity as read
from cifereca.core.consultation_scope import ConsultationKind as Kind, ConsultationScope as Scope, ConsultationGroup
from tests.test_core_p1_6002_digital_loan_availability import account, active_loan, configured, runtime, spec


def test_profile_ensemble_and_overlapping_groups():
    a = account("paris", "a", "")
    linked = account("paris", "a", "linked", primary=False)
    b = account("bnf", "b", "reader", identity="bob")
    loans = [active_loan(a, "one"), active_loan(a, "one"),
             active_loan(linked, "two"), active_loan(a, "physical", medium="physical"),
             active_loan(b, "three"), active_loan(b, "returned", state="returned")]
    state = runtime([a, linked, b], [
        configured("paris", "a", options={"primary_digital": "0", "linked_limits": {"linked": {"digital": "99"}}}),
        configured("bnf", "b", "bob"),
    ], [spec("paris", linked=True), spec("bnf")], loans)
    state.identities = [NS(identity_id="alice"), NS(identity_id="bob")]
    state.config.consultation_groups = lambda: {
        "a": ConsultationGroup("A", frozenset({"alice"})),
        "both": ConsultationGroup("Both", frozenset({"alice", "bob"})),
        "empty": ConsultationGroup("Empty", frozenset()),
    }
    alice = read(state, Scope(Kind.PROFILE, "alice"))
    assert (alice.personal_ceiling, alice.observed_loans) == (99, 2)
    all_rows = read(state, Scope(Kind.ALL))
    assert (all_rows.personal_ceiling, all_rows.observed_loans) == (103, 3)
    assert all_rows == read(state, Scope(Kind.GROUP, "both"))
    assert alice == read(state, Scope(Kind.GROUP, "a"))
    assert not read(state, Scope(Kind.GROUP, "empty")).accounts
    assert read(state, Scope(Kind.GROUP, "missing")) is None
    assert all_rows.attested_remaining is all_rows.theoretical_remaining is None


def test_shared_registry_remains_ambiguous_and_empty_cache_not_zero():
    a = account("paris", "shared", "")
    b = account("paris", "shared", "", identity="bob")
    state = runtime([a, b], [
        configured("paris", "shared"), configured("paris", "shared", "bob"),
    ], [spec("paris")], [active_loan(a, "one")])
    state.identities = [NS(identity_id="alice"), NS(identity_id="bob")]
    result = read(state, Scope(Kind.ALL))
    assert result.unresolved_connections == 1
    assert not result.accounts
    assert result.personal_ceiling is result.observed_loans is None


def test_epoch_change_discards_projection():
    a = account("bnf", "a", "reader")
    state = runtime([a], [configured("bnf", "a")], [spec("bnf")])
    state.identities = [NS(identity_id="alice")]
    state._source_context_epoch = 0
    original = state.config.provider_accounts

    def change():
        state._source_context_epoch += 1
        return original()

    state.config.provider_accounts = change
    assert read(state, Scope(Kind.ALL)) is None


def test_other_profile_reads_exact_cache_not_navigation_snapshot(monkeypatch):
    a = account("paris", "a", "")
    b = account("bnf", "b", "reader", identity="bob")
    state = runtime([a, b], [configured("paris", "a"), configured("bnf", "b", "bob")],
                    [spec("paris"), spec("bnf")], [active_loan(a, "live")])
    state.identities = [NS(identity_id="alice"), NS(identity_id="bob")]
    state.current_identity = state.identities[0]
    calls = []
    def cache(service, owner):
        assert service is state
        calls.append(owner)
        return tuple((loan, 1796385600) for loan in (active_loan(b, "cached"), active_loan(b, "cached"),
                active_loan(b, "physical", medium="physical"), active_loan(a, "foreign")))
    monkeypatch.setattr("cifereca.core.consultation_capacity_read.loan_display_observations", cache)
    result = read(state, Scope(Kind.ALL))
    assert calls == ["bob"] and result.observed_loans == 2
    assert result.observation_accounts == 2 and result.attested_remaining is None
    assert {row.cached_at for row in result.accounts} == {None, 1796385600}
    calls.clear()
    assert read(state, Scope(Kind.PROFILE, "bob")).observed_loans == 1
    assert calls == ["bob"]
    monkeypatch.setattr("cifereca.core.consultation_capacity_read.loan_display_observations", lambda *_: ())
    assert read(state, Scope(Kind.ALL)).observed_loans == 1
    assert read(state, Scope(Kind.PROFILE, "bob")).observed_loans is None
