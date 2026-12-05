"""Real BiblioAccess parser through the existing scoped replay worker."""
from threading import RLock
from cifereca.plugins.manager import PluginManager, _RuntimeRecord, InstalledPackage
from cifereca.plugins.manifest import load_manifest
from pathlib import Path
from types import SimpleNamespace
import importlib

import httpx
import pytest

from cifereca import http_trace
from cifereca.core.provider_health_replay import (
    projection_digest, replay_archived_observation,
)
from cifereca.diagnostic_task_context import (
    diagnostic_task_scope, diagnostic_task_reference,
)
from cifereca.plugin_api.capture_vault import CaptureScope


LOGOUT = '<form id="logoutForm" method="post" action="/1409/Account/LogOff"></form>'
URL = "https://www.biblioaccess.com/1409/Catalog/MyLoans"


def _row(i):
    return (f'<div class="JSProductRow-{i}"><a href="/1409/Catalog/Book/{i+100}">Book</a>'
            f'<p class="titleLoans">Title {i}</p>'
            '<span class="jsDateEnd">08/11/2026 12:30:00</span></div>')


@pytest.mark.parametrize("count,producer,extra,invalid,expected", (
    (0, "provider.biblioaccess", False, False, "equal"),
    (1, "provider.biblioaccess", False, False, "equal"),
    (3, "provider.biblioaccess", False, False, "equal"),
    (1, "provider.other", False, False, "unknown"),
    (1, "provider.biblioaccess", True, False, "unknown"),
    (1, "provider.biblioaccess", False, True, "unknown"),
))
def test_installed_biblioaccess_replay(monkeypatch, count, producer, extra, invalid, expected):
    root = Path(__file__).resolve().parents[1] / "src/plugins/provider-biblioaccess"
    monkeypatch.syspath_prepend(str(root))
    plugin = importlib.import_module("cifereca_biblioaccess").PLUGIN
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
    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    capture = http_trace.HTTPTraceCapture()
    body = LOGOUT + "".join(_row(i) for i in range(1, count+1))
    if invalid:
        body += '<nav class="pagination"></nav>'
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        for url in ([URL, URL] if extra else [URL]):
            exchange = capture.begin(httpx.Request("GET", url), producer)
            exchange.finish_body("request", "complete")
            exchange.response(httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}))
            exchange.observe("response", body.encode("utf-8"))
            exchange.finish_body("response", "complete")
            exchange.terminal("complete")
    rows = tuple(("biblioaccess:1409:" + str(i), str(i+100), f"Title {i}", "")
                 for i in range(1, count+1))
    snapshot = capture.snapshot()
    snapshot["session_ref"] = ref
    snapshot["health_observation"] = {
        "schema": "cifereca.health-observation/1", "capability": "loans",
        "version": "test", "business_digest": projection_digest(rows)}
    result = replay_archived_observation(
        manager, CaptureScope(provider, "i", "a", "owner"), "loans", ref,
        http_trace.build_http_trace_zip(snapshot), library=library)
    if expected == "unknown":
        assert result == {"outcome": "unknown", "reason": (
            "replay_incomplete" if producer != "provider.biblioaccess" else "replay_worker")}
    else:
        assert result == {"outcome": "equal", "observed_version": "test",
                          "replay_version": descriptor.version, "rows": count,
                          "empty_attested": count == 0}
