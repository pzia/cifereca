"""#4747: non-mutating cache freshness, exact publication and bounded join."""
from contextlib import closing
from unittest.mock import patch
from types import SimpleNamespace as NS

from cifereca.storage import Storage
from cifereca.core.consultation_scope import ConsultationKind as Kind, ConsultationScope as Scope
from cifereca.core.consultation_capacity_read import read_consultation_loan_capacity as read
from cifereca.gui.identity_activation_controller import activate_identity
from cifereca.plugin_api.consultation_capacity import DigitalCapacityAccountView, ConsultationCapacityView, consultation_capacity_lines
from tests.test_core_ui_1130_identity_activation_controller import _window
from tests.test_core_p1_6002_digital_loan_availability import account, active_loan, configured, runtime, spec


def test_cache_peek_keeps_expired_row_and_exact_write_stamp(tmp_path):
    with closing(Storage(tmp_path / "cache.sqlite")) as storage:
        with patch("cifereca.storage.time.time", return_value=1796385600):
            storage.cache_put("account", "test", [{"data": "positive"}], 10)
            assert storage.cache_peek("account", "test") == ([{"data": "positive"}], 1796385600)
        with storage._lock, storage._connect() as db:
            before = db.total_changes
        with patch("cifereca.storage.time.time", return_value=1796385611):
            assert storage.cache_peek("account", "test") is None
        with storage._lock, storage._connect() as db:
            assert db.total_changes == before
            assert db.execute("SELECT COUNT(*) FROM cache WHERE namespace='account' AND cache_key='test'").fetchone()[0] == 1


def test_local_cache_time_never_becomes_provider_date_or_quota():
    account_view = DigitalCapacityAccountView("Témoin", 4, 1, 1796385600)
    view = ConsultationCapacityView("Ensemble", 1, 0, 0, (account_view,), 4, 1, 1, 1)
    summary, details = consultation_capacity_lines(view)
    assert "reste inconnu" in summary
    assert "cache local enregistré le" in details[-1]
    assert "date fournisseur non attestée" in details[-1]
    assert "reste théorique : non calculable" in details[1]


def test_identity_completion_refreshes_visible_home_and_rejects_aba():
    window, events = _window(route="dashboard")
    activate_identity(window, "bob")
    old = window.runner.submitted[-1]
    assert events.count(("dashboard",)) == 1
    activate_identity(window, "alice")
    activate_identity(window, "bob")
    events.clear()
    old.done(["stale"])
    assert events == []
    window.runner.submitted[-1].done(["new"])
    assert events.index(("loans", ["new"])) < events.index(("dashboard",))
    assert events.count(("dashboard",)) == 1


def test_indexed_join_canonical_match_calls_scale_with_rows(monkeypatch):
    from cifereca.core import consultation_capacity_read as module
    accounts = [account("paris", "a", "", primary=True)]
    accounts += [account("paris", "a", f"reader-{i}", primary=False) for i in range(1, 16)]
    loans = [active_loan(a, f"loan-{j}") for a in accounts for j in range(64)]
    service = runtime(accounts, [configured("paris", "a")], [spec("paris", linked=True)], loans)
    service.identities = [NS(identity_id="alice")]
    service.current_identity = service.identities[0]
    original = module._loan_matches_scope
    calls = []
    def match(loan, bound):
        calls.append(True)
        return original(loan, bound)
    monkeypatch.setattr(module, "_loan_matches_scope", match)
    result = read(service, Scope(Kind.ALL))
    assert result.observed_loans == 1024
    assert len(calls) == 1024  # previously 16 * 1024 in the bridge alone
