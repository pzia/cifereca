"""On-demand local Settings TXT rescue; no GTK widgets or journal buffer."""
from __future__ import annotations

import json

from ..brokers import DiagnosticsBrokerImpl
from ..core.diagnostic_journal import journal_payload
from .connection_failure_summary import connection_failure_summary
from .diagnostic_presentation import diagnostic_plugin_rows
from .diagnostics_pseudonyms import DISPLAY_PSEUDONYMS
from .passive_diagnostic_statistics import passive_statistics


def _canonical_settings_report(service, version: str, extra: dict) -> str:
    """Short local compatibility preview of the SAME persistent journal.

    This Settings section is not another event collector or independent
    export source. It applies the same GTK-only session pseudonyms as the
    Diagnostics plugin to explicit login/password fields, nothing else.
    """
    lines = [
        f"cifereca v{version}",
        "Source: journal canonique local (100 dernières observations structurées)",
        "Pour tous les logs, leurs rotations et l'export brut : ouvrir Diagnostics.",
    ]
    for key, value in extra.items():
        lines.append(f"{key}: " + DISPLAY_PSEUDONYMS.text(json.dumps(
            journal_payload(value), ensure_ascii=False, allow_nan=False,
        )))
    lines.append("")
    try:
        events = DiagnosticsBrokerImpl(service).snapshot()
    except Exception as exc:
        lines.append("Lecture du journal indisponible : " + type(exc).__name__)
        return "\n".join(lines) + "\n"
    if not events:
        lines.append("Aucune observation structurée dans la rétention accessible.")
    for event in events[-100:]:
        lines.append(DISPLAY_PSEUDONYMS.text(json.dumps(
            journal_payload(event), ensure_ascii=False, allow_nan=False,
        )))
    return "\n".join(lines) + "\n"


def read_settings_support_report(
    window, *, page_lifetime, system_status, version,
) -> str | None:
    """Read the previous TXT evidence only for a live explicit rescue action."""
    if not page_lifetime.alive or getattr(window, "_closed", False):
        return None
    data = system_status(window.plugin_manager)
    provider_state = window.service.provider_diagnostic_state()
    failure_text = connection_failure_summary(
        provider_state.get("connection_failures")
        if type(provider_state) is dict else None
    )
    return _canonical_settings_report(window.service, version, {
        "transport": "httpx local direct",
        "ui": "GTK4/libadwaita",
        "inventory": {
            "ready": data.get("ready", 0),
            "attention": data.get("attention", 0),
            "plugins": diagnostic_plugin_rows(data),
        },
        "connection_failure_summary": failure_text,
        **passive_statistics(
            getattr(window, "covers", None),
            getattr(window, "history_cover_resolver", None),
            getattr(window, "ui_perf", None),
        ),
        "providers": provider_state,
    })
