"""#4325: cache-only consultation inventory and ABA publication."""
from types import SimpleNamespace as NS
from dataclasses import asdict
from unittest.mock import Mock

from cifereca.models import Account, HistoryItem, Loan
from cifereca.core.consultation_inventory import read_inventory_observations
from cifereca.core.library_projection import _history_cache_key
from cifereca.core.consultation_scope import ConsultationScope, ConsultationKind
from cifereca.gui import consultation_inventory as gui


def _service():
    accounts = {owner: Account(identity_id=owner, credential_id="cred-" + owner)
                for owner in ("a", "b")}
    identities = {owner: NS(identity_id=owner) for owner in accounts}
    def cached(namespace, key):
        owner = next(owner for owner, account in accounts.items()
                     if _history_cache_key(account) == key)
        return [asdict(HistoryItem(
            id="same", provider="paris", medium="physical", record_id="same",
            title="Livre", identity_id=owner, source_credential="cred-" + owner,
            source_account_id="", thumbnail_url="https://private",
        ))]
    return NS(identities=list(identities.values()), identity_by_id=identities.get,
              accounts_for_identity=lambda owner: [accounts[owner]],
              storage=NS(cache_get=Mock(side_effect=cached)),
              refresh_history=Mock(side_effect=AssertionError("provider")),
              refresh_identity_loans=Mock(side_effect=AssertionError("provider")))


def test_history_cache_only_distinct_owners_and_no_private_payload():
    svc = _service()
    rows = read_inventory_observations(svc, members=frozenset({"a", "b", "deleted"}),
                                      viewer="a", kind="history")
    assert [row.owner for row in rows] == ["a", "b"]
    assert len({row.key for row in rows}) == 2
    assert all(not hasattr(row, "thumbnail_url") and not hasattr(row, "source_credential") for row in rows)
    assert svc.storage.cache_get.call_count == 2
    svc.refresh_history.assert_not_called()


def test_history_cache_foreign_owner_is_not_rewritten():
    svc = _service()
    svc.storage.cache_get = Mock(return_value=[asdict(HistoryItem(
        id="same", provider="paris", medium="physical", record_id="same",
        title="Livre", identity_id="a", source_credential="cred-b", source_account_id="",
    ))])
    assert read_inventory_observations(svc, members=frozenset({"b"}),
                                      viewer="a", kind="history") == ()
    svc.refresh_history.assert_not_called()


def test_loan_cache_preserves_source_key_without_action_payload(monkeypatch):
    svc = _service()
    reader = Mock(side_effect=lambda service, owner: (Loan(
        id="same", provider="paris", medium="digital", record_id="same",
        title="Livre", identity_id=owner, source_credential="cred-" + owner,
        source_account_id="", renewable=True, ebook_url="https://private",
    ),))
    monkeypatch.setattr("cifereca.core.consultation_inventory.loan_display_rows", reader)
    rows = read_inventory_observations(svc, members=frozenset({"a", "b"}),
                                      viewer="a", kind="loans")
    assert len(rows) == 2 and rows[0].key != rows[1].key
    assert all(not hasattr(row, "renewable") and not hasattr(row, "ebook_url") for row in rows)
    svc.refresh_identity_loans.assert_not_called()


def test_inventory_aba_discards_old_worker(monkeypatch):
    svc = _service()
    scope = lambda generation: (svc, 0, "a", 0, generation,
                               ConsultationScope(ConsultationKind.ALL), frozenset({"a", "b"}))
    host = NS(service=svc, _library_all_profiles=True,
              loan_page=NS(detail=NS(empty=Mock()), show_rows=Mock()),
              runner=NS(submit=Mock()), _render_loans=Mock())
    live = [scope(1)]
    monkeypatch.setattr(gui, "_library_scope", lambda _: live[0])
    gui.refresh_inventory(host, "loans")
    done = host.runner.submit.call_args.args[2]
    live[0] = scope(3)
    gui.refresh_inventory(host, "loans")
    done(("obsolete",))
    host._render_loans.assert_not_called()
    assert gui._states(host)["loans"]["rows"] == ()
