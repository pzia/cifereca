"""P0 #1127: Diagnostics Gtk section is presentation-only and headless-importable."""
from __future__ import annotations
from tests.settings_source import settings_source_text

import ast
from pathlib import Path
from types import SimpleNamespace
from cifereca.gui.settings_diagnostics_section import build_settings_diagnostics_section


class Widget:
    def __init__(self, label=None, xalign=None, orientation=None, spacing=None, source=None):
        self.label, self.source = label, source
        self.title = self.tooltip = None
        self.visible = True
        self.wrap = False
        self.children = []
        self.signals = []
        self.props = {}
    def set_title(self, value): self.title = value
    def set_wrap(self, value): self.wrap = value
    def set_hexpand(self, value): self.props["hexpand"] = value
    def set_tooltip_text(self, value): self.tooltip = value
    def set_halign(self, value): self.props["halign"] = value
    def set_editable(self, value): self.props["editable"] = value
    def set_monospace(self, value): self.props["monospace"] = value
    def set_wrap_mode(self, value): self.props["wrap"] = value
    def set_top_margin(self, value): self.props["top"] = value
    def set_bottom_margin(self, value): self.props["bottom"] = value
    def set_left_margin(self, value): self.props["left"] = value
    def set_right_margin(self, value): self.props["right"] = value
    def set_min_content_height(self, value): self.props["min_height"] = value
    def set_child(self, value): self.children = [value]
    def set_visible(self, value): self.visible = value
    def add(self, child): self.children.append(child)
    def append(self, child): self.children.append(child)
    def connect(self, *args): self.signals.append(args)


class DropDown(Widget):
    @classmethod
    def new_from_strings(cls, values):
        instance = cls()
        instance.values = list(values)
        return instance


def _render():
    section = Widget()
    calls = []
    def action_button(label, icon, **kwargs):
        calls.append((label, icon, kwargs))
        return Widget(label=label)
    gtk = SimpleNamespace(
        Label=Widget, Box=Widget, DropDown=DropDown,
        ToggleButton=Widget, TextView=Widget, ScrolledWindow=Widget,
        Align=SimpleNamespace(START="start"),
        Orientation=SimpleNamespace(HORIZONTAL="horizontal", VERTICAL="vertical"),
        WrapMode=SimpleNamespace(WORD_CHAR="word_char"),
    )
    ui = build_settings_diagnostics_section(
        section=section, Gtk=gtk,
        Adw=SimpleNamespace(PreferencesGroup=Widget),
        adaptive_action_bar=Widget, action_button=action_button,
    )
    return ui, section, calls


def test_diagnostic_entry_and_core_fallback_preserve_controls():
    ui, section, calls = _render()
    assert len(section.children) == 2
    assert section.children[0] is ui.entry
    assert ui.entry.children == [ui.open_page]
    rescue = section.children[1]
    assert rescue.title == "Secours local · Diagnostics spécialisé indisponible"
    assert ui.fallback_widgets == (rescue,)
    assert rescue.children[0].wrap
    assert "volontaire et locale" in rescue.children[0].label
    assert rescue.children[1].children == [ui.copy, ui.export]
    assert rescue.children[2] is ui.performance_status
    assert rescue.children[3].children == [ui.performance_capture, ui.performance_export]
    assert [row[0] for row in calls] == [
        "Ouvrir Diagnostics", "Copier le rapport TXT", "Exporter le rapport TXT",
        "Démarrer la capture détaillée", "Exporter les mesures JSON",
    ]
    assert "0600" in ui.export.tooltip

def test_no_journal_buffer_filter_or_display_clear_is_constructed():
    ui, _, _ = _render()
    for retired in ("summary", "filter", "issues_box", "details_toggle", "text",
                    "scroll", "refresh", "clear"):
        assert not hasattr(ui, retired)
    # A toolkit exposing only the remaining constructor must suffice.
    build_settings_diagnostics_section(
        section=Widget(), Gtk=SimpleNamespace(Label=Widget),
        Adw=SimpleNamespace(PreferencesGroup=Widget),
        adaptive_action_bar=Widget, action_button=lambda label, icon: Widget(label),
    )

def test_builder_never_attaches_signals_or_accesses_diagnostic_backend():
    ui, section, _ = _render()
    def walk(w):
        yield w
        for child in w.children:
            yield from walk(child)
    assert all(not row.signals for row in walk(section))
    assert ui.open_page.label == "Ouvrir Diagnostics"


def test_host_and_action_adapter_keep_canonical_copy_export_navigation_and_refresh():
    source = (Path(__file__).resolve().parents[1] / "src/cifereca/gui/main_window.py").read_text("utf-8")
    rendered = ast.unparse(ast.parse(settings_source_text()))
    assert "build_settings_diagnostics_section(" in rendered
    assert "settings_diagnostics_refresh_controller.read_settings_support_report(" in rendered
    owner = Path(__file__).resolve().parents[1] / "src/cifereca/gui/settings_diagnostics_refresh_controller.py"
    owner_source = ast.unparse(ast.parse(owner.read_text("utf-8")))
    assert "diagnostic_plugin_rows(data)" in owner_source
    assert "_canonical_settings_report(window.service, version" in owner_source
    assert "window.navigate('diagnostics')" in rendered
    assert "diag_scroll" not in rendered
    assert "open_diagnostic_plugin" not in rendered
    assert "build_settings_diagnostic_callbacks(" in rendered
    assert "diagnostic_ui.copy.connect('clicked', copy_text)" in rendered
    assert "diagnostic_ui.export.connect('clicked', export_text)" in rendered
    actions = (Path(__file__).resolve().parents[1] / "src/cifereca/gui/settings_diagnostic_actions.py").read_text("utf-8")
    action_source = ast.unparse(ast.parse(actions))
    assert "Gtk.FileChooserAction.SAVE" in action_source
    assert "Gdk.ContentProvider.new_for_value(content)" in action_source
    assert "self.service.save_diagnostic_preferences(" in action_source
