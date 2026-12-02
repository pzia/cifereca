from types import SimpleNamespace as NS
from cifereca.gui.consultation_lenders import displayed_lenders, lender_consultation_current


def test_lender_filter_preserves_original_roster_and_zero_one_many():
    a, b, c = (NS(_account=NS(identity_id=owner)) for owner in ("a", "b", "c"))
    rows = (a, b, c)
    def scope(members):
        return (object(), 0, "a", 0, 0, object(), frozenset(members))
    assert displayed_lenders(rows, scope(set())) == ()
    assert displayed_lenders(rows, scope({"b"})) == (b,)
    assert displayed_lenders(rows, scope({"a", "c"})) == (a, c)
    assert displayed_lenders(rows, None) is rows
    assert rows == (a, b, c)


def test_lender_scope_aba_invalidates_choice(monkeypatch):
    svc = object()
    host = NS(_library_all_profiles=True)
    old = (svc, 0, "a", 0, 1, object(), frozenset({"b"}))
    new = (*old[:4], 3, *old[5:])
    monkeypatch.setattr("cifereca.gui.consultation_lenders._library_scope", lambda _: new)
    assert not lender_consultation_current(host, old)
    assert lender_consultation_current(host, new)
    assert not lender_consultation_current(host, None)
