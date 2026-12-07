"""Bind diagnostics controls, refresh and export using the existing diagnostics owners."""
from __future__ import annotations

from .. import __version__
from .settings_diagnostic_actions import build_settings_diagnostic_callbacks
from .settings_performance_actions import bind_settings_performance_actions
from . import settings_diagnostics_refresh_controller


def _has_specialized_diagnostics(window):
    """The shipped SystemPages fallback lacks the standalone PERF tools."""
    pages = getattr(window, "_pages", None)
    if not isinstance(pages, dict) or "diagnostics" not in pages:
        return False
    from ..builtin_ui.system_page import SystemPages
    page = pages["diagnostics"]
    factory_owner = getattr(getattr(page, "factory", None), "__self__", None)
    return not isinstance(factory_owner, SystemPages)


def bind_diagnostics_page_link(window, button, *, page_lifetime, fallback_widgets=()):
    """Navigate only to a registered Diagnostics page; preserve Core fallback.

    No plugin is activated by building Settings. A disabled/absent contribution
    leaves the existing in-Settings diagnostic tools reachable.
    """

    def active() -> bool:
        return page_lifetime.alive and not getattr(window, "_closed", False)

    def available() -> bool:
        pages = getattr(window, "_pages", None)
        return isinstance(pages, dict) and "diagnostics" in pages

    def refresh() -> bool:
        if not active():
            return False
        enabled = available()
        for widget in fallback_widgets:
            widget.set_visible(not _has_specialized_diagnostics(window))
        button.set_sensitive(enabled)
        button.set_tooltip_text(
            "Ouvrir la page Diagnostics : journaux et rapports"
            if enabled else
            "Page Diagnostics indisponible ; les outils locaux restent accessibles ici"
        )
        return enabled

    def open_page(_button=None) -> None:
        if not active():
            return
        if not available():
            refresh()
            return
        window.navigate("diagnostics")

    button.connect("clicked", open_page)
    refresh()
    return refresh


def bind_settings_diagnostics(self, *, page_lifetime, diagnostic_ui,
                              application_ui, Gtk, Adw, Gdk, clear_box):
    """Refresh route and PERF controls only; collect TXT on explicit request."""
    refresh_diagnostics_link = bind_diagnostics_page_link(
        self, diagnostic_ui.open_page, page_lifetime=page_lifetime,
        fallback_widgets=diagnostic_ui.fallback_widgets,
    )
    refresh_performance_status = bind_settings_performance_actions(
        self, page_lifetime=page_lifetime,
        capture_button=diagnostic_ui.performance_capture,
        export_button=diagnostic_ui.performance_export,
        status_label=diagnostic_ui.performance_status,
        Gtk=Gtk,
    )

    def refresh_controls():
        if not page_lifetime.alive or getattr(self, "_closed", False):
            return
        refresh_diagnostics_link()
        if not _has_specialized_diagnostics(self):
            refresh_performance_status()

    def read_report():
        if not page_lifetime.alive or getattr(self, "_closed", False):
            return None
        refresh_diagnostics_link()
        if _has_specialized_diagnostics(self):
            return None
        from ..system_status import system_status
        return settings_diagnostics_refresh_controller.read_settings_support_report(
            self, page_lifetime=page_lifetime,
            system_status=system_status, version=__version__,
        )

    copy_text, export_text, persist_diagnostics = build_settings_diagnostic_callbacks(
        self, page_lifetime=page_lifetime, read_report=read_report,
        refresh_controls=refresh_controls,
        level_drop=application_ui.level_dropdown, levels=application_ui.levels,
        Gtk=Gtk, Gdk=Gdk,
    )
    diagnostic_ui.entry.connect("map", lambda *_args: refresh_controls())
    diagnostic_ui.copy.connect("clicked", copy_text)
    diagnostic_ui.export.connect("clicked", export_text)
    application_ui.level_dropdown.connect("notify::selected", persist_diagnostics)
    refresh_controls()
    return refresh_controls
