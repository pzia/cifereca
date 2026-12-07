"""Minimal Settings entry and explicit offline TXT/PERF rescue (#3201)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class DiagnosticSettingsWidgets:
    copy: Any
    export: Any
    performance_capture: Any
    performance_export: Any
    performance_status: Any
    open_page: Any
    entry: Any
    fallback_widgets: tuple[Any, ...]


def build_settings_diagnostics_section(
    *, section: Any, Gtk: Any, Adw: Any,
    adaptive_action_bar: Callable[..., Any],
    action_button: Callable[..., Any],
) -> DiagnosticSettingsWidgets:
    """No journal buffer, filter, inventory projection or refresh/clear action."""
    entry = Adw.PreferencesGroup()
    entry.set_title("Journaux et captures")
    section.append(entry)
    open_page = action_button("Ouvrir Diagnostics", "go-next-symbolic")
    open_page.set_tooltip_text("Accéder aux journaux et rapports dans Diagnostics")
    entry.add(open_page)

    rescue = Adw.PreferencesGroup()
    rescue.set_title("Secours local · Diagnostics spécialisé indisponible")
    note = Gtk.Label(
        label=("Activer Diagnostics dans Plugins pour consulter le journal. "
               "Le rapport TXT reste disponible sur demande ; d’autres données "
               "sensibles peuvent y figurer. La capture PERF est volontaire et locale."),
        xalign=0,
    )
    note.set_wrap(True)
    rescue.add(note)
    actions = adaptive_action_bar(source=section)
    copy = action_button("Copier le rapport TXT", "edit-copy-symbolic")
    export = action_button("Exporter le rapport TXT", "document-save-symbolic")
    export.set_tooltip_text(
        "Rapport local, login/mot de passe pseudonymisés ; fichier 0600"
    )
    actions.append(copy)
    actions.append(export)
    rescue.add(actions)
    performance_status = Gtk.Label(label="Capture détaillée désactivée.", xalign=0)
    performance_status.set_wrap(True)
    rescue.add(performance_status)
    perf_actions = adaptive_action_bar(source=section)
    performance_capture = action_button("Démarrer la capture détaillée", "media-record-symbolic")
    performance_export = action_button("Exporter les mesures JSON", "document-save-symbolic")
    performance_export.set_tooltip_text("Mesures bornées, locales et expurgées ; aucun envoi")
    perf_actions.append(performance_capture)
    perf_actions.append(performance_export)
    rescue.add(perf_actions)
    section.append(rescue)
    return DiagnosticSettingsWidgets(
        copy=copy, export=export, performance_capture=performance_capture,
        performance_export=performance_export, performance_status=performance_status,
        open_page=open_page, entry=entry, fallback_widgets=(rescue,),
    )
