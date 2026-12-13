"""Mounted Adwaita dialogs with real packages, APSW and the Core task broker."""
import time

import pytest

from tests.test_reader_transfer_preparation import PROFILE, core, install, scope


@pytest.mark.parametrize("reply", ["cancel", "original", "stale"])
def test_profile_and_one_book_proposal(core, scope, reply):
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk
    from cifereca.gui.reader_format_actions import request_reader_formats

    if not Gtk.init_check():
        pytest.skip("display required")
    Adw.init()
    window = Adw.Window()
    window.service = core.library
    window._reader_scope_identity = "test"
    window._reader_selected_device_id = scope["device_id"]
    window._render_readers = lambda: None
    errors, original = [], []
    window.show_error = lambda *args: errors.append(args)
    window.present()
    install(core, "writer.one")
    try:
        request_reader_formats(window, Gtk=Gtk, Adw=Adw)
        settings = window._reader_formats_dialog
        picker = settings.get_extra_child().get_last_child()
        assert picker.get_model().get_string(0) == "Sans proposition"
        picker.set_selected(1)
        settings.response("confirm")
        binding = core.storage.device_binding_get(scope["device_id"])
        assert binding["metadata"]["reader_transfer_profile"] == PROFILE

        from cifereca.gui.reader_transfer_actions import offer_transfer
        active = [True]
        assert offer_transfer(window, binding=binding, placement_id=scope["placement_id"],
                              current=lambda: active[0], original=lambda: original.append(True))
        deadline = time.monotonic() + 5
        while not getattr(window, "_transfer_dialog", None) and time.monotonic() < deadline:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.002)
        assert not errors
        dialog = window._transfer_dialog
        assert dialog.get_close_response() == "cancel"
        assert dialog.get_default_response() == "cancel"
        assert dialog.has_response("variant-0")
        active[0] = reply != "stale"
        dialog.response("cancel" if reply == "cancel" else "original")
        assert original == ([True] if reply == "original" else [])
        assert not errors
    finally:
        window.destroy()
