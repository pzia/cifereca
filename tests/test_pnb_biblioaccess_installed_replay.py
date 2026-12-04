"""Real BiblioAccess parser through the existing scoped replay worker."""
from contextlib import nullcontext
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
    record = SimpleNamespace(
        descriptor=SimpleNamespace(id=provider, type="provider.library", version="test"),
        package=SimpleNamespace(root=root, sha256="test",
                                manifest=SimpleNamespace(package=SimpleNamespace(version="test"))),
        enabled=True, state="ready", service=plugin)
    manager = SimpleNamespace(_records={provider: record}, hold_descriptive_lifecycle=nullcontext)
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
        http_trace.build_http_trace_zip(snapshot))
    if expected == "unknown":
        assert result == {"outcome": "unknown"}
    else:
        assert result == {"outcome": "equal", "observed_version": "test",
                          "replay_version": "test", "rows": count,
                          "empty_attested": count == 0}
