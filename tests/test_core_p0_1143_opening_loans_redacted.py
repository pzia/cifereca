"""P0 #1143: opening loan sync never persists provider exception bodies.

Real LibraryService and SQLite; provider fetches are synthetic and no user
credentials, ADEPT actions or network calls are performed.
"""
from __future__ import annotations

import json
import logging

import pytest
from types import SimpleNamespace as NS

from cifereca.core import sync_coordination
from tests.synthetic_loan_inventory import attach_opening_loan_reader
from tests.test_core_p0_1346_opening_source_isolation import _accounts, _state
from tests.test_sync_state_contract import _service


PRIVATE = "https://private.invalid/LOAN/reader.acsm?auth=SECRET_OPENING_LOANS"


def test_opening_exception_is_safe_in_log_export_and_sqlite(tmp_path, monkeypatch, caplog):
    service = _service(tmp_path)
    try:
        paris, kobo, numilog = _accounts(service)
        calls = []
        attach_opening_loan_reader(service, lambda _account, **_kw: [])
        original = sync_coordination._sync_loan_inventory_observation

        # The coordinator's public logging boundary must sanitize even an
        # unexpected exception. The ABI's dedicated raw TRACE is separate.
        def loans(owner, account, session, *, scope):
            calls.append(account.provider_id)
            if account is paris:
                raise RuntimeError(PRIVATE)
            return original(owner, account, session, scope=scope)
        monkeypatch.setattr(sync_coordination, "_sync_loan_inventory_observation", loans)
        with caplog.at_level(logging.INFO, logger="cifereca"):
            result = service.opening_sync()

        default = next(row for row in result["identities"]
                       if row["identity_id"] == "default")
        assert default["status"] == "partial"
        persisted = service.storage.latest_sync_run("default")
        assert persisted["detail"]["provider_errors"] == [{"code": "loan_source_failed"}]
        assert _state(service, paris)["status"] == "failed"
        assert _state(service, kobo)["status"] == "success"
        assert _state(service, numilog)["status"] == "success"
        assert calls == ["kobo", "paris", "numilog"]
        visible = (json.dumps(result) + json.dumps(persisted)
                   + service.diagnostics.text("test") + caplog.text)
        assert "SECRET_OPENING_LOANS" not in visible
        assert "private.invalid" not in visible
        assert "Traceback (most recent call last)" not in caplog.text
        assert "TRACE loans sync error code=loan_source_failed" in caplog.text
    finally:
        service.close()


def test_partial_upstream_errors_are_counted_without_exporting_raw_error_fields(
    tmp_path, monkeypatch, caplog,
):
    service = _service(tmp_path)
    try:
        paris, kobo, numilog = _accounts(service)
        service._sessions[service._session_key("paris", paris.credential_id)] = NS(
            provider_id="paris", credential_id=paris.credential_id,
            connected=True,
            capabilities=NS(loans=True),
            last_loan_errors=[
                {"upstream": PRIVATE, "error": PRIVATE},
                {"upstream": PRIVATE, "error": PRIVATE},
            ],
        )
        attach_opening_loan_reader(service, lambda account, force=False: [],
                                   typed=lambda a: a.provider_id != "paris")
        with caplog.at_level(logging.INFO, logger="cifereca"):
            result = service.opening_sync()
        default = next(row for row in result["identities"]
                       if row["identity_id"] == "default")
        # A partially responding Paris source is partial even with zero rows;
        # the other account remains successful and provider details stay closed.
        assert default["status"] == "partial"
        assert _state(service, paris)["status"] == "partial"
        assert _state(service, kobo)["status"] == "success"
        assert service.storage.latest_sync_run("default")["detail"]["provider_errors"] == [
            {"code": "loan_legacy_unverified"},
        ]
        visible = json.dumps(result) + json.dumps(
            service.storage.latest_sync_run("default")) + caplog.text
        assert PRIVATE not in visible
        assert "loan_legacy_unverified" in caplog.text
        assert all("paris-private" not in line for line in caplog.text.splitlines()
                   if "TRACE loans sync" in line)
    finally:
        service.close()


def test_adept_profile_read_failure_is_a_closed_diagnostic(tmp_path, monkeypatch):
    service = _service(tmp_path)
    try:
        def fail_lookup():
            raise RuntimeError(PRIVATE)
        service.storage.adept_profile_binding_set("identity", "default", "profile-bound")
        monkeypatch.setattr(service, "kobo_profiles", fail_lookup)
        monkeypatch.setattr(service, "_kobo_adapter", lambda: (_ for _ in ()).throw(
            AssertionError("opening sync must not probe provider runtime")
        ), raising=False)
        result = service.opening_sync()
        assert result["identities"]
        rows = [
            row for row in service.diagnostics.snapshot()
            if row["operation"] == "profile list for dashboard"
        ]
        assert len(rows) == 1
        assert rows[0]["detail"] == {"code": "adept_profile_lookup_failed"}
        assert PRIVATE not in service.diagnostics.text("test")
    finally:
        service.close()


def test_opening_dashboard_resolves_bound_adept_profile_per_identity(tmp_path, monkeypatch):
    service = _service(tmp_path)
    try:
        service.storage.adept_profile_binding_set("identity", "default", "profile-A")
        service.storage.adept_profile_binding_set("identity", "alex", "profile-B")
        calls = []

        def scoped(identity_id, *, profile_name):
            calls.append((identity_id, profile_name))
            return [{
                "profile_id": profile_name,
                "name": "safe-" + identity_id,
                "provisioning": {"acsm_fetch_ready": True},
            }]

        monkeypatch.setattr(service, "adept_profiles_for_identity", scoped)
        monkeypatch.setattr(service, "kobo_profiles", lambda: (
            pytest.fail("global profile enumeration must not occur")
        ))
        result = service.opening_sync()
        by_identity = {row["identity_id"]: row for row in result["identities"]}
        assert calls == [("default", "profile-A"), ("alex", "profile-B")]
        assert by_identity["default"]["adept_profile_id"] == "profile-A"
        assert by_identity["default"]["adept_profile_name"] == "safe-default"
        assert by_identity["alex"]["adept_profile_id"] == "profile-B"
        assert by_identity["alex"]["adept_profile_name"] == "safe-alex"
    finally:
        service.close()


def test_opening_dashboard_missing_scoped_profile_never_uses_other_identity(tmp_path, monkeypatch):
    service = _service(tmp_path)
    try:
        service.storage.adept_profile_binding_set("identity", "default", "profile-A")
        monkeypatch.setattr(service, "adept_profiles_for_identity",
                            lambda identity_id, *, profile_name: [])
        monkeypatch.setattr(service, "kobo_profiles", lambda: (
            pytest.fail("no global profile fallback")
        ))
        result = service.opening_sync()
        by_identity = {row["identity_id"]: row for row in result["identities"]}
        assert by_identity["default"]["adept_attention"] == "profile_missing"
        assert by_identity["default"]["adept_profile_id"] == "profile-A"
        assert "adept_provisioning" not in by_identity["alex"]
    finally:
        service.close()


def test_unbound_opening_sync_never_queries_adept_provider(tmp_path, monkeypatch):
    service = _service(tmp_path)
    try:
        calls = []
        def forbidden(*_args, **_kwargs):
            calls.append("profile_or_runtime")
            raise AssertionError("unbound identity must not trigger ADEPT runtime")
        monkeypatch.setattr(service, "_kobo_adapter", forbidden, raising=False)
        monkeypatch.setattr(service, "kobo_profiles", forbidden)
        result = service.opening_sync()
        assert result["identities"]
        assert calls == []
    finally:
        service.close()


def test_identity_level_failure_keeps_safe_persistent_cause_and_other_identity(
    tmp_path, monkeypatch,
):
    service = _service(tmp_path)
    try:
        paris, kobo, numilog = _accounts(service)
        calls = []

        def read(account, **_kw):
            calls.append(account.provider_id)
            return []

        attach_opening_loan_reader(service, read)
        original = service._persist_active_loans
        def failure_for_first(identity_id, loans):
            if identity_id == "default":
                raise OSError(PRIVATE)
            return original(identity_id, loans)
        monkeypatch.setattr(service, "_persist_active_loans", failure_for_first)
        result = service.opening_sync()
        by_identity = {row["identity_id"]: row for row in result["identities"]}
        assert by_identity["default"]["status"] == "failed"
        assert by_identity["default"]["error"] == "opening_sync_failed"
        assert by_identity["default"]["identity_failure_phase"] == "loan_persistence"
        assert by_identity["default"]["identity_failure_category"] == "os_error"
        assert by_identity["alex"]["status"] == "success"
        assert "identity_failure_phase" not in by_identity["alex"]
        assert calls == ["kobo", "paris", "numilog"]
        assert _state(service, paris)["status"] == _state(service, kobo)["status"] == "failed"
        assert _state(service, numilog)["status"] == "success"
        row = service.storage.latest_sync_run("default")
        assert row["detail"]["error"] == "opening_sync_failed"
        assert row["detail"]["identity_failure_phase"] == "loan_persistence"
        assert row["detail"]["identity_failure_category"] == "os_error"
        assert PRIVATE not in json.dumps(row) + json.dumps(result)
    finally:
        service.close()
