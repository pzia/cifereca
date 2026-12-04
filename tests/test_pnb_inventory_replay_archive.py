"""Separate archive inventory proof: no enriched equality or implicit fallback."""
import importlib
from threading import RLock
from cifereca.plugins.manager import PluginManager, _RuntimeRecord, InstalledPackage
from cifereca.plugins.manifest import load_manifest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
from base64 import b64encode
import json

import httpx
import pytest

from cifereca import http_trace
from cifereca.core.provider_health_replay import (
    loan_snapshot_digest, loan_inventory_digest_v1, projection_digest,
    replay_archived_observation, _run_isolated_replay, ReplayUnavailable,
)
from cifereca.diagnostic_task_context import diagnostic_task_scope, diagnostic_task_reference
from cifereca.plugin_api import Account, Loan, LoanInventoryScope, LoanInventorySnapshot, LoanBranchCoverage
from cifereca.plugin_api.capture_vault import CaptureScope


ROOT = Path(__file__).resolve().parents[1] / "src/plugins/provider-paris"
MODULES = ("cifereca_paris_scraping_loans", "cifereca_paris_health_replay")
BASE = "https://bibliotheques.paris.fr/numerique/Portal/Services/UserAccountService.svc/ListLoans"


def account(borrower="linked"):
    return Account(display_name="Fixture", barcode="", unique_id=borrower,
                   provider_id="paris", credential_id="i", identity_id="owner")


def inventory(author, *, partial=False):
    a = account()
    row = Loan(id="loan", provider="DILICOM", medium="digital", record_id="book",
               title="Title", author=author, source_provider="paris",
               source_credential="i", source_account_id=a.unique_id, identity_id="owner")
    return LoanInventorySnapshot(
        scope=LoanInventoryScope.for_account(a), loans=(row,),
        status="partial" if partial else "success",
        branches=(LoanBranchCoverage("dilicom", "digital", "complete", True),
                  LoanBranchCoverage("syracuse", "physical", "complete", True)),
        observed_at="2026-12-03T20:00:00+00:00")


def test_enrichment_changes_only_historical_digest():
    a = account()
    first, second = inventory("Author A"), inventory("Author B")
    assert loan_snapshot_digest(first, a) != loan_snapshot_digest(second, a)
    assert loan_inventory_digest_v1(first, a) == loan_inventory_digest_v1(second, a)
    assert loan_inventory_digest_v1(first, a) == projection_digest(
        (("loan", "book", "Title", "digital"),))
    assert loan_inventory_digest_v1(first, account("other")) is None
    assert loan_inventory_digest_v1(inventory("Author", partial=True), a) is None


@pytest.mark.parametrize("kind,declared,scope_account,expected", (
    ("inventory", True, "linked", "inventory_equal"),
    ("different", True, "linked", "inventory_different"),
    ("legacy", True, "linked", "unknown"),
    ("invalid", True, "linked", "unknown"),
    ("inventory", False, "linked", "unknown"),
    ("inventory", True, "other", "unknown"),
    ("inventory", True, "", "inventory_equal"),
    ("inventory", True, "primary", "inventory_equal"),
))
def test_exact_archived_digest_selection(monkeypatch, kind, declared, scope_account, expected):
    root = ROOT
    monkeypatch.syspath_prepend(str(root))
    plugin = importlib.import_module("cifereca_paris").PLUGIN
    monkeypatch.setattr(type(plugin), "health_replay_loan_inventory_v1", declared)
    provider = plugin.descriptor.id
    manifest = load_manifest(root / "cifereca-plugin.json")
    descriptor = next(d for d in manifest.plugins if d.type == "provider.library")
    package = InstalledPackage(manifest, root, "test")
    record = _RuntimeRecord(descriptor, package, True, descriptor.priority,
                            state="ready", service=plugin)
    manager = object.__new__(PluginManager)
    manager._lifecycle_lock = RLock()
    manager._records = {descriptor.id: record}
    library = SimpleNamespace(
        _source_context_lock=RLock(), _plugin_manager=manager,
        _direct_provider_manager=manager, _virtual_collection_closed=False,
        _attached_direct_providers={provider: (descriptor.id, plugin, "multiple")},
        _provider_plugin_ids={provider: descriptor.id},
        registry=SimpleNamespace(maybe_get=lambda key: plugin if key == provider else None),
    )
    assert descriptor.id != provider
    assert provider == "paris"
    recorded_account = "linked" if scope_account == "other" else scope_account
    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    capture = http_trace.HTTPTraceCapture()
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        for branch, rows in (("DILICOM", [{"Id":"loan", "RecordId":"book", "Title":"Title"}]),
                             ("SYRACUSE", [])):
            url = BASE + "?" + urlencode({"serviceCode":branch, "token":"1796300000000",
                "userUniqueIdentifier":recorded_account, "timestamp":"1796300000000"})
            exchange = capture.begin(httpx.Request("GET", url), "provider.paris")
            exchange.finish_body("request", "complete")
            exchange.response(httpx.Response(200, headers={"content-type":"application/json"}))
            exchange.observe("response", json.dumps({"success":True, "d":{"Loans":rows}}).encode())
            exchange.finish_body("response", "complete")
            exchange.terminal("complete")
    snapshot = capture.snapshot()
    snapshot["session_ref"] = ref
    meta = {"schema":"cifereca.health-observation/1", "capability":"loans",
            "version":"1", "business_digest":loan_snapshot_digest(inventory("Enriched"), account())}
    if kind == "inventory":
        meta["loan_inventory_digest_v1"] = loan_inventory_digest_v1(inventory("Enriched"), account())
    elif kind == "different":
        meta["loan_inventory_digest_v1"] = projection_digest((("loan", "book", "Other title", "digital"),))
    elif kind == "invalid":
        meta["loan_inventory_digest_v1"] = "invalid"
    snapshot["health_observation"] = meta
    result = replay_archived_observation(manager, CaptureScope("paris", "i", scope_account, "owner"),
                                         "loans", ref, http_trace.build_http_trace_zip(snapshot), library=library)
    if expected == "unknown":
        assert result == {"outcome": "unknown"}
    else:
        assert result == {"outcome":expected, "projection":"loan_inventory_v1",
                          "observed_version":"1", "replay_version":descriptor.version, "rows":1}


@pytest.mark.parametrize("operation", ("open('/etc/passwd').read()", "import socket"))
def test_denial_after_consumed_tape(operation):
    # If the forbidden operation were allowed, the tape is already complete
    # and () would be valid: failure cannot be explained by unread entries.
    url = "https://fixture.invalid/read"
    source = ("def parse_projection(capability, read):\n"
              f"    read('GET', {url!r})\n    {operation}\n    return ()\n")
    tape = [("GET", url, 200, "text/plain", b64encode(b"").decode())]
    with pytest.raises(ReplayUnavailable):
        _run_isolated_replay((("fixture_pnb_denial", source),), tape, "loans")
