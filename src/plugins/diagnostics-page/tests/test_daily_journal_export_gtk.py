"""#3649: real GTK4 Diagnostics page, native chooser, real daily ZIP writer.

Uses an isolated synthetic canonical journal and no provider or private data.
Run with Xvfb/GTK4; skip only when a graphical runtime is unavailable.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import stat
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from zipfile import ZipFile

import pytest

gi = pytest.importorskip("gi")
try:
    gi.require_version("Gtk", "4.0")
except ValueError:
    pytest.skip("GTK4 unavailable", allow_module_level=True)
from gi.repository import Gtk, Gio, GLib

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"),
                                reason="real GTK display required")

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "e2e"))
from diagnostics_page_probe import (  # noqa: E402
    Context, Host, ImmediateHandle, SelectionBroker, SelectionTasks,
    walk, reveal_diagnostics_section,
)
import cifereca_diagnostics_page as page_module  # noqa: E402
from cifereca.core.diagnostic_journal_zip import export_daily_journal_zip  # noqa: E402


def spin_until(condition, seconds=8):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        if condition():
            return
        sleep(.01)
    raise AssertionError("GTK event did not complete")


def test_journals_show_opening_identity_scope_and_observed_source_reasons():
    class OpeningBroker(SelectionBroker):
        def events(self, **query):
            self.event_queries.append(dict(query))
            return {"total": 1, "offset": 0, "next_offset": None, "sources": [], "events": [{
                "source": "journal", "module": "SYNC", "operation": "opening sync identity",
                "event_id": "a" * 20, "timestamp": "2026-12-06T10:00:00+00:00",
                "message": "Synchronisation d’ouverture · phase identité partielle",
                "severity": "warning", "status": "partial",
                "detail": {
                    "schema_version": 1, "operation_kind": "opening_sync", "phase": "identity_persisted",
                    "scope_kind": "identity_run", "account_scope": "not_attested", "identity_id": "alpha",
                    "source_receipt_coverage": "truncated",
                    "source_phase_outcomes": {"items": [
                        {"provider_id": "fixture", "status": "partial", "count": 2,
                         "reasons": ["canonical_pending"]},
                    ], "truncated": 1},
                },
            }]}

    Gtk.init()
    host = Host()
    plugin = page_module.DiagnosticsPagePlugin().activate(Context(OpeningBroker(), SelectionTasks()))
    window = Gtk.Window()
    host.window = window
    try:
        page = plugin._build(host)
        window.set_child(page)
        window.present()
        spin_until(page.get_mapped)
        stack = next(node for node in walk(page)
                     if isinstance(node, Gtk.Stack) and node.get_name() == "diagnostics-sections")
        stack.set_visible_child_name("journals")
        refresh = next(node for node in walk(stack.get_visible_child()) if isinstance(node, Gtk.Button)
                       and node.get_tooltip_text() == "Actualiser les journaux sans synchronisation")
        refresh.emit("clicked")

        def group():
            return next((node for node in walk(page) if isinstance(node, Gtk.Expander)
                         and (node.get_label() or "").startswith("SYNC · journal")), None)

        spin_until(group)
        group().set_expanded(True)

        def summary():
            return next((node for node in walk(page) if isinstance(node, Gtk.Label)
                         and node.get_text().startswith("Phase identité persistée")), None)

        spin_until(summary)
        label = reveal_diagnostics_section(summary())
        spin_until(label.get_mapped)
        text = label.get_text()
        assert "portée compte non attestée" in text
        assert "Identité locale · alpha" in text
        assert "fixture · partielle · 2 source(s) · canonical_pending" in text
        assert "1 source(s) omise(s)" in text
        assert any(isinstance(node, Gtk.Expander) and node.get_label() == "Détails expurgés"
                   for node in walk(stack.get_visible_child()))
    finally:
        plugin.deactivate()
        window.close()


def test_diagnostics_exports_uses_only_the_current_mounted_view():
    from cifereca.gui.page_lifecycle_controller import PageLifecycleDispatcher

    calls = []

    class DossierHost(Host):
        def open_agent_dossier(self, view):
            calls.append(("open", view))
            return True

        def dismiss_agent_dossier(self, view):
            calls.append(("dismiss", view))

    Gtk.init()
    host = DossierHost()
    plugin = page_module.DiagnosticsPagePlugin().activate(Context(SelectionBroker(), SelectionTasks()))
    page = plugin._build(host)
    dispatcher = PageLifecycleDispatcher(lambda: True, pytest.fail)
    dispatcher.context_changed("alpha", None)
    assert dispatcher.mount("diagnostics", page)
    button = next(widget for widget in walk(page)
                  if isinstance(widget, Gtk.Button) and widget.get_label() == "Dossier agents…")
    try:
        stack = next(node for node in walk(page)
                     if isinstance(node, Gtk.Stack) and node.get_name() == "diagnostics-sections")
        exports = stack.get_child_by_name("exports")
        for label in ("Exporter le journal brut du jour (ZIP)…", "Exporter tout l’historique (JSON)…"):
            matches = [node for node in walk(page) if isinstance(node, Gtk.Button)
                       and node.get_label() == label]
            assert len(matches) == 1 and matches[0].get_parent() is exports
        button.emit("clicked")
        assert calls == []
        dispatcher.show("diagnostics")
        assert button.get_sensitive() and calls == []
        button.emit("clicked")
        action, first = calls[-1]
        assert action == "open" and first.identity_id == "alpha" and first.is_current()

        dispatcher.show("status")
        button.emit("clicked")
        assert len(calls) == 1 and not first.is_current()
        dispatcher.show("diagnostics")
        assert calls[-1][0] == "dismiss" and calls[-1][1] is first
        button.emit("clicked")
        _, second = calls[-1]
        assert second.is_current() and second.generation != first.generation

        dispatcher.context_changed("beta", None)
        assert calls[-1][0] == "dismiss" and calls[-1][1] is second
        button.emit("clicked")
        _, latest = calls[-1]
        assert latest.identity_id == "beta" and latest.is_current()
        dispatcher.detach("diagnostics")
        assert calls[-1][0] == "dismiss" and calls[-1][1] is latest
        assert not button.get_sensitive()
    finally:
        dispatcher.dispose()
        plugin.deactivate()


def test_capture_catalog_refresh_is_explicit_and_discards_late_results():
    from cifereca.gui.page_lifecycle_controller import PageLifecycleDispatcher
    from x11_input import X11Input

    reads, pending = [], []

    def read_catalog():
        reads.append(True)
        return tuple(SimpleNamespace(producer_id=producer, state="completed",
                                     saved_at="2026-12-05T13:00:00+00:00", payload_bytes=512)
                     for producer in ("ui.page.fixture", "ui.page.other", "ui.page.diagnostics"))

    class CatalogContext(Context):
        def broker(self, name):
            if name == "capture.vault":
                return SimpleNamespace(
                    manual_capture_catalog=read_catalog,
                    archive_http_trace=lambda **_: pytest.fail("implicit archive"),
                )
            return super().broker(name)

    class CatalogHandle:
        def __init__(self, work):
            self.work = work
            self.cancelled = False

        def add_done_callback(self, callback):
            self.callback = callback

        def cancel(self):
            self.cancelled = True

        def complete(self):
            self.value = self.work(None)
            self.callback(self)

        def result(self):
            return self.value

    class CatalogTasks(SelectionTasks):
        def submit(self, fn, *, label, kind):
            if label == "Catalogue des captures":
                handle = CatalogHandle(fn)
                pending.append(handle)
                return handle
            return super().submit(fn, label=label, kind=kind)

    Gtk.init()
    host = Host()
    plugin = page_module.DiagnosticsPagePlugin().activate(CatalogContext(SelectionBroker(), CatalogTasks()))
    window = Gtk.Window()
    window.set_default_size(1200, 780)
    host.window = window
    page = plugin._build(host)
    dispatcher = PageLifecycleDispatcher(lambda: True, pytest.fail)
    dispatcher.context_changed("alpha", None)
    assert dispatcher.mount("diagnostics", page)
    dispatcher.show("diagnostics")
    window.set_child(page)
    window.present()
    device = X11Input()
    try:
        spin_until(page.get_mapped)
        stack = next(node for node in walk(page)
                     if isinstance(node, Gtk.Stack) and node.get_name() == "diagnostics-sections")
        switcher = next(node for node in walk(page) if isinstance(node, Gtk.StackSwitcher))

        def select_tab(title, name):
            tab = next(node for node in walk(switcher) if isinstance(node, Gtk.ToggleButton)
                       and any(isinstance(label, Gtk.Label) and label.get_text() == title
                               for label in walk(node)))
            spin_until(lambda: tab.get_mapped() and tab.get_width() > 0)
            device.click_widget(tab)
            spin_until(lambda: stack.get_visible_child_name() == name)

        select_tab("Captures", "capture")
        assert not pending and not reads
        assert any(isinstance(node, Gtk.Expander) and node.get_label() == "Archives HTTP et preuves de rejeu"
                   for node in walk(stack.get_visible_child()))
        button = next(node for node in walk(page) if isinstance(node, Gtk.Button)
                      and node.get_label() == "Actualiser le catalogue des archives")
        results = button.get_next_sibling()
        assert isinstance(results, Gtk.Label)
        button.emit("clicked")
        first, = pending
        dispatcher.context_changed("beta", None)
        dispatcher.context_changed("alpha", None)
        assert first.cancelled
        button.emit("clicked")
        second = pending[-1]
        assert second is not first
        first.complete()
        while GLib.MainContext.default().iteration(False):
            pass
        assert not button.get_sensitive()
        assert results.get_text() == "Lecture du catalogue…"
        second.complete()
        spin_until(button.get_sensitive)
        assert [line.split(" · ", 1)[0] for line in results.get_text().splitlines()] == [
            "ui.page.fixture", "ui.page.other", "Trace HTTP",
        ]
        select_tab("Journaux", "journals")
        assert results.get_text() == ""
        select_tab("Captures", "capture")
        assert len(pending) == 2
        device.click_widget(button)
        spin_until(lambda: len(pending) == 3)
        third = pending[-1]
        select_tab("Journaux", "journals")
        assert third.cancelled
        select_tab("Captures", "capture")
        assert len(pending) == 3
        device.click_widget(button)
        spin_until(lambda: len(pending) == 4)
        third.complete()
        while GLib.MainContext.default().iteration(False):
            pass
        assert not button.get_sensitive()
        assert results.get_text() == "Lecture du catalogue…"
        pending[-1].complete()
        spin_until(button.get_sensitive)
        assert "Trace HTTP" in results.get_text()
    finally:
        device.close()
        dispatcher.dispose()
        plugin.deactivate()
        window.destroy()


def test_real_gtk_daily_journal_zip_cancel_then_accept(tmp_path, monkeypatch):
    Gtk.init()
    monkeypatch.setattr(page_module, "_readable_raw_export_folder",
                        lambda: str(tmp_path))
    today = datetime.now(ZoneInfo("Europe/Paris"))
    older = today.date() - timedelta(days=1)
    active = tmp_path / "cifereca.log"
    active.write_text(
        f"{older} 12:00:00,000 INFO cifereca [Worker] old-event\n"
        f"{today.date()} 12:00:00,000 ERROR cifereca [Worker] "
        "today-private-token=FAKE\n",
        encoding="utf-8",
    )

    class Broker(SelectionBroker):
        exports = 0
        def export_today_journal_zip(self, destination, *, cancelled=None):
            result = export_daily_journal_zip(
                active, destination, now=today,
                zone_name="Europe/Paris", cancelled=cancelled,
            )
            self.exports += 1
            return str(result)

    class Tasks(SelectionTasks):
        def submit(self, fn, *, label, kind):
            if label == "Export ZIP journal du jour":
                self.calls.append((label, kind))
                return ImmediateHandle(fn(SimpleNamespace(
                    cancelled=lambda: False,
                )))
            return super().submit(fn, label=label, kind=kind)

    broker, tasks, host = Broker(), Tasks(), Host()
    plugin = page_module.DiagnosticsPagePlugin().activate(Context(broker, tasks))
    window = Gtk.Window()
    window.set_default_size(1250, 780)
    host.window = window
    try:
        page = plugin._build(host)
        window.set_child(page)
        window.present()
        spin_until(lambda: page.get_mapped())
        button = next(
            widget for widget in walk(page)
            if isinstance(widget, Gtk.Button)
            and widget.get_label() == "Exporter le journal brut du jour (ZIP)…"
        )
        controller = plugin._daily_journal_export
        assert button.get_sensitive()
        reveal_diagnostics_section(button)
        button.emit("clicked")
        assert controller.chooser is None and broker.exports == 0
        button.emit("clicked")
        chooser = controller.chooser
        assert isinstance(chooser, Gtk.FileChooserNative)
        assert chooser.get_transient_for() is window and chooser.get_modal()
        chooser.emit("response", Gtk.ResponseType.CANCEL)
        assert controller.chooser is None and broker.exports == 0
        assert not list(tmp_path.glob("*.zip"))

        button.emit("clicked")
        button.emit("clicked")
        chooser = controller.chooser
        target = tmp_path / "cifereca-journal-brut-gtk.zip"
        chooser.set_current_name(target.name)
        spin_until(lambda: chooser.get_file() is not None
                   and chooser.get_file().get_path() == str(target))
        chooser.emit("response", Gtk.ResponseType.ACCEPT)
        spin_until(target.exists)
        assert broker.exports == 1
        assert any(str(target) in text and "exporté en ZIP" in text for text in host.toasts)
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        with ZipFile(target) as archive:
            assert archive.testzip() is None
            meta = json.loads(archive.read("manifest.json"))
            raw = json.loads(archive.read("cifereca-journal-brut.json"))
            assert meta["event_count"] == 1
            assert raw["events"][0]["message"] == "today-private-token=FAKE"
            assert meta["date_local"] == today.date().isoformat()
    finally:
        plugin.deactivate()
        window.destroy()


@pytest.mark.parametrize("width", [1280, 1366])
def test_canonical_journal_rotation_search_geometry(tmp_path, width, record_property):
    """Measure canonical lookup separately from GTK delivery, on fixed synthetic logs."""
    from cifereca.core.diagnostic_journal import query_journal

    active = tmp_path / "cifereca.log"
    active.write_text("".join(
        f"2026-10-12 12:{i // 60:02d}:{i % 60:02d},000 INFO cifereca [Worker] active {i}\n"
        for i in range(70)), encoding="utf-8")
    (tmp_path / "cifereca.log.1").write_text("".join(
        f"2026-10-11 12:{i // 60:02d}:{i % 60:02d},000 ERROR cifereca [Worker] rotation-needle {i}\n"
        for i in range(60)), encoding="utf-8")

    class CanonicalBroker(SelectionBroker):
        def __init__(self):
            super().__init__()
            self.receipts = []

        def export_raw_journal(self):
            pytest.fail("implicit raw export")

        def events(self, **query):
            assert query["source"] == "journal"
            start = monotonic()
            result = query_journal(active, **{
                key: query[key] for key in ("search", "module", "severity", "provider_id",
                                            "limit", "offset", "sort_order") if key in query
            })
            self.receipts.append((dict(query), result, (monotonic() - start) * 1000))
            return result

    Gtk.init()
    broker, host = CanonicalBroker(), Host()
    plugin = page_module.DiagnosticsPagePlugin().activate(Context(broker, SelectionTasks()))
    window = Gtk.Window()
    window.set_default_size(width, 900)
    host.window = window
    try:
        page = plugin._build(host)
        window.set_child(page)
        window.present()
        spin_until(page.get_mapped)
        stack = next(node for node in walk(page)
                     if isinstance(node, Gtk.Stack) and node.get_name() == "diagnostics-sections")
        journal = stack.get_child_by_name("journals")
        stack.set_visible_child_name("journals")
        search = next(node for node in walk(journal) if isinstance(node, Gtk.Entry)
                      and node.get_placeholder_text() == "Rechercher dans tous les événements")
        advanced = next(node for node in walk(journal) if isinstance(node, Gtk.Expander)
                        and node.get_label() == "Filtres avancés")
        next_button = next(node for node in walk(journal) if isinstance(node, Gtk.Button)
                           and node.get_label() == "Suivant")
        spin_until(lambda: bool(broker.receipts) and next_button.get_sensitive()
                   and search.get_mapped() and search.get_width() > 0)
        assert broker.receipts[-1][1]["total"] == 130
        assert not advanced.get_expanded()
        assert search.get_mapped()
        assert search.get_width() <= journal.get_width()
        ok, bounds = search.compute_bounds(window)
        assert ok and bounds.get_x() >= 0
        assert bounds.get_x() + bounds.get_width() <= window.get_width()
        record_property("requested_width", width)
        record_property("allocated_width", window.get_width())
        record_property("search_width", search.get_width())
        record_property("search_top", round(bounds.get_y(), 2))

        start = monotonic()
        before = len(broker.receipts)
        search.set_text("rotation-needle")
        spin_until(lambda: len(broker.receipts) > before
                   and broker.receipts[-1][0].get("search") == "rotation-needle"
                   and next_button.get_sensitive())
        query, first, lookup_ms = broker.receipts[-1]
        assert len(broker.receipts) == before + 1
        assert query["offset"] == 0 and first["total"] == 60 and len(first["events"]) == 50
        record_property("canonical_lookup_ms", round(lookup_ms, 2))
        record_property("search_to_delivery_ms", round((monotonic() - start) * 1000, 2))
        start = monotonic()
        before = len(broker.receipts)
        next_button.emit("clicked")
        spin_until(lambda: len(broker.receipts) > before
                   and broker.receipts[-1][0]["offset"] == 50
                   and not next_button.get_sensitive())
        _, second, lookup_ms = broker.receipts[-1]
        assert len(broker.receipts) == before + 1
        assert second["total"] == 60 and len(second["events"]) == 10
        assert not ({row["event_id"] for row in first["events"]}
                    & {row["event_id"] for row in second["events"]})
        record_property("second_lookup_ms", round(lookup_ms, 2))
        record_property("second_delivery_ms", round((monotonic() - start) * 1000, 2))
        assert broker.checks == 0
    finally:
        plugin.deactivate()
        window.destroy()
