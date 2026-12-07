"""P0 #1127: live Diagnostics Settings snapshots without GTK/provider side effects."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from cifereca.gui import settings_diagnostics_refresh_controller as controller

from cifereca.gui.settings_diagnostics_refresh_controller import read_settings_support_report


@pytest.fixture(autouse=True)
def _fake_canonical_broker(monkeypatch):
    monkeypatch.setattr(
        controller, "DiagnosticsBrokerImpl",
        lambda service: NS(snapshot=service._journal_snapshot),
    )


ROOT = Path(__file__).resolve().parents[1] / "src/cifereca/gui"
OWNER = ROOT / "settings_diagnostics_refresh_controller.py"
MAIN = ROOT / "main_window.py"


def plugin(name, *, attention, id=None, technical=None):
    return {"plugin_id": id or name, "display_name": name,
            "state": "error" if attention else "ready", "enabled": True,
            "reason_code": technical or ""}


def make_context(*, ready=1, attention=0, rows=(), paris_url=True):
    calls = []
    lifetime = NS(alive=True)
    config = NS(get=lambda key: "https://config.example.invalid")
    if paris_url:
        config.paris_base_url = lambda: "https://paris.example.invalid"
    host = NS(
        _closed=False, plugin_manager=object(),
        diagnostics=NS(text=lambda *_: (_ for _ in ()).throw(
            AssertionError("legacy Diagnostics.text() must not be used"))),
        config=config, covers=NS(stats=lambda: {"covers": 2}),
        history_cover_resolver=NS(stats=lambda: {"history": 3}),
        ui_perf=NS(snapshot=lambda: {"perf": 4}),
        service=NS(provider_diagnostic_state=lambda: {"source": "ready"}),
    )
    host.service._journal_snapshot = lambda: (
        calls.append(("journal", host.service)),
        ({"source": "journal", "event_id": "physical-1", "module": "TEST",
          "operation": "refresh",
          "detail": {"login": "reader@example.invalid", "path": "/tmp/book.epub"}},),
    )[1]
    args = {"page_lifetime": lifetime, "version": "test-version",
            "system_status": lambda manager: (calls.append(("status", manager)),
                {"ready": ready, "attention": attention, "plugins": rows})[1]}
    return host, args, calls


def _inventory(report):
    import json
    return json.loads(next(line.split(": ", 1)[1] for line in report.splitlines()
                           if line.startswith("inventory: ")))


def test_headless_controller_and_settings_builder_delegation():
    source = OWNER.read_text(encoding="utf-8")
    owner = ast.parse(source)
    assert "import gi" not in source and "from .main_window" not in source
    assert any(isinstance(n, ast.FunctionDef)
               and n.name == "read_settings_support_report" for n in owner.body)
    main = ast.parse(MAIN.with_name("settings_diagnostics_actions.py").read_text(encoding="utf-8"))
    builder = next(x for x in main.body if isinstance(x, ast.FunctionDef) and x.name == "bind_settings_diagnostics")
    nested = next(x for x in ast.walk(builder) if isinstance(x, ast.FunctionDef)
                  and x.name == "read_report")
    body = ast.unparse(nested)
    assert "settings_diagnostics_refresh_controller.read_settings_support_report" in body
    assert "page_lifetime=page_lifetime" in body
    refresh = next(x for x in ast.walk(builder) if isinstance(x, ast.FunctionDef)
                   and x.name == "refresh_controls")
    assert "read_settings_support_report" not in ast.unparse(refresh)


def test_disposed_settings_page_prevents_status_and_render():
    host, args, calls = make_context()
    args["page_lifetime"].alive = False
    assert read_settings_support_report(host, **args) is None
    assert calls == []


def test_closed_window_prevents_status_and_render_even_with_live_lifetime():
    host, args, calls = make_context()
    host._closed = True
    assert read_settings_support_report(host, **args) is None
    assert calls == []


def test_empty_inventory_reports_counts_without_leaking_sources():
    host, args, calls = make_context(ready=5)
    report = read_settings_support_report(host, **args)
    assert _inventory(report) == {"ready": 5, "attention": 0, "plugins": []}
    assert "Source: journal canonique local" in report
    assert "reader@example.invalid" not in report
    assert '"login": "login-' in report
    assert [x[0] for x in calls] == ["status", "journal"]


def test_full_inventory_retains_attention_order_ids_and_technical_details():
    host, args, calls = make_context(ready=1, attention=2, rows=(
        plugin("Source", attention=False, id="ready"),
        plugin("Paris", attention=True, id="provider-paris", technical="missing_dependency"),
        plugin("Kobo", attention=True, id="provider-kobo"),
    ))
    inventory = _inventory(read_settings_support_report(host, **args))
    assert inventory["ready"] == 1 and inventory["attention"] == 2
    rows = inventory["plugins"]
    assert [row["plugin_id"] for row in rows] == ["provider-kobo", "provider-paris", "ready"]
    assert [row["attention"] for row in rows] == [True, True, False]
    assert "missing_dependency" in rows[1]["technical"]
    assert rows[0]["state_label"] == "Erreur"
    assert rows[2]["state_label"] == "Prêt"
    assert rows[1]["summary"]
    assert [x[0] for x in calls] == ["status", "journal"]


def test_report_is_rebuilt_on_demand_without_cached_projection():
    host, args, calls = make_context(rows=(plugin("Source", attention=True),))
    old = read_settings_support_report(host, **args)
    host.covers.stats = lambda: {"covers": 99}
    new = read_settings_support_report(host, **args)
    assert 'cover_pipeline: {"covers": 2}' in old
    assert 'cover_pipeline: {"covers": 99}' in new
    assert [event[0] for event in calls].count("status") == 2


def test_report_preserves_existing_provenance_performance_and_provider_state():
    host, args, calls = make_context()
    report = read_settings_support_report(host, **args)
    assert report.startswith("cifereca vtest-version")
    for snippet in (
        'transport: "httpx local direct"',
        'ui: "GTK4/libadwaita"',
        'cover_pipeline: {"covers": 2}',
        'history_cover_search: {"history": 3}',
        'ui_performance: {"perf": 4}',
        'providers: {"source": "ready"}',
        '"event_id": "physical-1"',
        '"login": "login-',
        '"path": "/tmp/book.epub"',
    ):
        assert snippet in report
    assert [event[0] for event in calls] == ["status", "journal"]


def test_generic_settings_preview_never_reads_legacy_paris_endpoint():
    """Unknown providers work even when no legacy Config API is available."""
    host, args, calls = make_context(paris_url=False)

    class NoLegacyConfig:
        def __getattribute__(self, name):
            raise AssertionError("Settings preview queried legacy config: " + name)

    host.config = NoLegacyConfig()
    report = read_settings_support_report(host, **args)
    assert "base_url:" not in report
    assert 'providers: {"source": "ready"}' in report
    assert [event[0] for event in calls] == ["status", "journal"]


def test_no_plugin_activation_or_background_job_in_refresh_path():
    host, args, calls = make_context()
    host.run_kobo_backup = lambda **_: (_ for _ in ()).throw(AssertionError("backup"))
    host.reconnect_sources = lambda: (_ for _ in ()).throw(AssertionError("reconnect"))
    host.runner = NS(submit=lambda *_: (_ for _ in ()).throw(AssertionError("task")))
    report = read_settings_support_report(host, **args)
    assert [event[0] for event in calls] == ["status", "journal"]


def test_settings_preview_reads_single_physical_journal_without_memory(
    tmp_path, monkeypatch,
):
    from cifereca.brokers import DiagnosticsBrokerImpl as RealBroker

    journal = tmp_path / "cifereca.log"
    journal.write_text(
        '2026-10-25 13:20:00,123 INFO cifereca [MainThread] DIAG_JSON '
        '{"schema_version":1,"category":"LOAN","operation":"import_acsm",'
        '"status":"error","message":"import failed","detail":'
        '{"login":"alice@example.org","password":"VISIBLE",'
        '"token":"KEEP","path":"/home/alice/book.epub"}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(controller, "DiagnosticsBrokerImpl", RealBroker)
    monkeypatch.setattr("cifereca.paths.log_file", lambda: journal)
    host, args, _calls = make_context()
    report = read_settings_support_report(host, **args)
    assert '"operation": "import_acsm"' in report
    assert "alice@example.org" not in report
    assert '"password": "mot-de-passe-' in report
    assert '"login": "login-' in report
    for value in ("KEEP", "/home/alice/book.epub"):
        assert value in report
    assert '"event_id":' in report

    # The physical source remains unchanged; only the GTK rendering differs.
    from cifereca.core.diagnostic_journal import query_journal
    physical, = query_journal(journal)["events"]
    assert physical["detail"]["login"] == "alice@example.org"
    assert physical["detail"]["password"] == "VISIBLE"


def test_settings_preview_reports_journal_failure_without_memory_fallback(monkeypatch):
    class FailedBroker:
        def __init__(self, service):
            self.service = service

        def snapshot(self):
            raise OSError("private path should not be displayed")

    monkeypatch.setattr(controller, "DiagnosticsBrokerImpl", FailedBroker)
    host, args, _calls = make_context()
    report = read_settings_support_report(host, **args)
    assert "Lecture du journal indisponible : OSError" in report
    assert "private path should not be displayed" not in report
