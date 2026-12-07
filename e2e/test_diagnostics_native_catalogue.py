"""Cross-producer native GTK acceptance, owned by the integration gate."""
from time import monotonic, sleep
from types import SimpleNamespace

from diagnostics_page_probe import Context, Host, SelectionBroker, SelectionTasks, walk
from gi.repository import Gtk, GLib
import cifereca_diagnostics_page as page_module


def spin_until(condition, seconds=8):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        if condition():
            return
        sleep(.01)
    raise AssertionError("GTK condition timed out")


def test_native_manual_catalogue_scope_and_tab_aba(tmp_path):
    """GTK page + real shared vault; never acquire or expose another payload."""
    from cifereca.core.capture_vault_service import CoreCaptureVault
    from cifereca.gui.page_lifecycle_controller import PageLifecycleDispatcher
    from cifereca.plugin_api.capture_vault import CaptureScope

    Gtk.init()
    recorder_id = "ui.page.browser-recorder"
    diagnostics_id = "ui.page.diagnostics"
    allowed = {recorder_id, diagnostics_id}
    manual = CaptureScope()
    private_scope = CaptureScope("fixture", "instance-a", "account-a", "identity-a")
    core = CoreCaptureVault(tmp_path / "vault", tmp_path / "keys",
                            authorize_scope=lambda producer, _scope: producer in allowed)
    plugin = window = dispatcher = None
    try:
        recorder = core.for_plugin(recorder_id)
        diagnostics = core.for_plugin(diagnostics_id)
        browser = recorder.begin(manual, "fixture-browser", consented=True)
        browser.save(b"synthetic browser payload", "completed", force=True)
        recorder.set_label(manual, browser.capture_id, "fixture-private-label")
        http = diagnostics.begin(manual, "fixture-http", consented=True)
        http.save(b"synthetic HTTP payload", "completed", force=True)
        private = diagnostics.begin(private_scope, "fixture-private", consented=True)
        private.save(b"synthetic scoped payload", "completed", force=True)
        reads = []

        def read_catalogue():
            rows = diagnostics.manual_capture_catalog()
            reads.append(tuple(row.capture_id for row in rows))
            return rows

        class VaultContext(Context):
            def broker(self, name):
                if name == "capture.vault":
                    return SimpleNamespace(manual_capture_catalog=read_catalogue)
                return super().broker(name)

        broker = SelectionBroker()
        host, window = Host(), Gtk.Window()
        host.window = window
        window.set_default_size(1366, 900)
        plugin = page_module.DiagnosticsPagePlugin().activate(
            VaultContext(broker, SelectionTasks()))
        page = plugin._build(host)
        dispatcher_errors = []
        dispatcher = PageLifecycleDispatcher(lambda: True, dispatcher_errors.append)
        dispatcher.context_changed("identity-a", None)
        assert dispatcher.mount("diagnostics", page)
        window.set_child(page)
        window.present()
        dispatcher.show("diagnostics")
        spin_until(page.get_mapped)
        stack = next(w for w in walk(page) if isinstance(w, Gtk.Stack)
                     and w.get_name() == "diagnostics-sections")
        assert reads == []
        stack.set_visible_child_name("capture")
        refresh = next(w for w in walk(stack.get_visible_child())
                       if isinstance(w, Gtk.Button)
                       and w.get_label() == "Actualiser le catalogue des archives")
        result = refresh.get_next_sibling()
        assert isinstance(result, Gtk.Label)
        spin_until(refresh.get_mapped)
        assert reads == []
        refresh.emit("clicked")
        spin_until(lambda: refresh.get_sensitive() and "Trace HTTP" in result.get_text())
        assert len(reads) == 1
        assert set(reads[0]) == {browser.capture_id, http.capture_id}
        assert recorder_id in result.get_text()
        assert len(result.get_text().splitlines()) == 2
        for secret in (browser.capture_id, http.capture_id, private.capture_id,
                       "fixture-private-label", "synthetic browser payload", "identity-a"):
            assert secret not in result.get_text()

        # The next real read has completed, but its GLib delivery is queued.
        refresh.emit("clicked")
        assert len(reads) == 2 and not refresh.get_sensitive()
        stack.set_visible_child_name("journals")
        assert result.get_text() == "" and refresh.get_sensitive()
        allowed.remove(recorder_id)
        stack.set_visible_child_name("capture")
        while GLib.MainContext.default().iteration(False):
            pass
        assert result.get_text() == "" and len(reads) == 2
        refresh.emit("clicked")
        spin_until(lambda: refresh.get_sensitive() and "Trace HTTP" in result.get_text())
        assert reads[2] == (http.capture_id,)
        assert recorder_id not in result.get_text()
        assert len(result.get_text().splitlines()) == 1

        # A shell identity ABA also revokes the completed native snapshot.
        dispatcher.context_changed("identity-b", None)
        dispatcher.context_changed("identity-a", None)
        assert result.get_text() == "" and refresh.get_sensitive()
        assert len(reads) == 3 and not dispatcher_errors
        assert not broker.checks
        assert not list(tmp_path.glob("*.zip"))
        assert len(list((tmp_path / "vault").glob("*.cbrv"))) == 3
    finally:
        if dispatcher is not None:
            dispatcher.dispose()
        if plugin is not None:
            plugin.deactivate()
        if window is not None:
            window.destroy()
        core.close()
