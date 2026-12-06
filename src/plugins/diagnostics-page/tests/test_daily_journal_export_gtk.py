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
    host.window = window
    page = plugin._build(host)
    dispatcher = PageLifecycleDispatcher(lambda: True, pytest.fail)
    dispatcher.context_changed("alpha", None)
    assert dispatcher.mount("diagnostics", page)
    dispatcher.show("diagnostics")
    window.set_child(page)
    window.present()
    try:
        spin_until(page.get_mapped)
        stack = next(node for node in walk(page)
                     if isinstance(node, Gtk.Stack) and node.get_name() == "diagnostics-sections")
        stack.set_visible_child_name("capture")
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
        stack.set_visible_child_name("journals")
        assert results.get_text() == ""
    finally:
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
