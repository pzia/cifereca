"""Detached Settings must not read reports, navigate or mutate the journal."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.gui import settings_diagnostics_actions as actions
from cifereca.gui.settings_lifetime import SettingsPageLifetime
from tests.test_settings_page_composition import Widget


def test_retired_clear_and_plugin_projection_callbacks_are_physically_absent():
    root = Path(__file__).resolve().parents[1] / "src/cifereca/gui"
    source = (root / "settings_diagnostic_actions.py").read_text("utf-8")
    binder = (root / "settings_diagnostics_actions.py").read_text("utf-8")
    assert "clear_diagnostics" not in source
    assert "get_buffer(" not in source
    assert "open_diagnostic_plugin" not in binder


@pytest.mark.parametrize("closed,disposed", [(False, True), (True, False)])
def test_retired_or_closed_settings_cannot_read_or_navigate(monkeypatch, closed, disposed):
    lifetime = SettingsPageLifetime()
    host = NS(_closed=False, _pages={"diagnostics": object()}, navigate=Mock(),
              diagnostics=NS(clear=Mock()), service=NS(save_diagnostic_preferences=Mock()))
    ui = NS(**{key: Widget() for key in ("entry", "open_page", "copy", "export",
                "performance_capture", "performance_export", "performance_status")})
    ui.fallback_widgets = (Widget(),)
    app = NS(level_dropdown=Widget(), levels=["trace"])
    read = Mock(return_value="TXT")
    monkeypatch.setattr(actions.settings_diagnostics_refresh_controller,
                        "read_settings_support_report", read)
    refresh = actions.bind_settings_diagnostics(
        host, page_lifetime=lifetime, diagnostic_ui=ui, application_ui=app,
        Gtk=NS(), Adw=NS(), Gdk=NS(), clear_box=Mock(),
    )
    host._closed = closed
    if disposed:
        lifetime.dispose()
    host._pages.clear()
    refresh()
    ui.copy.emit("clicked")
    ui.export.emit("clicked")
    ui.open_page.emit("clicked")
    host.navigate.assert_not_called()
    host.diagnostics.clear.assert_not_called()
    read.assert_not_called()
