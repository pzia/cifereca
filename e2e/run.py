#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

# E2E selection imports this runner by its absolute path (not as a Python
# package). The module directory must be importable in that mode too.
_E2E_DIR = str(Path(__file__).resolve().parent)
if _E2E_DIR not in sys.path:
    sys.path.insert(0, _E2E_DIR)
from gtk_layout_critical import (
    gtk_layout_critical_counts, gtk_layout_critical_failure,
    gtk_layout_phase_counts, gtk_layout_zero_gate,
)

ROOT = Path(__file__).resolve().parents[1]
CAPTURE = ROOT / "environnements/openai-chat-debian/capture_app.py"
SECRET_KEY = re.compile(r"(token|password|secret|authorization|cookie)", re.I)

SCENARIOS = {
    "search-filter-p0": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": (
            "P0 #660 : vraie recherche Camille, XTEST ouverture/fermeture des cinq "
            "filtres GTK ; requête, 36 résultats, compteur, sélection et scroll inchangés."
        ),
        "runner": "gtk-probe",
    },
    "search-filter-1024": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": (
            "P1 #3687/#774 : même vraie Recherche GTK/XTEST à 1024x768 "
            "physiques ; cinq popovers, frappe, scroll, identité et droits isolés."
        ),
        "runner": "gtk-probe",
        "width": 1024, "height": 768,
    },
    "search-filter-1366": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": (
            "P1 #774 : vraie Recherche GTK/XTEST 1366×900, comparaison de largeur "
            "avec Recommandations 1366 ; filtres, scroll, identité et callbacks tardifs."
        ),
        "runner": "gtk-probe",
        "width": 1366, "height": 900,
    },
    "search-filter-1600": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": (
            "P1 #774 : vraie Recherche GTK/XTEST 1600×1000, comparaison de largeur "
            "avec Recommandations 1600 ; filtres, scroll, identité et callbacks tardifs."
        ),
        "runner": "gtk-probe",
        "width": 1600, "height": 1000,
    },
    "book-detail-960": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P1 #4682 : vraie fiche GTK compacte à 960 px, reflow volet Détail sans clip.",
        "runner": "gtk-detail",
        "width": 960,
        "height": 900,
    },
    "book-detail-1280": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P1 #4682 : vraie fiche GTK à 1280 px, en-tête et sections adaptatifs.",
        "runner": "gtk-detail",
        "width": 1280,
        "height": 900,
    },
    "book-detail-1300": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "UX #611 : vrai écran X11 1300×768, position et allocation native, Bibliothèque/Recherche sélectionnées, Paned et sidebar.",
        "runner": "gtk-detail",
        "width": 1300,
        "height": 768,
        "geometry_1300": True,
    },
    "book-detail-1366": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P1 #942 : vrai Détail bibliographique repliable Recherche/Bibliothèque GTK 1366.",
        "runner": "gtk-detail",
        "width": 1366,
    },
    "book-detail-1600": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P1 #1598 : même fiche partagée Recherche/Bibliothèque, auteurs multivalués et actions GTK 1600.",
        "runner": "gtk-detail",
        "width": 1600,
    },
    "book-detail-1700": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P1 #4682 : reproduire la largeur terrain ~1700 px en vraie fiche GTK.",
        "runner": "gtk-detail",
        "width": 1700,
        "height": 900,
    },
    # #5376: 36-plugin acceptance was repeated inside every book-detail.
    # Preserve both fixture widths as independent GTK scenarios.
    "plugin-manager-scroll-1024": {
        "plugin": "core", "fixture": "search-filters",
        "description": "P0 #908/#5376: 36 plugin switches, scroll/focus at 1024px.",
        "runner": "gtk-detail", "width": 1366, "plugin_scroll_only": True,
    },
    "plugin-manager-scroll-1366": {
        "plugin": "core", "fixture": "search-filters",
        "description": "P0 #908/#5376: 36 plugin switches, scroll/focus at 1366px.",
        "runner": "gtk-detail", "width": 1600, "plugin_scroll_only": True,
    },
    "mainwindow-baseline-1366": {
        "plugin": "core", "fixture": "search-filters",
        "description": "P0 #1123: MainWindow, async navigation, keyboard, two identities and normal close.",
        "runner": "gtk-diagnostics-navigation", "width": 1366,
        "slow_check": True, "window_baseline": True,
    },
    "mainwindow-baseline-1600": {
        "plugin": "core", "fixture": "search-filters",
        "description": "P0 #1123: same MainWindow contracts at 1600x1000.",
        "runner": "gtk-diagnostics-navigation", "width": 1600,
        "slow_check": True, "window_baseline": True,
    },
    "llm-settings-1366": {
        "plugin": "core",
        "fixture": "startup",
        "description": "P0 #1127: paramètres IA, consentement, annulation et fermeture (GTK/XTEST 1366).",
        "runner": "gtk-llm-settings",
        "width": 1366,
    },
    "llm-settings-1600": {
        "plugin": "core",
        "fixture": "startup",
        "description": "P0 #1127: mêmes gardes et focus Paramètres IA (GTK/XTEST 1600).",
        "runner": "gtk-llm-settings",
        "width": 1600,
    },
    "maintenance-tools-920": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #2712/#2841 : vrai écran 920×620, parcours Numilog GTK/XTEST et scroll.",
        "runner": "gtk-maintenance", "width": 920, "height": 620,
    },
    "maintenance-tools-1024": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #2712 : inspection à 1024×768, navigation physique, molette et clavier.",
        "runner": "gtk-maintenance", "width": 1024, "height": 768,
    },
    "maintenance-tools-1280": {
        "plugin": "core", "fixture": "startup",
        "description": "P1 #2565 : Maintenance, résultats locaux et limites en GTK/XTEST 1280.",
        "runner": "gtk-maintenance", "width": 1280, "height": 800,
    },
    "maintenance-tools-1366": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #1358: vrai GTK/XTEST Outils, lock sync, preview lente, annulation et plan périmé 1366.",
        "runner": "gtk-maintenance", "width": 1366, "height": 768,
    },
    "maintenance-tools-1600": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #1358: vérification de la confirmation et refus des suppressions GTK 1600.",
        "runner": "gtk-maintenance", "width": 1600,
    },
    "maintenance-tools-1728": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #2842 : parcours guidé et confirmations natives à 1728×895, sans réseau.",
        "runner": "gtk-maintenance", "width": 1728, "height": 895,
    },

    "maintenance-organizer-1366": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #7087 : organisateur installé seul, pagination GTK et optionalité.",
        "runner": "gtk-maintenance", "width": 1366, "height": 768, "guided_only": "organizer",
    },
    "maintenance-origin-1366": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #7092 : provenance par lots installée seule, pagination GTK et optionalité.",
        "runner": "gtk-maintenance", "width": 1366, "height": 768, "guided_only": "origin",
    },
    "maintenance-derived-1366": {
        "plugin": "core", "fixture": "startup",
        "description": "P0 #7093 : variantes installées seules, revue/capacité/sélection GTK et optionalité.",
        "runner": "gtk-maintenance", "width": 1366, "height": 768, "guided_only": "derived",
    },
    "recommendations-detail-1024-hidpi": {
        "plugin": "ui.page.recommendations",
        "fixture": "search-filters",
        "description": "P1 #3687/#774 : vraie recette GTK/XTEST HiDPI 2x, 1024×768 logiques dans un Xvfb 2048×1536.",
        "runner": "gtk-recommendations",
        "width": 1024, "height": 768, "scale": 2,
    },
    "recommendations-detail-1024": {
        "plugin": "ui.page.recommendations",
        "fixture": "search-filters",
        "description": "P1 #3687/#774 : Recommandations GTK/XTEST 1024×768 effectifs ; filtres, compteur et clavier.",
        "runner": "gtk-recommendations",
        "width": 1024, "height": 768,
    },
    "recommendations-detail-1366": {
        "plugin": "ui.page.recommendations",
        "fixture": "search-filters",
        "description": "P1 #1599 : vrai Recommandations GTK/XTEST 1366, 0/1/N, sélection et ISBN local.",
        "runner": "gtk-recommendations",
        "width": 1366,
    },
    "recommendations-detail-1600": {
        "plugin": "ui.page.recommendations",
        "fixture": "search-filters",
        "description": "P1 #1599 : vrai Recommandations GTK/XTEST 1600, changement de profil et action périmée.",
        "runner": "gtk-recommendations",
        "width": 1600,
    },
    "constellations-detail-1366": {
        "plugin": "ui.page.constellations",
        "fixture": "search-filters",
        "description": "P1 #1599 : vrai plugin Constellations, hôte public et navigation GTK/XTEST 1366.",
        "runner": "gtk-constellations",
        "width": 1366,
    },
    "constellations-detail-1600": {
        "plugin": "ui.page.constellations",
        "fixture": "search-filters",
        "description": "P1 #1599 : même vrai GTK/XTEST à 1600, identités et actions périmées.",
        "runner": "gtk-constellations",
        "width": 1600,
    },
    "optimizer-handoff-1366": {
        "plugin": "ui.page.epub-optimizer", "fixture": "startup",
        "description": "P1 #2800 : Optimiseur préconstruit, vrais clics GTK/XTEST A→retour→B, verrou busy à 1366.",
        "runner": "gtk-optimizer-handoff", "width": 1366,
    },
    "optimizer-handoff-1600": {
        "plugin": "ui.page.epub-optimizer", "fixture": "startup",
        "description": "P1 #2800 : Optimiseur préconstruit, vrais clics GTK/XTEST A→retour→B, verrou busy à 1600.",
        "runner": "gtk-optimizer-handoff", "width": 1600,
    },
    "reader-usb-inspection-1024": {
        "plugin": "ui.page.readers", "fixture": "startup",
        "description": "P1 #6077 : vrai GTK4 1024, association UUID/montage simulée, sans sélecteur ni XTEST.",
        "runner": "gtk-reader-inspection", "width": 1024,
    },
    "reader-usb-inspection-1366": {
        "plugin": "ui.page.readers", "fixture": "startup",
        "description": "P1 #6077 : vrai GTK4 1366, examen read-only et révocation, sans XTEST.",
        "runner": "gtk-reader-inspection", "width": 1366,
    },
    "reader-target-refresh-1366": {
        "plugin": "ui.page.readers", "fixture": "startup",
        "description": "P1 #4985 : vraie MainWindow GTK, réservation EPUB, détail renouvelé et profil A-B-A 1366.",
        "runner": "gtk-reader-target-refresh", "width": 1366,
    },
    "reader-target-refresh-1600": {
        "plugin": "ui.page.readers", "fixture": "startup",
        "description": "P1 #4985 : vraie MainWindow GTK, réservation EPUB, détail renouvelé et profil A-B-A 1600.",
        "runner": "gtk-reader-target-refresh", "width": 1600,
    },
    "diagnostics-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P0 #1011 : vrai widget GTK Diagnostics 1366, brokers isolés, JSON, rapport, pagination, sans LLM.",
        "runner": "gtk-diagnostics",
        "width": 1366,
    },
    "diagnostics-raw-export-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P1 #3218 : GTK4 SAVE natif, répertoire local, Annuler, puis export brut exact en 0600.",
        "runner": "gtk-diagnostics-raw-export",
        "width": 1366,
    },
    "diagnostics-large-1600": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P0 #1011 : vrai GTK 1600x1000, rapport support multipage, scroll indépendant, Tab/Shift+Tab/Space XTEST.",
        "runner": "gtk-diagnostics",
        "width": 1600,
    },
    "diagnostics-structured-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P0 #1011 D07/D13 : types JSON null/false/0, Unicode, secrets expurgés, sélection GTK et Ctrl+C XTEST.",
        "runner": "gtk-diagnostics-structured",
        "width": 1366,
    },
    "diagnostics-volume-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P0 #1011 D06/D08-D12 : 10000 événements fictifs paginés, filtres source/module/période et provenance sans réseau.",
        "runner": "gtk-diagnostics-volume",
        "width": 1366,
    },
    "diagnostics-states-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P0 #1011 D01-D04 : états de sources GTK, broker indisponible, retry et contrôle actif lent",
        "runner": "gtk-diagnostics-states",
        "width": 1366,
    },
    "diagnostics-navigation-slow-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "D04 : vraie MainWindow, clic XTEST vérification lente, navigation Bibliothèque et retour",
        "runner": "gtk-diagnostics-navigation",
        "width": 1366,
        "slow_check": True,
    },
    "diagnostics-navigation-1366": {
        "plugin": "ui.page.diagnostics",
        "fixture": "startup",
        "description": "P0 #1011 : vraie MainWindow Bibliothèque → Diagnostics → Bibliothèque via XTEST, brokers isolés.",
        "runner": "gtk-diagnostics-navigation",
        "width": 1366,
    },
    "task-busy-settings-1366": {
        "plugin": "core", "fixture": "startup",
        "description": "P1 #5178: GTK4 Settings, trois workers LockBusyError, aucun modal, reçus corrélés.",
        "runner": "gtk-task-busy-settings", "width": 1366,
    },
    "capture-session-gtk-1366": {
        "plugin": "core",
        "fixture": "startup",
        "description": "P1 #4093: vraie GUI --capture, fermeture GTK normale et ZIP local 0600, sans compte.",
        "runner": "gtk-capture-session",
        "width": 1366,
        "format": "zip",
    },
    "capture-session-text-gtk-1366": {
        "plugin": "core",
        "fixture": "startup",
        "description": "P0 #8766: vraie GUI --capture-format txt, TXT local 0600 tramé et sans ZIP.",
        "runner": "gtk-capture-session",
        "width": 1366,
        "format": "txt",
    },
    "startup": {
        "plugin": "core",
        "fixture": "startup",
        "description": "Démarrage réel de CIFERECA et apparition d'une surface GTK non vide.",
        "args": ["--no-plugins"],
        "capture_args": ["--wait", "1.0"],
    },
    "core-navigation": {
        "plugin": "core",
        "fixture": "startup",
        "description": "Interaction X11 réelle depuis la Bibliothèque familiale vers la page Recherche.",
        "args": ["--no-plugins"],
        "capture_args": [
            "--wait", "0.75",
            "--click", "90,204",
            "--settle-after-actions", "2.0",
            "--wait-change-ratio", "0.05",
        ],
        "min_visual_change_ratio": 0.05,
    },
    "public-fault-search-1366": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P0 #771 : véritable GTK Recherche, HTTP localhost et adapter EbooksGratuits (429/503/retour), statuts anonymes, aucun achat.",
        "runner": "gtk-public-fault",
        "width": 1366,
    },
    "kobo-fault-search-1366": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P0 #771 : vrai KoboSession catalogue, HTTP 429/503/200 fictifs, vrai GTK, sans droits ni acquisition.",
        "runner": "gtk-public-fault",
        "width": 1366,
        "provider": "kobo",
    },
    "bnf-covers-1366": {
        "plugin": "provider.bnf-pret",
        "fixture": "search-filters",
        "description": "P1 #4118 : 2 couvertures BnF visibles en Recherche et Détail GTK, une notice sans image ; transport HTTPX isolé.",
        "runner": "gtk-bnf-covers",
        "width": 1366,
    },
    "baen-fault-search-1366": {
        "plugin": "core",
        "fixture": "search-filters",
        "description": "P1 #2332 : vrai BaenSession + loopback 429/503/200 partiel ; aucun téléchargement.",
        "runner": "gtk-public-fault",
        "width": 1366,
        "provider": "baen",
    },
    "modern-light-1366": {
        "plugin": "core", "fixture": "search-filters",
        "description": "P1 #757 : vraie MainWindow GTK, 1366 px, pages Core, détail et bascules clair/sombre.",
        "runner": "gtk-modern-light", "width": 1366,
    },
    "modern-light-1600": {
        "plugin": "core", "fixture": "search-filters",
        "description": "P1 #757 : même parcours GTK avec géométrie 1600 px et captures locales privées.",
        "runner": "gtk-modern-light", "width": 1600,
    },
}


def select(name: str | None, plugin: str | None) -> list[tuple[str, dict]]:
    rows = list(SCENARIOS.items())
    if name:
        rows = [(key, value) for key, value in rows if key == name]
    if plugin:
        rows = [(key, value) for key, value in rows if value["plugin"] == plugin]
    if not rows:
        raise SystemExit("Aucun scénario E2E ne correspond au filtre demandé.")
    return rows


def _secret_values(env: dict[str, str]) -> list[str]:
    return sorted(
        {value for key, value in env.items() if value and SECRET_KEY.search(key) and len(value) >= 4},
        key=len,
        reverse=True,
    )


MAX_E2E_LOG_CHARS = 1_000_000


def _redact(text: str, env: dict[str, str]) -> str:
    """Sanitize in memory, before a CI-readable log file exists."""
    for value in _secret_values(env):
        text = text.replace(value, "[REDACTED]")
    text = re.sub(
        r"(?i)(authorization|token|password|secret|cookie)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", text)
    text = re.sub(r"(?i)\b(?:https?|ftp|file)://[^\s<>\"']+", "[REDACTED_URL]", text)
    text = re.sub(r"(?i)\b[A-Z0-9._%+-]{1,64}@[A-Z0-9.-]{1,253}\.[A-Z]{2,63}\b", "[REDACTED_EMAIL]", text)
    text = re.sub(r"(?i)(?<![\w])/(?:home|Users|run/user)/[^\s<>\"']+", "/[REDACTED_PATH]", text)
    return text


def _write_redacted_log(path: Path, text: str, env: dict[str, str]) -> None:
    """Bound untrusted subprocess logs and never write raw streams to evidence."""
    truncated = len(text) > MAX_E2E_LOG_CHARS
    safe = _redact(text[:MAX_E2E_LOG_CHARS], env)
    path.write_text(safe + ("\n[TRUNCATED]\n" if truncated else ""), encoding="utf-8")


def materialize_fixture(name: str, root: Path) -> dict[str, str]:
    fixture = ROOT / "e2e" / "fixtures" / name / "config.json"
    if not fixture.is_file():
        raise RuntimeError(f"Fixture E2E absente: {fixture}")
    home = root / "home"
    library = home / "EBooks" / "e2e"
    library.mkdir(parents=True, exist_ok=True)
    config_home = root / "config"
    data_home = root / "data"
    cache_home = root / "cache"
    state_home = root / "state"
    for path in (config_home, data_home, cache_home, state_home):
        path.mkdir(parents=True, exist_ok=True)
    payload = fixture.read_text(encoding="utf-8").replace("${E2E_LIBRARY}", str(library))
    target = config_home / "cifereca" / "config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(payload, encoding="utf-8")
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(config_home),
        "XDG_DATA_HOME": str(data_home),
        "XDG_CACHE_HOME": str(cache_home),
        "XDG_STATE_HOME": str(state_home),
    }


def _event(trace_path: Path, scenario: str, event: str, **detail) -> None:
    """Persist a bounded, scalar trace; never arbitrary GTK/error payloads."""
    if scenario not in SCENARIOS or event not in {
        "scenario_start", "xvfb_display_retry", "scenario_end",
        "gtk_layout_critical_observed",
    }:
        raise ValueError("unexpected E2E trace event")
    row = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scenario": scenario,
        "event": event,
    }
    if event == "scenario_start" and detail.get("plugin") == SCENARIOS[scenario]["plugin"]:
        row["plugin"] = SCENARIOS[scenario]["plugin"]
    if event == "xvfb_display_retry" and type(detail.get("attempt")) is int:
        row["attempt"] = min(2, max(1, detail["attempt"]))
    if event == "gtk_layout_critical_observed":
        counters = detail.get("gtk_layout_critical")
        if (type(counters) is not dict
                or set(counters) != {"GtkStack", "GtkRevealer", "stream_truncated"}
                or type(counters["GtkStack"]) is not int
                or type(counters["GtkRevealer"]) is not int
                or type(counters["stream_truncated"]) is not bool
                or not 0 <= counters["GtkStack"] <= 100000
                or not 0 <= counters["GtkRevealer"] <= 100000):
            raise ValueError("invalid closed GTK trace counters")
        row["gtk_layout_critical"] = counters
    if event == "scenario_end":
        code = detail.get("returncode")
        if type(code) is int and -255 <= code <= 255:
            row["returncode"] = code
        for key in ("screenshot", "report"):
            if type(detail.get(key)) is bool:
                row[key] = detail[key]
        ratio = detail.get("visual_change_ratio")
        if type(ratio) in (int, float) and 0 <= ratio <= 1:
            row["visual_change_ratio"] = round(ratio, 6)
        # Deliberately drop assertion_error, traceback, URL, nested metadata,
        # private account/session fields, file paths and all unknown keys.
    with trace_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=True, sort_keys=True) + "\n")


def retryable_x11_startup_failure(returncode: int, output: str) -> bool:
    """One retry only for Xvfb/GDK display initialization (never test assertions)."""
    return (
        returncode != 0
        and "Gtk couldn't be initialized" in output
        and "GDK_IS_DISPLAY" in output
    )


def bnf_capture_command(xvfb, python, out, *, width=1366, appearance=None, synthetic_matrix=False):
    """Same fixture/probe; alternative geometry is a private local review."""
    if width not in (1366, 1600) or appearance not in (None, "light", "dark"):
        raise ValueError("invalid BnF capture geometry or appearance")
    if width != 1366 and appearance is None:
        raise ValueError("alternative width requires explicit appearance")
    height = 1000 if width == 1600 else 900
    return [
        xvfb, "-a", "-s", f"-screen 0 {width}x{height}x24",
        python, str(ROOT / "e2e/bnf_cover_probe.py"),
        "--out", str(out), "--width", str(width),
        *([] if appearance is None else ["--appearance", appearance]),
        *(["--synthetic-matrix"] if synthetic_matrix else []),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner E2E GTK reproductible CIFERECA")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS))
    # Private #774/#4980 reviews can select a GTK appearance without
    # changing CI's default mode.
    parser.add_argument("--appearance", choices=("light", "dark"))
    parser.add_argument("--bnf-width", type=int, choices=(1366, 1600),
                        help="Private local BnF cover review geometry")
    parser.add_argument("--synthetic-matrix", action="store_true",
                        help="Explicit synthetic notice fixture, temporary output only")
    parser.add_argument("--plugin", help="Ne lancer que les scénarios associés à ce plugin/domaine")
    parser.add_argument("--out", type=Path, default=ROOT / "e2e-artifacts")
    parser.add_argument("--python", default=os.environ.get("CIFERECA_E2E_PYTHON", sys.executable))
    parser.add_argument("--startup-timeout", type=float, default=12.0)
    args = parser.parse_args()

    if args.appearance is not None and (
        args.scenario is None
        or SCENARIOS[args.scenario]["runner"] not in ("gtk-probe", "gtk-recommendations", "gtk-detail", "gtk-bnf-covers")
    ):
        parser.error("--appearance requires a Search, Recommendations, Book Detail or BnF GTK scenario")
    if args.bnf_width is not None and (
            args.scenario != "bnf-covers-1366" or args.appearance is None):
        parser.error("--bnf-width requires the BnF scenario and explicit appearance")
    if args.synthetic_matrix and (
            args.scenario not in ("bnf-covers-1366", "book-detail-1366", "book-detail-1600")
            or args.appearance is None
            or (args.scenario == "bnf-covers-1366" and args.bnf_width is None)
            or args.plugin is not None or args.out.resolve().is_relative_to(ROOT.resolve())):
        parser.error("synthetic matrix requires explicit notice fixture and external output")
    if not args.synthetic_matrix and args.scenario == "bnf-covers-1366" and args.appearance is not None and (
            os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")):
        parser.error("alternative BnF review is local only")

    xvfb = shutil.which("xvfb-run")
    if not xvfb:
        raise SystemExit("xvfb-run est requis pour les E2E GTK.")

    args.out.mkdir(parents=True, exist_ok=True)
    results = []
    for name, scenario in select(args.scenario, args.plugin):
        with tempfile.TemporaryDirectory(prefix="cifereca-e2e-") as tmp:
            fixture_env = materialize_fixture(scenario["fixture"], Path(tmp))
            if (scenario.get("plugin_scroll_only")
                    or scenario.get("runner") == "gtk-llm-settings"):
                # Install the real local Diagnostics package in this disposable
                # fixture only. No package download or provider activation;
                # the IA recipe explicitly activates only this plugin on restart.
                source = ROOT / "src/plugins/diagnostics-page"
                manifest = json.loads((source / "cifereca-plugin.json").read_text(encoding="utf-8"))
                package = manifest["package"]
                target = Path(fixture_env["XDG_DATA_HOME"]) / "cifereca" / "plugins" / "packages" / package["id"]
                shutil.copytree(source, target / package["version"],
                                ignore=shutil.ignore_patterns("__pycache__", "tests", "*.pyc"))
                (target / "current.json").write_text(json.dumps({
                    "active": package["version"], "previous": None,
                }), encoding="utf-8")
            if scenario.get("runner") == "gtk-maintenance" and not scenario.get("guided_only"):
                # #4496: real opt-in only in this temporary XDG fixture.
                # The GTK probe uses a simulated writer; never modify the
                # developer's config or the shared startup fixture.
                target = Path(fixture_env["XDG_CONFIG_HOME"]) / "cifereca" / "config.json"
                config = json.loads(target.read_text(encoding="utf-8"))
                config.setdefault("maintenance", {})["destructive_cleanup_enabled"] = True
                target.write_text(json.dumps(config, ensure_ascii=False) + "\n", encoding="utf-8")
            env = os.environ.copy()
            env.update(fixture_env)
            env.update({
                "GDK_BACKEND": "x11",
                "PYTHONPATH": str(ROOT / "src"),
                "CODEX_HEADLESS_SCREEN": "1280x1024x24",
            })
            scenario_dir = args.out / name
            scenario_dir.mkdir(parents=True, exist_ok=True)
            png = scenario_dir / "screen.png"
            stdout_path = scenario_dir / "stdout.log"
            stderr_path = scenario_dir / "stderr.log"
            trace_path = scenario_dir / "trace.jsonl"
            _event(trace_path, name, "scenario_start", plugin=scenario["plugin"])
            if scenario.get("runner") == "gtk-modern-light":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{1000 if width == 1600 else 900}x24",
                    args.python, str(ROOT / "e2e/modern_light_theme_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-recommendations":
                width = scenario["width"]
                height = scenario.get("height", 1000 if width == 1600 else 900)
                scale = scenario.get("scale", 1)
                # GTK measures logical units while XTEST and ImageGrab see
                # physical pixels. Never emulate HiDPI by merely enlarging
                # the window on an unscaled display.
                env["GDK_SCALE"] = str(scale)
                command = [
                    xvfb, "-a", "-s",
                    f"-screen 0 {width * scale}x{height * scale}x24",
                    args.python, str(ROOT / "e2e/recommendations_detail_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                    "--scale", str(scale),
                    *([] if args.appearance is None else ["--appearance", args.appearance]),
                ]
            elif scenario.get("runner") == "gtk-constellations":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{1000 if width == 1600 else 900}x24",
                    args.python, str(ROOT / "e2e/constellations_detail_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-reader-target-refresh":
                width = scenario["width"]
                height = 1000 if width == 1600 else 900
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{height}x24",
                    args.python, str(ROOT / "e2e/reader_target_refresh_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-reader-inspection":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x900x24",
                    args.python, str(ROOT / "e2e/reader_usb_inspection_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-optimizer-handoff":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s",
                    f"-screen 0 {width}x{1000 if width == 1600 else 900}x24",
                    args.python, str(ROOT / "e2e/optimizer_handoff_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-diagnostics":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{1000 if width == 1600 else 900}x24",
                    args.python, str(ROOT / "e2e/diagnostics_page_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-diagnostics-raw-export":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x900x24",
                    args.python, str(ROOT / "e2e/diagnostics_raw_export_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-diagnostics-structured":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x900x24",
                    args.python, str(ROOT / "e2e/diagnostics_structured_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-diagnostics-volume":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x900x24",
                    args.python, str(ROOT / "e2e/diagnostics_volume_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-diagnostics-states":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x900x24",
                    args.python, str(ROOT / "e2e/diagnostics_states_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-diagnostics-navigation":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{1000 if width == 1600 else 900}x24",
                    args.python, str(ROOT / "e2e/diagnostics_navigation_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                    *(["--slow-check"] if scenario.get("slow_check") else []),
                    *(["--window-baseline"] if scenario.get("window_baseline") else []),
                ]
            elif scenario.get("runner") == "gtk-maintenance":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{scenario.get('height', 1000 if width == 1600 else 900)}x24",
                    args.python, str(ROOT / "e2e/maintenance_tools_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                    "--display-height", str(scenario.get("height", 1000 if width == 1600 else 900)),
                    *(["--guided-only", scenario["guided_only"]] if scenario.get("guided_only") else []),
                ]
            elif scenario.get("runner") == "gtk-llm-settings":
                width = scenario["width"]
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{1000 if width == 1600 else 900}x24",
                    args.python, str(ROOT / "e2e/llm_settings_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                ]
            elif scenario.get("runner") == "gtk-task-busy-settings":
                command = [
                    xvfb, "-a", "-s", "-screen 0 1366x900x24",
                    args.python, str(ROOT / "e2e/task_busy_settings_probe.py"),
                    "--out", str(scenario_dir), "--width", "1366",
                ]
            elif scenario.get("runner") == "gtk-capture-session":
                command = [
                    xvfb, "-a", "-s", "-screen 0 1366x900x24",
                    args.python, str(ROOT / "e2e/capture_session_gtk_probe.py"),
                    "--out", str(scenario_dir), "--width", "1366",
                    "--format", scenario.get("format", "zip"),
                ]
            elif scenario.get("runner") == "gtk-bnf-covers":
                command = bnf_capture_command(
                    xvfb, args.python, scenario_dir,
                    width=args.bnf_width or scenario["width"],
                    appearance=args.appearance, synthetic_matrix=args.synthetic_matrix,
                )
            elif scenario.get("runner") == "gtk-public-fault":
                command = [
                    xvfb, "-a", "-s", "-screen 0 1366x900x24",
                    args.python, str(ROOT / "e2e/public_fault_search_probe.py"),
                    "--out", str(scenario_dir),
                    *([] if scenario.get("provider") is None else [
                        "--provider", scenario["provider"],
                    ]),
                ]
            elif scenario.get("runner") == "gtk-detail":
                width = scenario["width"]
                display_height = scenario.get("height", 1000 if width == 1600 else 900)
                command = [
                    xvfb, "-a", "-s", f"-screen 0 {width}x{display_height}x24",
                    args.python, str(ROOT / "e2e/book_detail_probe.py"),
                    "--out", str(scenario_dir), "--width", str(width),
                    *([] if args.appearance is None else ["--appearance", args.appearance]),
                    *(["--synthetic-matrix"] if args.synthetic_matrix else []),
                    *(["--geometry-1300"] if scenario.get("geometry_1300") else []),
                    *(["--plugin-scroll-only"] if scenario.get("plugin_scroll_only") else []),
                ]
            elif scenario.get("runner") == "gtk-probe":
                # Preserve the historical P0 1280x1024 fixture unchanged.
                # P1 #774 measures Search on the SAME physical 1024/1366/1600
                # Xvfb widths as the independently run Recommendations probe.
                width = scenario.get("width")
                displays = {
                    1024: "-screen 0 1024x768x24",
                    1366: "-screen 0 1366x900x24",
                    1600: "-screen 0 1600x1000x24",
                }
                if width is not None:
                    env["CODEX_HEADLESS_SCREEN"] = f"{width}x{scenario['height']}x24"
                command = [
                    xvfb, "-a", "-s",
                    displays.get(width, "-screen 0 1280x1024x24"),
                    args.python, str(ROOT / "e2e/search_filter_probe.py"),
                    "--out", str(scenario_dir),
                    *(["--width", str(width), "--matched-display"]
                      if width is not None else []),
                    *([] if args.appearance is None else ["--appearance", args.appearance]),
                ]
            else:
                command = [
                    xvfb, "-a", "-s", "-screen 0 1280x1024x24", args.python, str(CAPTURE),
                    "--startup-timeout", str(args.startup_timeout),
                    *scenario.get("capture_args", []),
                    "--out", str(png),
                    "--cwd", str(ROOT),
                    "--",
                    args.python, "-m", "cifereca", *scenario["args"],
                ]
            lender_failed = False
            if name == "book-detail-1366" and not args.synthetic_matrix:
                # #8668: independent GTK process and disposable XDG state.
                # Preserve the ordinary book-detail verdict even if this
                # synthetic contract fails before a screen.json exists.
                from notice_c_lender_receipt import lender_process_receipt
                sha = subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
                ).strip()
                lender_source = ROOT / "e2e/notice_c_lender_matrix.py"
                with tempfile.TemporaryDirectory(prefix="cifereca-lenders-") as lender_tmp:
                    lender_env = dict(env)
                    lender_env.update(materialize_fixture(scenario["fixture"], Path(lender_tmp)))
                    try:
                        child = subprocess.run(
                            [xvfb, "-a", "-s", "-screen 0 1366x900x24",
                             args.python, str(lender_source)],
                            cwd=ROOT, env=lender_env, check=False,
                            capture_output=True, text=True, timeout=150,
                        )
                        receipt = lender_process_receipt(
                            child.stdout or "", child.stderr or "", sha,
                            lender_source, child.returncode,
                        )
                    except subprocess.TimeoutExpired as exc:
                        def decoded(value):
                            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")
                        receipt = lender_process_receipt(
                            decoded(exc.stdout), decoded(exc.stderr), sha,
                            lender_source, None,
                        )
                print("CIFERECA_GTK_LENDER_RECEIPT:" + json.dumps(
                    receipt, sort_keys=True, allow_nan=False), flush=True)
                lender_failed = receipt["status"] != "PASS"
            # Collect subprocess output in memory and scrub it before making
            # CI artifact files. Even failed GTK probes cannot persist raw logs.
            completed = subprocess.run(
                command, cwd=ROOT, env=env, check=False,
                capture_output=True, text=True,
            )
            output = completed.stdout or ""
            errors = completed.stderr or ""
            if name.startswith("book-detail-"):
                from notice_c_n3_replay_diagnostic import closed_replay_receipts
                for line in closed_replay_receipts(output):
                    print(line, flush=True)
            if name == "public-fault-search-1366":
                # Only closed synthetic Paris acceptance markers, never raw logs.
                import re
                for line in output.splitlines():
                    if line == "P1_8721_NATIVE_PASS=base3_candidate8" or re.fullmatch(
                        r"P1_8721_NATIVE_FAIL=(base|candidate):(current_error|ab_error|aba_error|automatic_error|current_success|ab_success|aba_success|source_error):(setup|action|transition|receipt|presentation|process)",
                        line,
                    ):
                        print(line, flush=True)
            if lender_failed and completed.returncode == 0:
                completed.returncode = 1
            if name in {"modern-light-1366", "modern-light-1600"} and completed.returncode:
                # Only an explicit fixed checkpoint emitted by the trusted
                # probe may leave the private GTK sandbox. Never print stderr,
                # traceback, paths, plugin metadata or report.error.
                import re
                allowed = frozenset({
                    "preflight", "core_open", "plugin_install",
                    "plugin_activation", "constellations_setup",
                    "fixture_storage", "gtk_activation", "route_dashboard",
                    "route_search", "route_library", "route_loans",
                    "route_sync", "route_plugins", "route_settings",
                    "route_constellations", "route_finish",
                })
                for match in re.findall(
                    r"(?m)^P1_757_CLOSED_FAILURE_STAGE=([a-z_]+)$", output
                )[-1:]:
                    if match in allowed:
                        print("P1_757_CLOSED_FAILURE_STAGE=" + match, flush=True)
            if name in {"startup", "core-navigation"} and completed.returncode:
                # Single Xvfb handover retry: inspect in-memory stdout only.
                if retryable_x11_startup_failure(completed.returncode, output):
                    _event(trace_path, name, "xvfb_display_retry", attempt=2)
                    time.sleep(1)
                    second = subprocess.run(
                        command, cwd=ROOT, env=env, check=False,
                        capture_output=True, text=True,
                    )
                    output += "\n--- X11 display initialization retry (once) ---\n" + (second.stdout or "")
                    errors += "\n--- X11 display initialization retry (once) ---\n" + (second.stderr or "")
                    completed = second
            # Count only fixed GTK widget classes in memory: no raw warning,
            # widget pointer, path or text is added to CI's structured output.
            gtk_critical = gtk_layout_critical_counts(output, errors)
            # These fixed phase counts correlate diagnostic warnings with
            # deterministic GUI actions; none contains timestamps or raw GTK.
            gtk_phases = gtk_layout_phase_counts(output, errors)
            _write_redacted_log(stdout_path, output, env)
            _write_redacted_log(stderr_path, errors, env)
            report = png.with_suffix(".json")
            returncode = completed.returncode
            assertion_error = None
            visual_change_ratio = None
            if report.exists():
                report_data = json.loads(report.read_text(encoding="utf-8"))
                # Temporary #8766 diagnostic: fixed capture codes only.
                if (name in {"capture-session-gtk-1366", "capture-session-text-gtk-1366"}
                        and report_data.get("status") != "PASS"):
                    failure_code = report_data.get("failure_code")
                    allowed_capture_failures = frozenset({
                        "capture_gtk_not_started", "capture_gtk_window_timeout",
                        "capture_gtk_not_closed", "capture_gtk_shutdown_timeout",
                        "capture_gtk_app_error", "capture_gtk_exception",
                        "capture_gtk_journal_mismatch", "capture_gtk_zip_count",
                        "capture_gtk_txt_count", "capture_gtk_zip_permissions",
                        "capture_gtk_txt_permissions", "capture_gtk_zip_invalid",
                        "capture_gtk_txt_invalid",
                    })
                    if (type(failure_code) is str
                            and failure_code in allowed_capture_failures):
                        print(f"::error::E2E_DIAG scenario={name} failure_code={failure_code}", flush=True)
                # #3176: the isolated Organizer fixture contains synthetic
                # paths only. Publish the bounded source-line coordinate of a
                # failing probe, never its exception, labels or private report.
                if name == "maintenance-organizer-1366" and report_data.get("status") != "PASS":
                    stage = report_data.get("maintenance_failure_stage")
                    if type(stage) is int and 0 <= stage <= 10:
                        print("P0_3176_ORGANIZER_WAIT_STAGE=" + str(stage), flush=True)
                    line = report_data.get("maintenance_failure_line")
                    if type(line) is int and 1 <= line <= 2500:
                        print("P0_3176_ORGANIZER_FAILURE_LINE=" + str(line), flush=True)
                # #5178 synthetic-only probe: closed numeric gate diagnostics.
                # Never emit worker exceptions, account data, GTK label text,
                # raw logs or task paths to the public E2E workflow.
                if (name == "task-busy-settings-1366"
                        and report_data.get("status") != "PASS"):
                    for metric in (
                        "workers", "modals", "typed_receipts", "toast_count",
                        "refs_ok", "feedback_ok", "navigation_ok",
                        "label_ok", "scope_ok",
                    ):
                        value = report_data.get(metric)
                        if (type(value) is int and 0 <= value <= 5):
                            print(f"P1_5178_NUMERIC_{metric}={value}", flush=True)
                if scenario.get("geometry_1300") and report_data.get("status") != "PASS":
                    stages = {"probe_start", "search_ready", "selected_search", "selected_library",
                              "xwininfo_lookup", "xwininfo_parse", "monitor_and_paned",
                              "strict_native_geometry", "paned_allocations", "checked"}
                    stage = report_data.get("ux611_probe_stage")
                    if type(stage) is str and stage in stages:
                        print("UX611_CLOSED_FAILURE_STAGE=" + stage, flush=True)
                    values = report_data.get("native_1300_geometry")
                    if isinstance(values, dict):
                        for route in ("search", "library"):
                            sample = values.get(route)
                            if not isinstance(sample, dict):
                                continue
                            for family in ("display", "native", "gtk_toplevel", "gdk_surface",
                                           "page", "shell_after_sidebar"):
                                item = sample.get(family)
                                if isinstance(item, dict):
                                    width, height = item.get("width"), item.get("height")
                                    if type(width) is int and type(height) is int and 0 <= width <= 5000 and 0 <= height <= 5000:
                                        print(f"UX611_NUMERIC {route}.{family}={width}x{height}", flush=True)
                # P1 #3687: closed diagnostic for the *synthetic* Search
                # 1024 variant only; no query, account, title or raw traceback.
                if name == "search-filter-1024" and report_data.get("status") != "PASS":
                    allowed_search_phases = frozenset({
                        "setup", "start", "focus", "type", "results", "scroll",
                        "baseline", "geometry", "filter_0", "filter_1",
                        "filter_2", "filter_3", "filter_4", "filter_5",
                        "post_filters", "continuation",
                    })
                    search_stage = report_data.get("p1_3687_phase")
                    if type(search_stage) is str and search_stage in allowed_search_phases:
                        print("P1_3687_CLOSED_FAILURE_STAGE=" + search_stage, flush=True)
                    search_line = report_data.get("p1_3687_probe_line")
                    if type(search_line) is int and 1 <= search_line <= 1100:
                        print("P1_3687_PROBE_LINE=" + str(search_line), flush=True)
                    search_geometry = report_data.get("search_1024_geometry")
                    search_keys = frozenset({
                        "display_width", "display_height",
                        "window_width", "window_height",
                    })
                    if (type(search_geometry) is dict
                            and set(search_geometry) == search_keys
                            and all(type(search_geometry[k]) is int
                                    and 0 <= search_geometry[k] <= 4096
                                    for k in search_keys)):
                        for key in sorted(search_keys):
                            print("P1_3687_NUMERIC_" + key + "=" +
                                  str(search_geometry[key]), flush=True)
                    # Only our fixed widget IDs and numeric GTK measurements
                    # from the synthetic 1024px probe may reach Actions.
                    # The probe may retain richer local debugging state, but
                    # no widget text, titles, query or account IDs are output.
                    widths = report_data.get("p1_3687_minimum_widths")
                    width_keys = frozenset({
                        "shell_header", "header_controls", "identity_dropdown",
                        "account_dropdown", "statistics_button", "sidebar",
                        "view_stack", "search_page", "search_controls",
                        "search_page_header", "search_page_actions",
                        "search_toolbar", "search_primary",
                        "search_filter_scroller", "search_paned",
                        "search_list_stack", "search_list_scroll",
                        "search_listview", "search_detail",
                    })
                    if (type(widths) is dict and set(widths) == width_keys
                            and all(type(widths[k]) in (tuple, list)
                                    and len(widths[k]) == 3
                                    and all(type(v) is int and 0 <= v <= 4096
                                            for v in widths[k])
                                    for k in width_keys)):
                        for key in sorted(width_keys):
                            minimum, natural, allocated = widths[key]
                            print(
                                f"P1_3687_WIDTH_{key}="
                                f"{minimum}/{natural}/{allocated}",
                                flush=True,
                            )
                # #774: export only closed phase codes and bounded numeric
                # XTEST geometry for the synthetic Recommendations probe.
                # Raw exceptions, search text and GTK widget labels stay local.
                if (name in {"recommendations-detail-1024-hidpi",
                             "recommendations-detail-1024",
                             "recommendations-detail-1366",
                             "recommendations-detail-1600"}
                        and report_data.get("status") != "PASS"):
                    allowed = frozenset({
                        "setup", "display_geometry", "gtk_geometry", "image_pixels",
                        "keyboard_focus", "keyboard_type", "keyboard_verdict",
                        "original_scenarios",
                    })
                    phase = report_data.get("p1_774_phase")
                    if type(phase) is str and phase in allowed:
                        print("P1_774_CLOSED_FAILURE_STAGE=" + phase, flush=True)
                    # Keep only a bounded numeric source line from our own
                    # fixed synthetic probe. No traceback or path is exported.
                    line = report_data.get("p1_774_probe_line")
                    if type(line) is int and 1 <= line <= 1200:
                        print("P1_774_PROBE_LINE=" + str(line), flush=True)
                    dimensions = report_data.get("p1_774_geometry")
                    if type(dimensions) is dict and set(dimensions) == {
                        "display_width", "display_height",
                        "window_width", "window_height",
                    } and all(type(value) is int and 0 <= value <= 4096
                              for value in dimensions.values()):
                        for key in sorted(dimensions):
                            print("P1_774_NUMERIC_" + key + "=" +
                                  str(dimensions[key]), flush=True)
                    # Synthetic keyboard verdict: bounded boolean flags only.
                    # Never export the actual query, summary or widget text.
                    coherence = report_data.get("p1_774_keyboard_coherence")
                    coherence_keys = frozenset({
                        "text", "rows", "title", "count", "summary_title", "retries",
                    })
                    if (type(coherence) is dict and set(coherence) == coherence_keys
                            and all(type(coherence[k]) is int and coherence[k] in (0, 1)
                                    for k in coherence_keys - {"retries"})
                            and type(coherence["retries"]) is int
                            and 0 <= coherence["retries"] <= 30):
                        for key in sorted(coherence_keys):
                            print("P1_774_KEYBOARD_NUMERIC_" + key + "=" +
                                  str(coherence[key]), flush=True)
                    # Closed diagnostic shape for the synthetic Recommandations
                    # summary; never export raw labels or filter values.
                    shape = report_data.get("p1_774_keyboard_summary_shape")
                    shape_keys = frozenset({
                        "events", "ever_count", "ever_title", "ever_order",
                        "current_order", "current_provisional",
                        "current_recommendation", "ranked", "matched",
                        "label_length", "unexpected_actions",
                    })
                    counts = {"events": 64, "ranked": 100, "matched": 100,
                              "label_length": 512, "unexpected_actions": 10}
                    if (type(shape) is dict and set(shape) == shape_keys
                            and all(type(shape[key]) is int
                                    and 0 <= shape[key] <= counts.get(key, 1)
                                    for key in shape_keys)):
                        for key in sorted(shape_keys):
                            print("P1_774_SUMMARY_SHAPE_" + key + "=" +
                                  str(shape[key]), flush=True)
                    # Cover rendering at HiDPI: numeric observations only.
                    # Never export image URLs, account data, titles or screenshots.
                    cover = report_data.get("p1_774_cover_state")
                    cover_keys = frozenset({
                        "attempt", "list_found", "list_mapped", "list_paintable",
                        "detail_found", "detail_mapped", "detail_paintable",
                        "image_requests", "list_stack_mapped", "detail_pane_mapped",
                    })
                    if (type(cover) is dict and set(cover) == cover_keys
                            and all(type(cover[key]) is int
                                    and 0 <= cover[key] <= (
                                        1 if key in {"list_stack_mapped", "detail_pane_mapped"}
                                        else 30 if key == "attempt" else 20
                                    ) for key in cover_keys)):
                        for key in sorted(cover_keys):
                            print("P1_774_COVER_NUMERIC_" + key + "=" +
                                  str(cover[key]), flush=True)
                    # Closed aggregate counters from the synthetic CoverLoader.
                    # No URL, filesystem path, image bytes or account data.
                    loader_state = report_data.get("p1_774_cover_loader_state")
                    loader_keys = frozenset({
                        "requested", "cache_hit_valid", "download_ok",
                        "download_failed", "preview_created", "preview_hit",
                        "preview_fallback", "ui_applied", "ui_stale", "ui_failed",
                        "decode_failed", "cancelled_callbacks", "queue",
                        "inflight_urls",
                    })
                    if (type(loader_state) is dict
                            and set(loader_state) == loader_keys
                            and all(type(loader_state[key]) is int
                                    and 0 <= loader_state[key] <= 100
                                    for key in loader_keys)):
                        for key in sorted(loader_keys):
                            print("P1_774_LOADER_NUMERIC_" + key + "=" +
                                  str(loader_state[key]), flush=True)
                    # Eight screen-local bounded integers diagnose a clipped
                    # overflow button without leaking widget text, session,
                    # actions, account metadata or raw GTK tracebacks.
                    overflow = report_data.get("p1_774_overflow_geometry")
                    allowed_overflow = frozenset({
                        "menu_x", "menu_y", "menu_width", "menu_height",
                        "bar_x", "bar_y", "bar_width", "bar_height",
                    })
                    if (type(overflow) is dict
                            and set(overflow) == allowed_overflow
                            and all(type(n) is int and -4096 <= n <= 4096
                                    for n in overflow.values())):
                        for key in sorted(allowed_overflow):
                            print("P1_774_OVERFLOW_NUMERIC_" + key + "=" +
                                  str(overflow[key]), flush=True)
                # #4673: a fixed checkpoint code from our own synthetic GTK
                # probe is the only failure detail emitted to public Actions
                # logs. Never echo report.error, widget labels or tracebacks.
                if name == "search-filter-p0" and report_data.get("status") != "PASS":
                    allowed = frozenset({
                        "fixture_setup", "initial_camille", "query_camille",
                        "await_camille", "action_camille",
                        "admission_camille", "button_camille", "holdings_camille",
                        "switch_alex", "query_alex", "await_alex", "action_alex",
                        "admission_alex", "button_alex", "holdings_alex",
                        "disconnect_alex", "clear_disconnected",
                        "finish_disconnected", "return_camille", "complete",
                    })
                    stage = report_data.get("p0_4673_stage")
                    if type(stage) is str and stage in allowed:
                        print("P0_4673_CLOSED_FAILURE_STAGE=" + stage, flush=True)
                    if stage in {
                        "admission_camille", "admission_alex",
                        "button_camille", "button_alex",
                    }:
                        local_reasons = frozenset({
                            "local_action_available_provider_unknown",
                            "local_primary_source_binding_mismatch",
                            "local_edition_scope_invalid",
                            "local_provider_or_identity_unavailable",
                            "local_session_unavailable",
                            "local_primary_account_unverified",
                            "local_claim_scope_invalid",
                            "local_previous_attempt",
                            "local_scope_changed",
                            "local_borrow_capability_unavailable",
                            "local_borrow_executor_unavailable",
                            "local_admission_unavailable",
                        })
                        code = report_data.get("p0_4673_local_reason")
                        if type(code) is str and code in local_reasons:
                            print("P0_4673_CLOSED_LOCAL_REASON=" + code, flush=True)
                if (name in {"recommendations-detail-1024-hidpi",
                             "recommendations-detail-1024",
                             "recommendations-detail-1366",
                             "recommendations-detail-1600"}
                        and report_data.get("status") != "PASS"):
                    # Source probe stages are a reviewed fixed vocabulary;
                    # raw GTK error/callback output remains private.
                    prior_stages = frozenset({
                        "probe_start", "initial", "long_detail", "scrolled",
                        "exact_setup", "exact_button", "exact_overflow",
                        "exact_overflow_ready", "exact_focus", "exact_key",
                        "exact_page_focus", "exact_page_key", "exact_page_verdict",
                        "exact_verdict", "exact_key_dispatch", "exact_navigation",
                        "exact_selection", "exact_no_search", "return_list",
                    })
                    prior = report_data.get("p1_1354_phase")
                    if type(prior) is str and prior in prior_stages:
                        print("P1_1354_CLOSED_FAILURE_STAGE=" + prior, flush=True)
                    # Only the reviewed, fixed synthetic checkpoint can leave
                    # the private GTK sandbox. No assertion, title or source.
                    allowed = frozenset({
                        "setup", "button", "button_mapped", "button_selection",
                        "button_jobs", "button_focus", "key", "holdings",
                        "download", "obtain", "unavailable",
                    })
                    stage = report_data.get("p1_4664_phase")
                    if type(stage) is str and stage in allowed:
                        print("P1_4664_CLOSED_FAILURE_STAGE=" + stage, flush=True)
                if (scenario.get("runner") == "gtk-detail"
                        and report_data.get("status") != "PASS"):
                    # Closed synthetic fixture stages only; never an exception
                    # message, URL, account, widget text or private traceback.
                    stages = frozenset({
                        "tie_setup", "tie_first", "tie_second", "setup", "seed",
                        "cold_texture", "offline_texture", "cold_web", "offline_web",
                        "cold_web_choices", "offline_web_choices",
                        "cold_private_web", "offline_private_web",
                        "cold_search_list", "offline_search_list",
                        "cold_search_detail", "offline_search_detail",
                    })
                    phase = report_data.get("notice_c_cover_stage")
                    if type(phase) is str and phase in stages:
                        print("NOTICE_C_CLOSED_FAILURE_STAGE=" + phase, flush=True)
                    private_phase = report_data.get("notice_c_private_web_phase")
                    if (phase in ("cold_private_web", "offline_private_web")
                            and type(private_phase) is str and private_phase in {
                                "construct", "panel", "zero", "one", "many", "foreign",
                                "check_widget", "popover", "click", "launch_check",
                                "revoke", "worker_failed",
                            }):
                        print("NOTICE_C_PRIVATE_WEB_FAILURE_PHASE=" + private_phase, flush=True)
                if (scenario.get("runner") == "gtk-reader-target-refresh"
                        and report_data.get("status") != "PASS"):
                    # Only the fixture probe's fixed public phase may reach
                    # CI logs; never its traceback, labels, paths or snapshots.
                    closed_phases = frozenset({
                        "preflight", "core", "fixture", "gtk", "reader",
                        "selection", "reservation", "reservation_commit",
                        "repaint", "intent_cancel", "intent_confirm",
                        "intent_repaint", "execute_prepare", "execute_cancel",
                        "execute_confirm", "execute_result",
                        "profile_b", "profile_a", "finish",
                        "native_fixture", "native_configuration",
                        "native_send", "native_conflict", "native_confirmation", "native_cancellation",
                        "native_copy", "native_copy_admission", "native_copy_progress",
                        "native_copy_navigation", "native_copy_result", "native_copy_observation",
                        "native_idempotence", "native_removal",
                        "native_usb_a", "native_usb_b", "native_usb_isolation",
                        "native_usb_b_source", "native_usb_b_profile", "native_usb_b_naming_dialog", "native_usb_b_naming_lease", "native_usb_b_naming_commit", "native_usb_b_naming_storage", "native_usb_b_menu", "native_usb_b_wish", "native_usb_b_reservation",
                        "native_usb_discovery",
                        "native_usb_preview", "native_usb_admission", "native_usb_copy_result", "native_usb_observation",
                    })
                    phase = report_data.get("closed_failure_phase")
                    if type(phase) is str and phase in closed_phases:
                        print("P1_4985_CLOSED_FAILURE_STAGE=" + phase, flush=True)
                    closed_copy_verdicts = frozenset({
                        "copy_not_reached",
                        "copy_worker_timeout",
                        "copy_result_unclassified",
                        "copy_completed_physical_mismatch",
                        "copy_delivery_timeout",
                        "copy_result_count_mismatch",
                        "copy_sync_receipt_mismatch",
                        "usb_scan_unverified",
                        "usb_scope_changed",
                        "usb_observation_unavailable",
                        "usb_complete_scan_observed_only",
                        "observation_not_reached",
                        "observation_result_unclassified",
                        "usb_copy_source_unverified",
                        "usb_copy_directory_unavailable",
                        "usb_copy_request_invalid",
                        "usb_copy_authorization_unverified",
                        "usb_stage_transport_unavailable",
                        "usb_copy_consent_already_used",
                        "usb_copy_target_review_refused",
                        "usb_copy_target_not_clear",
                        "usb_copy_journal_conflict",
                        "usb_stage_request_invalid",
                        "usb_stage_unsupported",
                        "usb_stage_source_mismatch",
                        "usb_stage_directory_unverified",
                        "usb_stage_pending_not_current",
                        "usb_stage_already_exists",
                        "usb_stage_incomplete",
                        "usb_stage_scope_changed",
                        "usb_stage_file_unverified",
                        "usb_stage_io_failed",
                        "usb_stage_transport_failed",
                        "usb_recovery_pin_unverified",
                        "usb_recovery_checkpoint_refused",
                        "usb_recovery_checkpoint_failed",
                        "usb_publish_request_invalid",
                        "usb_publish_unsupported",
                        "usb_publish_stage_unverified",
                        "usb_publish_pending_not_current",
                        "usb_publish_directory_unbounded",
                        "usb_publish_target_occupied",
                        "usb_publish_stage_changed",
                        "usb_publish_postcheck_failed",
                        "usb_publish_io_failed",
                        "usb_publish_revalidation_failed",
                        "usb_copy_receipt_uncommitted",
                        "usb_copy_final_changed",
                        "usb_copy_reader_busy",
                        "usb_copy_operation_failed",
                        "sync_blocked",
                        "sync_unavailable",
                        "sync_partial",
                        "sync_pending",
                        "sync_cancelled",
                        "sync_completed",
                    })
                    verdict = report_data.get("closed_copy_result")
                    if type(verdict) is str and verdict in closed_copy_verdicts:
                        print("P1_4985_CLOSED_COPY_RESULT=" + verdict, flush=True)
                visual_change_ratio = report_data.get("visual_change_ratio")
                if scenario.get("runner") in {"gtk-probe", "gtk-diagnostics", "gtk-diagnostics-raw-export", "gtk-diagnostics-structured", "gtk-diagnostics-volume", "gtk-diagnostics-states", "gtk-diagnostics-navigation", "gtk-detail", "gtk-llm-settings", "gtk-maintenance", "gtk-constellations", "gtk-recommendations", "gtk-public-fault", "gtk-bnf-covers", "gtk-optimizer-handoff", "gtk-reader-inspection", "gtk-reader-target-refresh", "gtk-capture-session", "gtk-modern-light"} and report_data.get("status") != "PASS":
                    assertion_error = report_data.get("error") or "Recette GTK P0 incomplète"
                    returncode = 1
            minimum_change = scenario.get("min_visual_change_ratio")
            # Keep observed counters on every scenario. After product fix
            # #2466 proved zero criticals in the four former reproductions,
            # those scenarios additionally enforce zero as a regression gate.
            # No log filtering and no raw GTK payloads in public verdicts.
            layout_problem = gtk_layout_critical_failure(gtk_critical)
            if layout_problem:
                _event(trace_path, name, "gtk_layout_critical_observed",
                       gtk_layout_critical=gtk_critical)
            if returncode == 0 and minimum_change is not None:
                if visual_change_ratio is None:
                    assertion_error = "Le rapport de capture ne contient pas visual_change_ratio."
                elif visual_change_ratio < minimum_change:
                    assertion_error = (
                        f"Navigation non observée: visual_change_ratio={visual_change_ratio:.4f} "
                        f"< {minimum_change:.4f}."
                    )
                if assertion_error:
                    returncode = 1
                    with stderr_path.open("a", encoding="utf-8") as stderr:
                        stderr.write(assertion_error + "\n")
            if returncode == 0:
                geometry_regression = gtk_layout_zero_gate(name, gtk_critical)
                if geometry_regression is not None:
                    assertion_error = geometry_regression
                    returncode = 1
            _event(
                trace_path, name, "scenario_end",
                returncode=returncode,
                screenshot=png.exists(),
                report=report.exists(),
                visual_change_ratio=visual_change_ratio,
                assertion_error=assertion_error,
                gtk_layout_critical=gtk_critical,
            )
            results.append({
                "scenario": name,
                "plugin": scenario["plugin"],
                "description": scenario["description"],
                "returncode": returncode,
                "visual_change_ratio": visual_change_ratio,
                "assertion_error": assertion_error,
                "gtk_layout_critical": gtk_critical,
                "gtk_layout_phase": gtk_phases if name.startswith(("mainwindow-baseline-", "maintenance-tools-")) else {},
                "report": str(report),
                "screenshot": str(png) if png.exists() else None,
                "stdout": str(stdout_path),
                "stderr": str(stderr_path),
                "trace": str(trace_path),
            })
            if returncode:
                # Temporary #8766 diagnostic: fixed scenario and bounded code.
                if (name in SCENARIOS and type(returncode) is int
                        and -255 <= returncode <= 255):
                    print(f"::error::E2E_DIAG scenario={name} returncode={returncode}", flush=True)
                (args.out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
                return returncode

    (args.out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
