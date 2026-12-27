#!/usr/bin/env python3
"""Fail-closed E2E GTK scenario selection (issue #1236)."""
from __future__ import annotations
import argparse
from pathlib import Path

THEME = ("modern-light-1366", "modern-light-1600")
LLM = ("llm-settings-1366", "llm-settings-1600")
MAINT_GLOBAL = ("maintenance-tools-920", "maintenance-tools-1024", "maintenance-tools-1280", "maintenance-tools-1366", "maintenance-tools-1600", "maintenance-tools-1728")
MAINT_ORGANIZER = ("maintenance-organizer-1366",)
MAINT_ORIGIN = ("maintenance-origin-1366",)
MAINT_DERIVED = ("maintenance-derived-1366",)
MAINT = MAINT_GLOBAL + MAINT_ORGANIZER + MAINT_ORIGIN + MAINT_DERIVED
# P0 source operations affect the real Synchronisation page even when no
# GTK module changes. Baselines cover source rows, exact account targeting,
# preview/audit gating and independent inventory/acquisition feedback.
SYNC_CORE = ("mainwindow-baseline-1366", "mainwindow-baseline-1600")
SYNC_PRODUCERS = frozenset((
    "src/cifereca/brokers.py",
    "src/cifereca/core/source_materialization.py",
    "src/cifereca/core/numilog_materialization_startup.py",
    "src/cifereca/core/numilog_materialization_checkpoint.py",
    "src/cifereca/core/selected_owned_search.py",
    "src/cifereca/core/selected_source_offer.py",
    "src/cifereca/core/explicit_owned_canonical.py",
    "src/cifereca/core/loan_local_preparation.py",
    "src/cifereca/core/loan_provider_delivery.py",
    "src/cifereca/core/manual_acsm_import.py",
    "src/cifereca/core/sync_coordination.py",
))
CAPTURE_GTK = ("capture-session-gtk-1366", "capture-session-text-gtk-1366")
BUSY_GTK = ("task-busy-settings-1366",)
# Required product widths. The 1700px field reproduction (#4682) is opt-in,
# not a supported CI acceptance target. It remains runnable explicitly via
# `python3 e2e/run.py --scenario book-detail-1700 --out ...`.
BOOK_DETAIL = ("book-detail-960", "book-detail-1280", "book-detail-1300", "book-detail-1366", "book-detail-1600")
PLUGIN_SCROLL = ("plugin-manager-scroll-1024", "plugin-manager-scroll-1366")
OPTIONAL_UX = ("book-detail-1700",)
BNF_COVERS = ("bnf-covers-1366",)
HOME = ("mainwindow-baseline-1366", "mainwindow-baseline-1600")
SEARCH_GTK = ("search-filter-p0", "search-filter-1024", "search-filter-1366", "search-filter-1600")
CORE = SEARCH_GTK + BOOK_DETAIL + PLUGIN_SCROLL + ("mainwindow-baseline-1366",
        "mainwindow-baseline-1600",) + CAPTURE_GTK + ("startup", "core-navigation") + LLM + MAINT + ("public-fault-search-1366", "kobo-fault-search-1366", "baen-fault-search-1366")
DIAG = ("diagnostics-1366", "diagnostics-raw-export-1366", "diagnostics-large-1600", "diagnostics-states-1366",
        "diagnostics-structured-1366", "diagnostics-volume-1366",
        "diagnostics-navigation-1366", "diagnostics-navigation-slow-1366")
# CI smoke for P1 bibliographic detail plugins (#1599). These existing GTK
# scenarios are regression guards, not plugin-specific acceptance evidence.
DETAIL = BOOK_DETAIL + ("mainwindow-baseline-1366",
          "mainwindow-baseline-1600")
CONSTELLATIONS_GTK = ("constellations-detail-1366", "constellations-detail-1600")
CONSTELLATIONS = DETAIL + CONSTELLATIONS_GTK
RECOMMENDATIONS_GTK = ("recommendations-detail-1024-hidpi", "recommendations-detail-1024", "recommendations-detail-1366", "recommendations-detail-1600")
RECOMMENDATIONS = DETAIL + RECOMMENDATIONS_GTK
OPTIMIZER_GTK = ("optimizer-handoff-1366", "optimizer-handoff-1600")
READER_INSPECTION_GTK = ("reader-usb-inspection-1024", "reader-usb-inspection-1366")
READER_TARGET_GTK = ("reader-target-refresh-1366", "reader-target-refresh-1600")
ALL = CORE + DIAG + CONSTELLATIONS_GTK + RECOMMENDATIONS_GTK + OPTIMIZER_GTK + BNF_COVERS + BUSY_GTK + THEME + READER_INSPECTION_GTK + READER_TARGET_GTK
SHELL = ("mainwindow-baseline-1366", "mainwindow-baseline-1600",
         *CAPTURE_GTK, "startup", "core-navigation", "diagnostics-navigation-1366",
         "diagnostics-navigation-slow-1366")
# MainWindow changes affect core/detail and Diagnostics navigation probes.
MAINWINDOW = tuple(dict.fromkeys(
    CORE + ("diagnostics-navigation-1366", "diagnostics-navigation-slow-1366")
    + RECOMMENDATIONS_GTK + BNF_COVERS + THEME
))
# The Diagnostics common probe is imported by every other Diagnostics probe;
# navigation probes also implement both MainWindow baseline scenarios.
DIAG_SHARED = DIAG + ("mainwindow-baseline-1366", "mainwindow-baseline-1600")
DIAG_STATES = ("diagnostics-states-1366", "diagnostics-navigation-1366",
               "diagnostics-navigation-slow-1366",
               "mainwindow-baseline-1366", "mainwindow-baseline-1600")

LOCAL_GUI = {
    "modern_light_theme.py": THEME,
    "shell_stylesheet_controller.py": THEME,
    "action_layout.py": BOOK_DETAIL,
    "action_widgets.py": BOOK_DETAIL + RECOMMENDATIONS_GTK,
    "book_facets.py": SEARCH_GTK + BOOK_DETAIL,
    # Book-detail and diagnostics navigation probes import the shared cells.
    "book_widgets.py": (SEARCH_GTK + BOOK_DETAIL + PLUGIN_SCROLL + HOME
                        + ("diagnostics-navigation-1366", "diagnostics-navigation-slow-1366")
                        + RECOMMENDATIONS_GTK + BNF_COVERS),
    "cover_loader.py": BOOK_DETAIL + RECOMMENDATIONS_GTK + BNF_COVERS,
    "cover_preview.py": BOOK_DETAIL,
    "plugin_manager_page.py": PLUGIN_SCROLL,
    "facet_text.py": SEARCH_GTK,
    "query_controls.py": SEARCH_GTK + ("core-navigation",),
    # The dedicated plugin scroll scenarios use book_detail_probe.py, whose
    # import graph includes query_model even when its short path skips search.
    "query_model.py": SEARCH_GTK + BOOK_DETAIL + PLUGIN_SCROLL + BNF_COVERS,
    "search_intent.py": SEARCH_GTK,
    "settings_ai_actions.py": LLM,
    "settings_ai_section.py": LLM,
    "settings_lifetime.py": LLM,
    "llm_settings.py": LLM,
    "maintenance_tools.py": MAINT,
    "reader_usb_preview_actions.py": READER_INSPECTION_GTK,
    "reader_page_controller.py": READER_INSPECTION_GTK + READER_TARGET_GTK,
    "reader_pairing_actions.py": READER_INSPECTION_GTK + READER_TARGET_GTK,
    "reader_format_actions.py": READER_INSPECTION_GTK + READER_TARGET_GTK,
    "reader_intent_actions.py": READER_TARGET_GTK,
    "reader_sync_actions.py": READER_TARGET_GTK,
    "reader_local_actions.py": READER_TARGET_GTK,
    "library_usb_intents.py": READER_TARGET_GTK,
    "reader_usb_execute_actions.py": READER_TARGET_GTK,
    "reader_target_actions.py": READER_TARGET_GTK,
    "maintenance_result_view.py": MAINT,
    "maintenance_line_progress.py": MAINT,
    "maintenance_line_widgets.py": MAINT,
}
PROBES = {
    "e2e/modern_light_theme_probe.py": THEME,
    "e2e/modern_light_review.py": THEME,
    "e2e/task_busy_settings_probe.py": BUSY_GTK,
    "e2e/capture_session_gtk_probe.py": CAPTURE_GTK,
    "e2e/public_fault_search_probe.py": ("public-fault-search-1366", "kobo-fault-search-1366", "baen-fault-search-1366"),
    "e2e/book_detail_probe.py": BOOK_DETAIL + PLUGIN_SCROLL,
    # Conservative AST import-graph rule: the shared detail probe imports
    # this helper conditionally, so keep detail consumers selected too.
    "e2e/plugin_manager_scroll_contract.py": BOOK_DETAIL + PLUGIN_SCROLL,
    "e2e/bnf_cover_probe.py": BNF_COVERS,
    "e2e/constellations_detail_probe.py": CONSTELLATIONS_GTK + THEME,
    "e2e/recommendations_detail_probe.py": RECOMMENDATIONS_GTK,
    "e2e/optimizer_handoff_probe.py": OPTIMIZER_GTK,
    "e2e/reader_usb_inspection_probe.py": READER_INSPECTION_GTK,
    "e2e/reader_target_refresh_probe.py": READER_TARGET_GTK,
    "e2e/llm_settings_probe.py": LLM,
    "e2e/maintenance_tools_probe.py": MAINT,
    "e2e/search_filter_probe.py": SEARCH_GTK,
    "e2e/diagnostics_page_probe.py": DIAG_SHARED,
    "e2e/diagnostics_raw_export_probe.py": ("diagnostics-raw-export-1366",),
    "e2e/diagnostics_states_probe.py": DIAG_STATES,
    "e2e/diagnostics_structured_probe.py": ("diagnostics-structured-1366",),
    "e2e/diagnostics_volume_probe.py": ("diagnostics-volume-1366",),
    "e2e/diagnostics_navigation_probe.py": (
        "diagnostics-navigation-1366", "diagnostics-navigation-slow-1366",
        "mainwindow-baseline-1366", "mainwindow-baseline-1600"),
}
GLOBAL = {
    "e2e/run.py", "pyproject.toml",
    "scripts/ci-select-e2e.py", "scripts/ci-select-core-tests.py",
    "scripts/ci-install-gtk-e2e-runtime.sh",
    "environnements/openai-chat-debian/capture_app.py",
    ".github/workflows/e2e-smoke.yml",
    "tests/test_e2e_runner_contract.py",
    "tests/test_ci_select_e2e.py",
    # tests/test_e2e_ci_paths.py inspects path filters only: PR CI validates
    # it; E2E Smoke still runs synthetic checks, not the 35 GTK scenarios.
}

def select(paths: list[str], *, full: bool = False) -> tuple[str, ...]:
    if full:
        return ALL
    changed = [p.strip() for p in paths if p.strip()]
    if not changed:
        return ALL  # empty diff is not a silent pass
    selected: set[str] = set()
    for path in changed:
        # Explicit standalone synthetic load tool: no application/GTK imports,
        # provider calls or runtime configuration. Its tests run in Core CI.
        if path in {
            "scripts/benchmark_task_admission.py",
            "scripts/ci_coreui_storage_boundary.py",
        }:
            continue
        # Only explicit release packaging reads this version snapshot. A
        # routine plugin bump must not expand GTK validation to unrelated pages.
        if path.endswith((".md", ".rst", ".txt")) or path == "src/cifereca/plugin-release.json":
            continue
        if path in GLOBAL or path.startswith("e2e/fixtures/"):
            return ALL
        if path in PROBES:
            selected.update(PROBES[path])
        elif path.startswith("e2e/"):
            return ALL  # unknown or shared E2E helper
        elif path.startswith("src/plugins/provider-bnf-pret/"):
            selected.update(BNF_COVERS)
        elif path.startswith("src/plugins/maintenance-page/"):
            selected.update(MAINT)
        elif path.startswith("src/plugins/maintenance-library-organizer/"):
            selected.update(MAINT_GLOBAL + MAINT_ORGANIZER)
        elif path.startswith("src/plugins/maintenance-local-origin/"):
            selected.update(MAINT_GLOBAL + MAINT_ORIGIN)
        elif path.startswith("src/plugins/maintenance-derived-variants/"):
            selected.update(MAINT_GLOBAL + MAINT_DERIVED)
        elif path.startswith("src/plugins/diagnostics-page/"):
            selected.update(DIAG)
        elif path.startswith("src/plugins/home-page/"):
            selected.update(HOME)
        elif path.startswith("src/plugins/constellations/"):
            selected.update(CONSTELLATIONS)
        elif path.startswith("src/plugins/recommendations/"):
            selected.update(RECOMMENDATIONS)
        elif path.startswith("src/plugins/epub_optimizer/"):
            selected.update(OPTIMIZER_GTK)
        elif path == "src/cifereca/core/provider_loan_renewal.py":
            selected.update(BOOK_DETAIL)
        elif path == "src/cifereca/core/device_usb_declarations.py":
            selected.update(READER_INSPECTION_GTK + READER_TARGET_GTK)
        elif path in SYNC_PRODUCERS:
            selected.update(SYNC_CORE)
        elif path.startswith("src/cifereca/builtin_ui/"):
            selected.update(SHELL)
        elif path == "src/cifereca/gui/main_window.py":
            selected.update(MAINWINDOW)
        elif path in ("src/cifereca/app.py", "src/cifereca/gui/shell_model.py",
                      "src/cifereca/gui/navigation_history.py"):
            selected.update(SHELL)
        elif path.startswith("src/cifereca/gui/"):
            component = path.removeprefix("src/cifereca/gui/")
            if component not in LOCAL_GUI:
                return ALL
            selected.update(LOCAL_GUI[component])
        elif path.startswith("tests/") and path.endswith(".py"):
            continue  # unrelated test alongside a known UI change
        else:
            return ALL  # unknown dependency in an otherwise targeted PR
    return tuple(name for name in ALL if name in selected)

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--changed-files", type=Path)
    selection.add_argument("--full", action="store_true")
    selection.add_argument("--scenario", choices=ALL + OPTIONAL_UX)
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1)
    parser.add_argument("--github-output", type=Path, required=True)
    args = parser.parse_args(argv)
    if (not 1 <= args.shard_count <= 8
            or not 0 <= args.shard_index < args.shard_count):
        parser.error("invalid GTK shard index/count")
    paths = args.changed_files.read_text(encoding="utf-8").splitlines() if args.changed_files else []
    total_scenarios = (args.scenario,) if args.scenario else select(paths, full=args.full)
    mode = "manual-targeted" if args.scenario else (
        "full" if total_scenarios == ALL else "selected" if total_scenarios else "docs-only"
    )
    # Exact, stable modulo partition. The union is the entire selected gate,
    # not a reduced acceptance suite; every scenario executes exactly once.
    scenarios = tuple(
        scenario for index, scenario in enumerate(total_scenarios)
        if index % args.shard_count == args.shard_index
    )
    with args.github_output.open("a", encoding="utf-8") as output:
        output.write("scenarios=" + " ".join(scenarios) + "\n")
        output.write(f"count={len(scenarios)}\n")
        output.write(f"total={len(ALL)}\n")
        output.write(f"mode={mode}\n")
        output.write(f"shard_index={args.shard_index}\n")
        output.write(f"shard_count={args.shard_count}\n")
    print(f"GTK E2E selection: {len(scenarios)}/{len(ALL)} "
          f"(shard {args.shard_index + 1}/{args.shard_count}): "
          f"{', '.join(scenarios) or 'none'}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
