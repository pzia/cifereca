"""#8478: attribute actual opening outcomes without exporting account keys."""
import json
import logging
from types import SimpleNamespace as NS

import pytest

from cifereca import logging_utils
from cifereca.core import sync_coordination
from cifereca.core.diagnostic_journal import query_journal
from cifereca.core.diagnostic_source_sync import CANONICAL_EXECUTION_STATUSES
from cifereca.core.public_provider_diagnostics import registered_public_provider_id
from cifereca.diagnostic_task_context import diagnostic_task_scope
from tests.synthetic_loan_inventory import attach_opening_loan_reader
from tests.test_core_p0_1346_opening_source_isolation import _accounts
from tests.test_sync_state_contract import _service


def test_opening_source_receipt_uses_existing_reads_and_preserves_partial(tmp_path, monkeypatch, caplog):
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
        def fail_mirror():
            raise RuntimeError("synthetic mirror failure after identity persistence")

        monkeypatch.setattr(service, "mirror_personal_libraries", fail_mirror)
        with caplog.at_level(logging.INFO, logger="cifereca"):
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
        formatter = logging_utils.CanonicalEventFormatter(
            "%(asctime)s %(levelname)s %(name)s [%(threadName)s] %(message)s"
        )
        canonical = [record for record in caplog.records
                     if getattr(record, "_cifereca_journal_payload", {}).get("operation")
                     == "opening sync identity"]
        journal_path = tmp_path / "cifereca.log"
        journal_path.write_text("\n".join(formatter.format(record) for record in canonical) + "\n")
        assert len(canonical) == 2
        assert result["catalog_mirror"]["status"] == "failed"
        terminal, = [record._cifereca_journal_payload for record in caplog.records
                     if getattr(record, "_cifereca_journal_payload", {}).get("operation")
                     == "opening sync mission"]
        assert terminal["status"] == "returned"
        mission_ref = terminal["detail"]["mission_ref"]
        assert mission_ref.startswith("opening:") and len(mission_ref) == 40
        assert terminal["detail"]["identity_counts"] == {
            "success": 0, "partial": 2, "failed": 0, "cancelled": 0, "unknown": 0,
        }
        assert terminal["detail"]["mirror_status"] == "failed"
        assert terminal["detail"]["adept_coverage"] == "not_attested"
        assert "task_ref" not in terminal
        for owner, items in expected.items():
            receipt = rows[owner]["source_phase_outcomes"]
            assert receipt == {"items": sorted(items, key=lambda x: (x["provider_id"], x["status"], x["reasons"])), "truncated": 0}
            persisted = service.storage.latest_sync_run(owner)
            assert persisted["detail"]["source_phase_outcomes"] == receipt
            event, = query_journal(journal_path, search=persisted["sync_run_id"])["events"]
            assert event["status"] == "partial"
            assert "task_ref" not in event
            assert event["detail"] == {
                "schema_version": 1,
                "operation_kind": "opening_sync",
                "phase": "identity_persisted",
                "run_ref": persisted["sync_run_id"],
                "mission_ref": mission_ref,
                "scope_kind": "identity_run",
                "identity_id": owner,
                "account_scope": "not_attested",
                "source_receipt_coverage": "retained_groups",
                "source_phase_outcomes": receipt,
            }
            raw = json.dumps(receipt)
            for secret in ("PRIVATE_CREDENTIAL_URL", "paris-private", "kobo-private", "numilog-private",
                           "borrower", "shopper"):
                assert secret not in raw
    finally:
        service.close()


def test_opening_identity_receipt_requires_final_persistence(tmp_path, monkeypatch, caplog):
    service = _service(tmp_path)
    original_put = service.storage.sync_run_put

    def fail_final_put(row):
        if row.get("finished_at") is not None:
            raise RuntimeError("synthetic final persistence failure")
        return original_put(row)

    monkeypatch.setattr(service.storage, "sync_run_put", fail_final_put)
    try:
        with caplog.at_level(logging.INFO, logger="cifereca"), pytest.raises(
            RuntimeError, match="synthetic final persistence failure"
        ):
            service.opening_sync()
        assert not any(getattr(record, "_cifereca_journal_payload", {}).get("operation")
                       == "opening sync identity" for record in caplog.records)
        terminal, = [record._cifereca_journal_payload for record in caplog.records
                     if getattr(record, "_cifereca_journal_payload", {}).get("operation")
                     == "opening sync mission"]
        assert terminal["status"] == "failed"
        assert terminal["detail"]["identity_coverage"] == "unknown"
        assert "identity_counts" not in terminal["detail"]
        assert sync_coordination._OPENING_MISSION_REF.get() is None
    finally:
        service.close()


def test_opening_identity_receipt_preserves_observed_counts_and_worker_reference(caplog):
    logger = logging.getLogger("cifereca")
    run_id = "sync:" + "a" * 32
    execution = dict.fromkeys(CANONICAL_EXECUTION_STATUSES, 0)
    execution.update(present_attested=552, skipped_archived=5)
    sources = {"items": [], "truncated": 6}
    with diagnostic_task_scope():
        sync_coordination._record_opening_identity_receipt(
            logger, run_id=run_id, identity_id="alpha", status="partial",
            detail={"canonical_execution": execution, "source_phase_outcomes": sources},
        )
        sync_coordination._record_opening_identity_receipt(
            logger, run_id="sync:" + "b" * 32, identity_id="beta", status="partial",
            detail={"canonical_execution": {"present_attested": 0}},
        )
    receipts = [record._cifereca_journal_payload for record in caplog.records
                if getattr(record, "_cifereca_journal_payload", None)]
    first, second = receipts
    assert first["task_ref"] == second["task_ref"]
    assert first["task_ref"] != run_id
    assert first["detail"]["source_receipt_coverage"] == "truncated"
    assert first["detail"]["source_phase_outcomes"] == sources
    assert first["detail"]["canonical_execution"] == execution
    assert second["detail"]["source_receipt_coverage"] == "unknown"
    assert "source_phase_outcomes" not in second["detail"]
    assert "canonical_execution" not in second["detail"]


def test_opening_identity_receipt_failure_leaves_persisted_result(tmp_path, monkeypatch):
    service = _service(tmp_path)
    observed = []

    def fail_observer(_logger, *, run_id, identity_id, status, detail):
        persisted = service.storage.latest_sync_run(identity_id)
        observed.append((run_id, status, persisted["sync_run_id"], persisted["status"]))
        raise RuntimeError("synthetic journal failure")

    monkeypatch.setattr(sync_coordination, "_record_opening_identity_receipt", fail_observer)
    try:
        result = service.opening_sync()
        assert len(observed) == len(result["identities"]) == 2
        for (run_id, status, persisted_id, persisted_status), identity in zip(observed, result["identities"]):
            assert run_id == persisted_id
            assert status == persisted_status == identity["status"]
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



def test_opening_mission_terminal_is_bounded_and_never_promotes_return(caplog):
    with caplog.at_level(logging.INFO, logger="cifereca"), diagnostic_task_scope():
        sync_coordination._record_opening_mission_terminal(
            "opening:" + "a" * 32, deep=True, status="returned",
            result={"identities": [{"status": "success", "identity_id": "PRIVATE_ID"},
                                   {"status": ["PRIVATE_STATUS"]}],
                    "catalog_mirror": {"status": "PRIVATE_MIRROR"},
                    "library_projection_complete": False, "private": "PRIVATE_EXTRA"},
        )
        sync_coordination._record_opening_mission_terminal(
            "opening:" + "b" * 32, deep=False, status="returned",
            result={"identities": [{"status": "success"}] * 65},
        )
        sync_coordination._record_opening_mission_terminal(
            "opening:" + "c" * 32, deep=False, status="cancelled",
        )
    first, second, third = [record._cifereca_journal_payload for record in caplog.records
                           if getattr(record, "_cifereca_journal_payload", {}).get("operation")
                           == "opening sync mission"]
    assert first["status"] == second["status"] == "returned"
    assert first["detail"]["identity_counts"]["success"] == 1
    assert first["detail"]["identity_counts"]["unknown"] == 1
    assert first["detail"]["mirror_status"] == "unknown"
    assert first["detail"]["library_projection_complete"] is False
    assert first["detail"]["adept_coverage"] == "not_attested"
    assert first["task_ref"] == second["task_ref"] == third["task_ref"]
    assert "PRIVATE_" not in json.dumps([first, second, third])
    assert second["detail"]["identity_coverage"] == "unknown"
    assert "identity_counts" not in second["detail"]
    assert third["status"] == "cancelled"


def test_opening_mission_terminal_observer_failure_is_nonfatal(monkeypatch):
    from cifereca import diagnostics
    calls = []
    def fail(*args, **kwargs):
        calls.append(args[:3])
        raise RuntimeError("synthetic journal failure")
    monkeypatch.setattr(diagnostics, "_core_journal_record", fail)
    assert sync_coordination._record_opening_mission_terminal(
        "opening:" + "a" * 32, deep=False, status="failed",
    ) is None
    assert calls == [("SYNC", "opening sync mission", "failed")]
