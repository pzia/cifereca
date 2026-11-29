"""#8478: attribute actual opening outcomes without exporting account keys."""
import json
from types import SimpleNamespace as NS

from cifereca.core import sync_coordination
from cifereca.core.public_provider_diagnostics import registered_public_provider_id
from tests.synthetic_loan_inventory import attach_opening_loan_reader
from tests.test_core_p0_1346_opening_source_isolation import _accounts
from tests.test_sync_state_contract import _service


def test_opening_source_receipt_uses_existing_reads_and_preserves_partial(tmp_path, monkeypatch):
    service = _service(tmp_path)
    try:
        paris, kobo, numilog = _accounts(service)
        calls = []

        def read(account, *, force=False):
            calls.append(account.provider_id)
            if account is paris:
                raise RuntimeError("PRIVATE_CREDENTIAL_URL")
            return []

        attach_opening_loan_reader(service, read, typed=lambda account: account is not numilog)
        # Registry is deliberately empty in this synthetic Core fixture.
        # The receipt must not invent provider IDs when registration is absent.
        result = service.opening_sync()
        rows = {r["identity_id"]: r for r in result["identities"]}
        assert calls == ["kobo", "paris", "numilog"]
        assert rows["default"]["status"] == "partial"
        assert rows["alex"]["status"] == "partial"
        assert rows["alex"]["errors"] == 0  # legacy coverage is not a transport failure
        expected = {
            "default": [
                {"provider_id": registered_public_provider_id(service.registry, paris.provider_id),
                 "status": "failed", "reasons": ["loan_source_failed"], "count": 1},
                {"provider_id": registered_public_provider_id(service.registry, kobo.provider_id),
                 "status": "success", "reasons": [], "count": 1},
            ],
            "alex": [
                {"provider_id": registered_public_provider_id(service.registry, numilog.provider_id),
                 "status": "partial", "reasons": ["loan_legacy_unverified"], "count": 1},
            ],
        }
        for owner, items in expected.items():
            receipt = rows[owner]["source_phase_outcomes"]
            assert receipt == {"items": sorted(items, key=lambda x: (x["provider_id"], x["status"], x["reasons"])), "truncated": 0}
            assert service.storage.latest_sync_run(owner)["detail"]["source_phase_outcomes"] == receipt
            raw = json.dumps(receipt)
            for secret in ("PRIVATE_CREDENTIAL_URL", "paris-private", "kobo-private", "numilog-private",
                           "borrower", "shopper"):
                assert secret not in raw
    finally:
        service.close()


def test_receipt_aggregates_only_registered_provider_slugs_and_closed_outcomes():
    accounts = [
        NS(provider_id="paris", source="SECRET_A"),
        NS(provider_id="paris", source="SECRET_B"),
        NS(provider_id="kobo", source="SECRET_C"),
        NS(provider_id="private-token", source="SECRET_D"),
        NS(provider_id="missing", source="SECRET_E"),
    ]
    owner = NS(registry=NS(maybe_get=lambda key: NS(descriptor=NS(id=key))
                           if key in {"paris", "kobo", "private-token"} else None),
               sync_source_id=lambda account: account.source)
    result = sync_coordination._opening_source_phase_outcomes(
        owner, accounts, {"SECRET_A": "partial", "SECRET_B": "partial",
                          "SECRET_C": "success", "SECRET_D": "failed", "SECRET_E": "failed"},
        {"SECRET_A": {"canonical_pending", "loan_legacy_unverified"},
         "SECRET_B": {"loan_legacy_unverified", "canonical_pending"},
         "SECRET_D": {"loan_source_failed"}, "SECRET_E": {"loan_source_failed"}},
        ["paris", "missing"],
    )
    assert result == {"items": [
        {"provider_id": "kobo", "status": "success", "reasons": [], "count": 1},
        {"provider_id": "paris", "status": "failed", "reasons": ["connection_unavailable"], "count": 1},
        {"provider_id": "paris", "status": "partial", "reasons": ["canonical_pending", "loan_legacy_unverified"], "count": 2},
        {"provider_id": "source_inconnue", "status": "failed", "reasons": ["connection_unavailable"], "count": 1},
        {"provider_id": "source_inconnue", "status": "failed", "reasons": ["loan_source_failed"], "count": 2},
    ], "truncated": 0}
    assert "SECRET_" not in json.dumps(result) and "private-token" not in json.dumps(result)


def test_source_receipt_truncation_is_explicit_and_never_drops_counts_silently():
    providers = [f"source{i}" for i in range(70)]
    accounts = [NS(provider_id=pid, source=pid) for pid in providers]
    owner = NS(registry=NS(maybe_get=lambda key: NS(descriptor=NS(id=key))),
               sync_source_id=lambda account: account.source)
    result = sync_coordination._opening_source_phase_outcomes(
        owner, accounts, {pid: "success" for pid in providers}, {}, [],
    )
    assert len(result["items"]) == 64
    assert result["truncated"] == 6
    assert sum(row["count"] for row in result["items"]) + result["truncated"] == len(accounts)
