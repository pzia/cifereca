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
from cifereca.core import provider_health_replay as replay_module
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


@pytest.fixture
def published_paris(monkeypatch):
    root = ROOT
    monkeypatch.syspath_prepend(str(root))
    plugin = importlib.import_module("cifereca_paris").PLUGIN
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
    return manager, library, record, plugin


@pytest.mark.parametrize("kind,declared,scope_account,expected,mutation", (
    ("inventory", True, "linked", "inventory_equal", None),
    ("different", True, "linked", "inventory_different", None),
    ("legacy", True, "linked", "unknown", None),
    ("invalid", True, "linked", "unknown", None),
    ("inventory", False, "linked", "unknown", None),
    ("inventory", True, "other", "unknown", None),
    ("inventory", True, "", "inventory_equal", None),
    ("inventory", True, "primary", "inventory_equal", None),
    ("inventory", True, "", "unknown", "epoch"),
    ("inventory", True, "", "unknown", "publication"),
    ("inventory", True, "", "unknown", "disabled"),
    ("inventory", True, "", "unknown", "registry"),
    ("inventory", True, "", "unknown", "capabilities"),
))
def test_exact_archived_digest_selection(monkeypatch, published_paris, kind, declared, scope_account, expected, mutation):
    manager, library, record, plugin = published_paris
    descriptor = record.descriptor
    monkeypatch.setattr(type(plugin), "health_replay_loan_inventory_v1", declared)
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
    worker_receipts = []
    if mutation is not None:
        real_worker = replay_module._run_isolated_replay

        def worker(*args, **kwargs):
            result = real_worker(*args, **kwargs)
            worker_receipts.append(result)
            if mutation == "epoch":
                library._source_context_epoch = 1
            elif mutation == "publication":
                old = library._attached_direct_providers["paris"]
                library._attached_direct_providers["paris"] = tuple(list(old))
                assert library._attached_direct_providers["paris"] is not old
            elif mutation == "disabled":
                record.enabled = False
            elif mutation == "registry":
                library.registry.maybe_get = lambda key: None
            elif mutation == "capabilities":
                monkeypatch.setattr(type(plugin), "health_replay_capabilities", ("rights",))
            return result

        monkeypatch.setattr(replay_module, "_run_isolated_replay", worker)
    result = replay_archived_observation(manager, CaptureScope("paris", "i", scope_account, "owner"),
                                         "loans", ref, http_trace.build_http_trace_zip(snapshot), library=library)
    if mutation is not None:
        assert worker_receipts == [{"digest": meta["loan_inventory_digest_v1"], "rows": 1}]
    if expected == "unknown":
        assert result["outcome"] == "unknown"
        assert set(result) == {"outcome", "reason"}
        if mutation is not None:
            assert result["reason"] == "replay_context_changed"
        elif kind == "invalid":
            assert result["reason"] in {"replay_invalid", "replay_baseline"}
        else:
            assert result["reason"] == "replay_worker"
    else:
        assert result == {"outcome":expected, "projection":"loan_inventory_v1",
                          "observed_version":"1", "replay_version":descriptor.version, "rows":1}


def test_published_source_preserves_business_identity_and_rejects_revocation(monkeypatch, published_paris):
    from cifereca.core import provider_health_source

    manager, library, record, _ = published_paris
    snapshot = replay_module.snapshot_published_provider_source(manager, library, "paris")
    assert snapshot is not None
    assert snapshot["provider_id"] == "paris"
    assert snapshot["plugin_id"] == record.descriptor.id == "provider.paris"
    assert snapshot["version"] == record.descriptor.version
    assert snapshot["files"]["cifereca-plugin.json"] == (ROOT / "cifereca-plugin.json").read_bytes()
    assert set(name + ".py" for name in MODULES) <= snapshot["files"].keys()
    assert replay_module.snapshot_published_provider_source(manager, library, "provider.paris") is None

    actual_snapshot = provider_health_source.snapshot_provider_source
    calls = []

    def revoked(manager_arg, plugin_id):
        result = actual_snapshot(manager_arg, plugin_id)
        calls.append(plugin_id)
        assert result is not None
        library._provider_plugin_ids.pop("paris")
        return result

    monkeypatch.setattr(provider_health_source, "snapshot_provider_source", revoked)
    assert replay_module.snapshot_published_provider_source(manager, library, "paris") is None
    assert calls == ["provider.paris"]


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
