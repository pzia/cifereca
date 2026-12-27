"""P0-safe and frugal GTK path routing for issue #1236."""
from __future__ import annotations
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("select_e2e", ROOT / "scripts/ci-select-e2e.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

class SelectionTests(unittest.TestCase):
    def test_manual_dispatch_selects_only_the_requested_scenario(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            self.assertEqual(mod.main([
                "--scenario", "search-filter-1024", "--github-output", str(output),
            ]), 0)
            fields = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual(fields["scenarios"], "search-filter-1024")
            self.assertEqual(fields["count"], "1")
            self.assertEqual(fields["mode"], "manual-targeted")

    def test_manual_dispatch_rejects_unknown_or_multiple_scenarios(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            for scenario in ("unknown", "search-filter-p0 search-filter-1024"):
                with self.subTest(scenario=scenario), self.assertRaises(SystemExit) as exc:
                    mod.main(["--scenario", scenario, "--github-output", str(output)])
                self.assertEqual(exc.exception.code, 2)
                self.assertFalse(output.exists())

    def test_modern_light_scenarios_follow_scoped_css_and_real_probe(self):
        self.assertEqual(mod.THEME, ("modern-light-1366", "modern-light-1600"))
        for path in ("src/cifereca/gui/modern_light_theme.py",
                     "src/cifereca/gui/shell_stylesheet_controller.py",
                     "e2e/modern_light_theme_probe.py",
                     "e2e/modern_light_review.py"):
            self.assertEqual(mod.select([path]), mod.THEME, path)
        self.assertTrue(set(mod.THEME).issubset(set(mod.MAINWINDOW)))
        self.assertEqual(mod.select(["e2e/constellations_detail_probe.py"]),
                         mod.CONSTELLATIONS_GTK + mod.THEME)

    def test_exact_runner_scenarios(self):
        spec = importlib.util.spec_from_file_location("runner", ROOT / "e2e/run.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        self.assertEqual(set(mod.ALL) | set(mod.OPTIONAL_UX), set(runner.SCENARIOS))
        self.assertEqual(set(mod.ALL) & set(mod.OPTIONAL_UX), set())
        self.assertEqual(mod.OPTIONAL_UX, ("book-detail-1700",))
        self.assertEqual(len(mod.ALL), 55)
        self.assertEqual(mod.SEARCH_GTK, ("search-filter-p0", "search-filter-1024", "search-filter-1366", "search-filter-1600"))
        self.assertEqual(mod.PLUGIN_SCROLL, ("plugin-manager-scroll-1024", "plugin-manager-scroll-1366"))
        self.assertEqual(runner.SCENARIOS["search-filter-1024"]["width"], 1024)
        self.assertEqual(runner.SCENARIOS["search-filter-1024"]["height"], 768)
        for width, height in ((1366, 900), (1600, 1000)):
            scenario = runner.SCENARIOS[f"search-filter-{width}"]
            self.assertEqual(scenario["runner"], "gtk-probe")
            self.assertEqual(scenario["fixture"], "search-filters")
            self.assertEqual((scenario["width"], scenario["height"]), (width, height))
            self.assertEqual(
                mod.select(["e2e/search_filter_probe.py"]), mod.SEARCH_GTK
            )
        self.assertEqual(runner.SCENARIOS["recommendations-detail-1024"]["width"], 1024)
        self.assertEqual(runner.SCENARIOS["recommendations-detail-1024"]["height"], 768)
        hidpi = runner.SCENARIOS["recommendations-detail-1024-hidpi"]
        self.assertEqual((hidpi["width"], hidpi["height"], hidpi["scale"]), (1024, 768, 2))
        self.assertIn("maintenance-tools-920", mod.ALL)
        self.assertIn("maintenance-tools-1024", mod.ALL)
        self.assertIn("maintenance-tools-1728", mod.ALL)
        self.assertEqual(mod.select(["e2e/maintenance_tools_probe.py"]), mod.MAINT)
        self.assertIn("public-fault-search-1366", mod.ALL)
        self.assertIn("kobo-fault-search-1366", mod.ALL)
        self.assertIn("book-detail-960", mod.ALL)
        self.assertIn("book-detail-1280", mod.ALL)
        self.assertIn("book-detail-1300", mod.ALL)
        self.assertNotIn("book-detail-1700", mod.ALL)
        self.assertIn("book-detail-1700", runner.SCENARIOS)
        self.assertEqual(mod.select([], full=True), mod.ALL)
        self.assertNotIn("book-detail-1700", mod.select(["e2e/book_detail_probe.py"]))
        self.assertNotIn("book-detail-1700", mod.select(["src/cifereca/gui/main_window.py"]))
        self.assertNotIn("book-detail-1700", mod.select(["some-unknown-file.py"]))
        self.assertEqual([name for name, _ in runner.select("book-detail-1700", None)],
                         ["book-detail-1700"])
        self.assertEqual(runner.SCENARIOS["book-detail-1300"]["height"], 768)
        self.assertTrue(runner.SCENARIOS["book-detail-1300"]["geometry_1300"])

    def test_plugin_manager_scroll_is_standalone_and_selected_by_own_fixture(self):
        runner_spec = importlib.util.spec_from_file_location("runner", ROOT / "e2e/run.py")
        runner = importlib.util.module_from_spec(runner_spec)
        runner_spec.loader.exec_module(runner)
        for name, width in (
            ("plugin-manager-scroll-1024", 1366),
            ("plugin-manager-scroll-1366", 1600),
        ):
            scenario = runner.SCENARIOS[name]
            self.assertEqual(scenario["runner"], "gtk-detail")
            self.assertTrue(scenario["plugin_scroll_only"])
            self.assertEqual(scenario["width"], width)
        self.assertEqual(
            mod.select(["e2e/plugin_manager_scroll_contract.py"]), mod.BOOK_DETAIL + mod.PLUGIN_SCROLL)
        self.assertEqual(
            mod.select(["src/cifereca/gui/plugin_manager_page.py"]), mod.PLUGIN_SCROLL)
        self.assertEqual(
            mod.select(["e2e/book_detail_probe.py"]),
            tuple(name for name in mod.ALL if name in mod.BOOK_DETAIL + mod.PLUGIN_SCROLL))
        self.assertTrue(set(mod.PLUGIN_SCROLL).issubset(set(mod.CORE)))
        self.assertFalse(set(mod.PLUGIN_SCROLL) & set(mod.BOOK_DETAIL))

    def test_renewal_preflight_selects_exact_loan_detail_gtk_probes(self):
        self.assertEqual(
            mod.select(["src/cifereca/core/provider_loan_renewal.py"]),
            mod.BOOK_DETAIL,
        )

    def test_p1_5178_task_busy_settings_is_an_explicit_gtk_contract(self):
        self.assertEqual(mod.BUSY_GTK, ("task-busy-settings-1366",))
        self.assertEqual(mod.select(["e2e/task_busy_settings_probe.py"]), mod.BUSY_GTK)
        self.assertIn("task-busy-settings-1366", mod.select(["src/cifereca/gui/task_runner.py"]))

    def test_p1_4118_bnf_real_gtk_cover_gate_is_routed_to_producer_and_ui(self):
        self.assertEqual(mod.BNF_COVERS, ("bnf-covers-1366",))
        for path in (
            "e2e/bnf_cover_probe.py",
            "src/plugins/provider-bnf-pret/cifereca_bnf_pret_web.py",
            "src/plugins/provider-bnf-pret/cifereca_bnf_pret.py",
        ):
            self.assertEqual(mod.select([path]), mod.BNF_COVERS)
        for path in (
            "src/cifereca/gui/book_widgets.py",
            "src/cifereca/gui/cover_loader.py",
            "src/cifereca/gui/query_model.py",
            "src/cifereca/gui/main_window.py",
        ):
            self.assertIn("bnf-covers-1366", mod.select([path]))

    def test_4093_capture_gtk_smoke_is_selected_for_gui_entry_and_probe(self):
        self.assertEqual(
            mod.select(["e2e/capture_session_gtk_probe.py"]),
            mod.CAPTURE_GTK,
        )
        self.assertEqual(
            mod.CAPTURE_GTK,
            ("capture-session-gtk-1366", "capture-session-text-gtk-1366"),
        )
        for scenario in mod.CAPTURE_GTK:
            self.assertIn(scenario, mod.select(["src/cifereca/app.py"]))

    def test_2800_optimizer_native_handoff_selected_for_real_plugin_changes(self):
        self.assertEqual(
            mod.select(["src/plugins/epub_optimizer/cifereca_epub_optimizer_plugin.py"]),
            mod.OPTIMIZER_GTK,
        )
        self.assertEqual(
            mod.select(["src/plugins/epub_optimizer/tests/test_mounted_artifact_handoff_p1_2800.py"]),
            mod.OPTIMIZER_GTK,
        )
        self.assertEqual(
            mod.select(["e2e/optimizer_handoff_probe.py"]),
            mod.OPTIMIZER_GTK,
        )
        self.assertEqual(set(mod.OPTIMIZER_GTK), {
            "optimizer-handoff-1366", "optimizer-handoff-1600",
        })

    def test_1127_settings_actions_select_real_gtk_at_both_widths(self):
        for path in ("src/cifereca/gui/settings_ai_actions.py",
                     "src/cifereca/gui/settings_ai_section.py",
                     "src/cifereca/gui/settings_lifetime.py",
                     "e2e/llm_settings_probe.py"):
            self.assertEqual(mod.select([path]), mod.LLM, path)
        self.assertTrue(set(mod.LLM).issubset(set(mod.MAINWINDOW)))

    def test_p0_sync_core_changes_select_both_real_source_gtk_baselines(self):
        for path in (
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
        ):
            self.assertEqual(mod.select([path]), mod.SYNC_CORE, path)
        self.assertEqual(
            set(mod.select([
                "src/cifereca/brokers.py",
                "src/cifereca/gui/sync_controller.py",
            ])),
            set(mod.ALL),
        )  # Unknown direct GUI owner remains fail-closed to full E2E.

    def test_1358_maintenance_safety_selected_at_both_widths(self):
        for path in ("src/cifereca/gui/maintenance_tools.py", "src/cifereca/gui/maintenance_result_view.py", "e2e/maintenance_tools_probe.py"):
            self.assertEqual(mod.select([path]), mod.MAINT)
        self.assertTrue(set(mod.MAINT).issubset(set(mod.MAINWINDOW)))

    def test_1492_line_progress_dependencies_select_maintenance_at_both_widths(self):
        paths = ("src/cifereca/gui/maintenance_line_progress.py",
                 "src/cifereca/gui/maintenance_line_widgets.py")
        for path in paths:
            self.assertEqual(mod.select([path]), mod.MAINT, path)
        self.assertEqual(mod.select(list(paths) + [
            "src/cifereca/gui/maintenance_tools.py",
            "e2e/maintenance_tools_probe.py",
        ]), mod.MAINT)
        self.assertEqual(set(mod.select(list(paths) + [
            "src/cifereca/gui/main_window.py",
        ])), set(mod.MAINWINDOW))

    def test_volume_only(self):
        self.assertEqual(mod.select(["e2e/diagnostics_volume_probe.py"]),
                         ("diagnostics-volume-1366",))

    def test_home_plugin_changes_select_existing_native_baselines_at_both_widths(self):
        for path in ("src/plugins/home-page/cifereca_home.py",
                     "src/plugins/home-page/cifereca-plugin.json",
                     "src/plugins/home-page/tests/test_owned_loan_summary_1867.py"):
            self.assertEqual(mod.select([path]), mod.HOME, path)
        self.assertEqual(set(mod.HOME), {
            "mainwindow-baseline-1366", "mainwindow-baseline-1600",
        })
        self.assertTrue(set(mod.HOME).issubset(set(mod.ALL)))

    def test_diagnostics_all_seven(self):
        for path in ("src/plugins/diagnostics-page/page.py",):
            self.assertEqual(set(mod.select([path])), set(mod.DIAG))

    def test_1599_detail_plugin_changes_select_gtk_smoke(self):
        self.assertEqual(mod.select(["src/plugins/constellations/view_model.py"]), mod.CONSTELLATIONS)
        self.assertEqual(mod.select(["src/plugins/recommendations/page.py"]), mod.RECOMMENDATIONS)
        self.assertEqual(mod.select(["e2e/constellations_detail_probe.py"]), mod.CONSTELLATIONS_GTK + mod.THEME)
        self.assertEqual(mod.select(["e2e/recommendations_detail_probe.py"]), mod.RECOMMENDATIONS_GTK)

    def test_1599_constellations_real_gtk_both_widths(self):
        assert set(mod.CONSTELLATIONS_GTK) == {
            "constellations-detail-1366", "constellations-detail-1600",
        }
        assert set(mod.CONSTELLATIONS_GTK).issubset(set(mod.CONSTELLATIONS))
        for path in (
            "src/plugins/constellations/constellations_page.py",
            "src/plugins/constellations/constellations.py",
        ):
            assert set(mod.CONSTELLATIONS_GTK).issubset(set(mod.select([path])))

    def test_p1_774_recommendations_gtk_three_effective_widths(self):
        assert set(mod.RECOMMENDATIONS_GTK) == {
            "recommendations-detail-1024-hidpi",
            "recommendations-detail-1024",
            "recommendations-detail-1366", "recommendations-detail-1600",
        }
        assert set(mod.RECOMMENDATIONS_GTK).issubset(set(mod.RECOMMENDATIONS))
        for path in (
            "src/plugins/recommendations/recommendations.py",
            "src/plugins/recommendations/recommendation_engine.py",
        ):
            assert set(mod.RECOMMENDATIONS_GTK).issubset(set(mod.select([path])))

    def test_mainwindow_both_baselines_and_cross_domain(self):
        self.assertEqual(set(mod.select(["src/cifereca/gui/main_window.py"])),
                         set(mod.MAINWINDOW))
        self.assertEqual(set(mod.select(["src/cifereca/builtin_ui/library.py"])),
                         set(mod.SHELL))
        self.assertEqual(set(mod.select(["src/cifereca/app.py"])), set(mod.SHELL))

    def test_local_widget(self):
        self.assertEqual(mod.select(["src/cifereca/gui/book_widgets.py"]),
                         mod.SEARCH_GTK + mod.BOOK_DETAIL + mod.PLUGIN_SCROLL + mod.HOME
                         + ("diagnostics-navigation-1366", "diagnostics-navigation-slow-1366")
                         + mod.RECOMMENDATIONS_GTK + mod.BNF_COVERS)
        self.assertEqual(mod.select(["src/cifereca/gui/cover_loader.py"]),
                         mod.BOOK_DETAIL + mod.RECOMMENDATIONS_GTK + mod.BNF_COVERS)

    def test_p1_3687_search_1024_selected_for_shared_local_filters(self):
        self.assertEqual(
            mod.select(["e2e/search_filter_probe.py"]), mod.SEARCH_GTK,
        )
        for path in (
            "src/cifereca/gui/query_controls.py",
            "src/cifereca/gui/query_model.py",
            "src/cifereca/gui/book_facets.py",
            "src/cifereca/gui/book_widgets.py",
        ):
            selected = mod.select([path])
            self.assertTrue(set(mod.SEARCH_GTK).issubset(selected), path)

    def test_1269_diagnostics_shared_probe_keeps_transitive_consumers(self):
        self.assertEqual(
            set(mod.select(["e2e/diagnostics_page_probe.py"])),
            set(mod.DIAG_SHARED),
        )
        self.assertEqual(len(mod.DIAG_SHARED), 10)
        self.assertEqual(set(mod.DIAG), set(mod.DIAG_SHARED) -
                         {"mainwindow-baseline-1366", "mainwindow-baseline-1600"})

    def test_1269_diagnostics_states_probe_keeps_navigation_and_baselines(self):
        selected = mod.select(["e2e/diagnostics_states_probe.py"])
        self.assertEqual(set(selected), set(mod.DIAG_STATES))
        self.assertEqual(len(selected), 5)

    def test_1269_query_model_keeps_book_detail_consumers(self):
        selected = mod.select(["src/cifereca/gui/query_model.py"])
        self.assertEqual(set(selected), set(mod.SEARCH_GTK + mod.BOOK_DETAIL + mod.PLUGIN_SCROLL + mod.BNF_COVERS))

    def test_1269_mainwindow_imports_cover_core_diagnostics_navigation(self):
        selected = mod.select(["src/cifereca/gui/main_window.py"])
        self.assertEqual(set(selected), set(mod.MAINWINDOW))
        for name in mod.CORE + ("diagnostics-navigation-1366", "diagnostics-navigation-slow-1366"):
            self.assertIn(name, selected)

    def test_1269_probe_import_graph_never_silently_omits_a_consumer(self):
        """Guard future direct and transitive dependencies of GTK probes.

        Every import of a sibling E2E probe or a real GUI module must select
        the consumer scenario. Traversal is unnecessary: if every direct
        graph edge is covered, the selection also covers transitive edges.
        """
        import ast
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "runner_for_graph", ROOT / "e2e/run.py"
        )
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        entrypoints = {
            "gtk-capture-session": "capture_session_gtk_probe.py",
            "gtk-task-busy-settings": "task_busy_settings_probe.py",
            "gtk-probe": "search_filter_probe.py",
            "gtk-detail": "book_detail_probe.py",
            "gtk-llm-settings": "llm_settings_probe.py",
            "gtk-maintenance": "maintenance_tools_probe.py",
            "gtk-diagnostics": "diagnostics_page_probe.py",
            "gtk-diagnostics-raw-export": "diagnostics_raw_export_probe.py",
            "gtk-diagnostics-states": "diagnostics_states_probe.py",
            "gtk-diagnostics-structured": "diagnostics_structured_probe.py",
            "gtk-diagnostics-volume": "diagnostics_volume_probe.py",
            "gtk-diagnostics-navigation": "diagnostics_navigation_probe.py",
            "gtk-constellations": "constellations_detail_probe.py",
            "gtk-recommendations": "recommendations_detail_probe.py",
            "gtk-bnf-covers": "bnf_cover_probe.py",
        }
        # Optional UX reproductions remain targetable by name, but must not
        # enter the mandatory impact graph. Every required scenario still
        # has its source dependencies checked exhaustively.
        self.assertEqual(set(mod.ALL) | set(mod.OPTIONAL_UX),
                         set(runner.SCENARIOS))
        for scenario, descriptor in runner.SCENARIOS.items():
            if scenario in mod.OPTIONAL_UX:
                self.assertNotIn(scenario, mod.ALL)
                continue
            filename = entrypoints.get(descriptor.get("runner"))
            if filename is None:
                continue  # startup/core-navigation use the capture runner
            script = ROOT / "e2e" / filename
            tree = ast.parse(script.read_text(encoding="utf-8"))
            imported = []
            for node in ast.walk(tree):
                names = ([node.module] if isinstance(node, ast.ImportFrom)
                         else [alias.name for alias in node.names]
                         if isinstance(node, ast.Import) else [])
                imported.extend(name for name in names if name)
            for name in imported:
                if name.startswith("cifereca.gui."):
                    relative = "src/" + name.replace(".", "/") + ".py"
                elif "." not in name:
                    relative = "e2e/" + name + ".py"
                else:
                    continue
                if not (ROOT / relative).is_file():
                    continue
                self.assertIn(
                    scenario, mod.select([relative]),
                    f"{scenario} uses {relative} via {filename}",
                )


    def test_1354_release_snapshot_is_not_a_gtk_dependency(self):
        # Version snapshots are synchronized for an explicit release, not at
        # every plugin patch. Other unknown runtime paths stay fail-closed.
        snapshot = "src/cifereca/plugin-release.json"
        self.assertEqual(mod.select([snapshot]), ())
        self.assertEqual(mod.select([
            snapshot,
            "src/plugins/recommendations/recommendations.py",
            "src/plugins/recommendations/cifereca-plugin.json",
        ]), mod.RECOMMENDATIONS)
        self.assertEqual(mod.select([snapshot, "unknown/runtime.py"]), mod.ALL)

    def test_1354_workflow_uses_merge_base_not_unrelated_main_commits(self):
        workflow = (ROOT / ".github/workflows/e2e-smoke.yml").read_text(encoding="utf-8")
        self.assertIn('git diff --name-only "$BASE_SHA...$HEAD_SHA"', workflow)
        self.assertNotIn('git diff --name-only "$BASE_SHA" "$HEAD_SHA"', workflow)

    def test_shared_unknown_and_full_dispatch(self):
        for path in ("e2e/run.py", ".github/workflows/e2e-smoke.yml",
                     "scripts/ci-select-e2e.py", "e2e/unknown_probe.py",
                     "src/cifereca/gui/new_widget.py", "unknown/new_file.py"):
            self.assertEqual(mod.select([path]), mod.ALL, path)
        self.assertEqual(mod.select([]), mod.ALL)
        self.assertEqual(mod.select([], full=True), mod.ALL)

    def test_path_filter_contract_uses_synthetic_gate_not_gtk_replay(self):
        # The workflow still starts to check selector and publication policy;
        # Core PR CI runs the static path assertions directly.
        path = "tests/test_e2e_ci_paths.py"
        self.assertEqual(mod.select([path]), ())
        self.assertEqual(mod.select([path, "docs/notes.md"]), ())
        self.assertEqual(
            mod.select([path, "src/cifereca/gui/main_window.py"]),
            mod.MAINWINDOW,
        )
        self.assertEqual(mod.select([path, "unknown/runtime.py"]), mod.ALL)
        self.assertEqual(mod.select([path], full=True), mod.ALL)
        workflow = (ROOT / ".github/workflows/e2e-smoke.yml").read_text(encoding="utf-8")
        self.assertIn("      - 'tests/test_e2e_ci_paths.py'\n", workflow)
        self.assertIn("      - name: Test E2E scenario selector", workflow)
        self.assertIn("      - name: Validate privacy-safe E2E publication policy", workflow)


    def test_7100_independent_guided_maintenance_scenarios(self):
        for folder, scenario, selection in (
            ("maintenance-library-organizer", "maintenance-organizer-1366", mod.MAINT_ORGANIZER),
            ("maintenance-local-origin", "maintenance-origin-1366", mod.MAINT_ORIGIN),
            ("maintenance-derived-variants", "maintenance-derived-1366", mod.MAINT_DERIVED),
        ):
            self.assertIn(scenario, mod.ALL)
            self.assertEqual(mod.select(["src/plugins/" + folder + "/cifereca-plugin.json"]),
                             mod.MAINT_GLOBAL + selection)
        self.assertEqual(mod.select(["src/plugins/maintenance-page/cifereca-plugin.json"]), mod.MAINT)
        probe = (ROOT / "e2e/maintenance_tools_probe.py").read_text(encoding="utf-8")
        self.assertIn('--guided-only', probe)
        self.assertIn('P0_7100_single_installed_tool_optional', probe)
        self.assertIn('if args.guided_only:', probe)

    def test_docs_only(self):
        self.assertEqual(mod.select(["e2e/README.md", "docs/e2e-guide.md"]), ())
        self.assertEqual(mod.select(["docs/readme.md", "e2e/diagnostics_volume_probe.py"]),
                         ("diagnostics-volume-1366",))

    def test_cross_domain_union_and_unknown_fail_closed(self):
        selected = mod.select(["src/plugins/diagnostics-page/page.py",
                               "src/plugins/recommendations/page.py"])
        self.assertEqual(set(selected), set(mod.DIAG + mod.RECOMMENDATIONS))
        self.assertEqual(mod.select(["e2e/diagnostics_volume_probe.py", "unknown.cfg"]), mod.ALL)

    def test_test_contract_full(self):
        self.assertEqual(mod.select(["tests/test_e2e_runner_contract.py"]), mod.ALL)


    def test_p1_4985_failed_gtk_stage_is_closed_and_never_raw_exception(self):
        runner = (ROOT / "e2e/run.py").read_text(encoding="utf-8")
        source = (ROOT / "e2e/reader_target_refresh_probe.py").read_text(encoding="utf-8")
        assert "P1_4985_CLOSED_FAILURE_STAGE=" in runner
        assert 'report_data.get("closed_failure_phase")' in runner
        assert 'type(phase) is str and phase in closed_phases' in runner
        assert '"profile_b", "profile_a", "finish"' in runner
        # The additional native acceptance phases stay explicitly allowlisted.
        for phase in (
            "native_fixture", "native_configuration", "native_send",
            "native_conflict", "native_confirmation", "native_cancellation",
            "native_copy", "native_idempotence", "native_removal",
            "native_usb_a", "native_usb_b", "native_usb_isolation",
            "native_usb_b_source", "native_usb_b_profile", "native_usb_b_naming_dialog", "native_usb_b_naming_lease", "native_usb_b_naming_commit", "native_usb_b_naming_storage", "native_usb_b_menu", "native_usb_b_wish", "native_usb_b_reservation",
            "native_usb_discovery",
            "native_usb_preview", "native_usb_admission", "native_usb_copy_result", "native_usb_observation",
        ):
            self.assertIn(f'"{phase}"', runner)
            self.assertIn(f'"{phase}"', source)
        # Physical USB hardware is deliberately not emulated: the fixture
        # only detects disposable roots through the real local FS proof.
        self.assertIn('local_binding = dict(binding, metadata=local_proofs[reader])', source)
        self.assertIn('proof = real_attest(identity_id=owner, binding=local_binding,', source)
        self.assertIn('third_a = connect_usb("reader-a")', source)
        self.assertIn('third_b = connect_usb("reader-b")', source)
        assert '"closed_failure_phase"] = phase[0]' in source
        assert '"reservation_commit"' in source
        assert 'reserve_deadline[0] = monotonic() + 5.0' in source
        assert 'if len(found) != 1 or not found[0].get_mapped():' in source
        # A 1366px detail may put the secondary reservation action behind
        # the real overflow menu; the E2E must open it before clicking.
        assert 'found[0].get_parent() is getattr(bar, "overflow_box", None)' in source
        assert 'bar.overflow_popover.popup()' in source
        assert 'bar.overflow_button.get_mapped()' in source
        assert "P1_4985_GTK_CLOSED_STAGE=" in source
        # The real Core verdict is captured, never replaced with a fake
        # success, and the runner emits only independently closed codes.
        assert 'outcome = original_copy(**kwargs)' in source
        assert 'result = operation()' in source
        assert 'type(verdict) is str and verdict in closed_copy_verdicts' in runner
        assert 'P1_4985_CLOSED_COPY_RESULT=' in runner
        assert 'report_data.get("closed_copy_result")' in runner

    def test_p1_4985_real_mainwindow_reader_target_refresh_at_1366_and_1600(self):
        self.assertEqual(mod.READER_TARGET_GTK, (
            "reader-target-refresh-1366", "reader-target-refresh-1600",
        ))
        self.assertEqual(mod.select([
            "e2e/reader_target_refresh_probe.py",
        ]), mod.READER_TARGET_GTK)
        self.assertEqual(mod.select([
            "src/cifereca/gui/reader_target_actions.py",
        ]), mod.READER_TARGET_GTK)
        self.assertEqual(mod.select([
            "src/cifereca/gui/reader_intent_actions.py",
        ]), mod.READER_TARGET_GTK)
        self.assertEqual(mod.select([
            "src/cifereca/gui/reader_usb_execute_actions.py",
        ]), mod.READER_TARGET_GTK)
        self.assertEqual(mod.select([
            "src/cifereca/gui/reader_page_controller.py",
        ]), mod.READER_INSPECTION_GTK + mod.READER_TARGET_GTK)
        source = (ROOT / "e2e/reader_target_refresh_probe.py").read_text(
            encoding="utf-8",
        )
        for invariant in (
            "MainWindow(", "select_key(\"reader-book\")",
            'button.emit("clicked")', '"Chemin réservé"',
            "Adw.ActionRow", "profile_b", "profile_a", "unknown",
        ):
            self.assertIn(invariant, source)
        self.assertIn("no_plugins=True", source)
        for invariant in (
            "native_three_real_destinations_and_cross_profile_removal_isolation",
            "native_usb_b_real_copy_same_sha_other_profile",
            "native_reconnected_usb_a_real_copy",
            "native_real_copy_observe_progress_across_navigation",
            "ReaderUsbExecutionBrokerImpl", "UsbMassStorageTarget",
        ):
            self.assertIn(invariant, source)

    def test_p2_8774_usb_declaration_changes_select_real_reader_probes(self):
        expected = mod.READER_INSPECTION_GTK + mod.READER_TARGET_GTK
        for path in (
            "src/cifereca/core/device_usb_declarations.py",
            "src/cifereca/gui/reader_pairing_actions.py",
            "src/cifereca/gui/reader_format_actions.py",
        ):
            self.assertEqual(mod.select([path]), expected)
        self.assertEqual(mod.select([
            "scripts/ci_coreui_storage_boundary.py",
        ]), ())
        self.assertEqual(mod.select([
            "src/cifereca/gui/unknown_future_usb_action.py",
        ]), mod.ALL)

    def test_p1_6077_real_gtk_reader_inspection_is_a_scoped_and_honest_probe(self):
        self.assertEqual(mod.READER_INSPECTION_GTK, (
            "reader-usb-inspection-1024", "reader-usb-inspection-1366",
        ))
        for path in (
            "src/cifereca/gui/reader_usb_preview_actions.py",
            "src/cifereca/gui/reader_page_controller.py",
            "e2e/reader_usb_inspection_probe.py",
        ):
            self.assertEqual(
                mod.select([path]),
                mod.READER_INSPECTION_GTK + mod.READER_TARGET_GTK
                if path.endswith("reader_page_controller.py")
                else mod.READER_INSPECTION_GTK,
            )
        probe = (ROOT / "e2e/reader_usb_inspection_probe.py").read_text(
            encoding="utf-8",
        )
        self.assertIn('button.emit("clicked")', probe)
        self.assertIn('not XTEST', probe)
        self.assertIn("Gtk.Window(", probe)
        self.assertIn("inspect_usb_dry_run", probe)
        self.assertIn("no_implicit_usb_search_on_render", probe)
        self.assertIn("exact_mount_skips_native_folder_chooser", probe)
        self.assertIn("revoked_profile_cannot_start_new_gtk_scan", probe)

    def test_three_shards_cover_every_selected_scenario_exactly_once(self):
        # The fix reduces wall time, never acceptance coverage. Unknown Core
        # dependencies must still execute all 55 scenarios, just partitioned.
        cases = (
            ["src/cifereca/plugin_api/capability_projection.py"],
            ["src/plugins/home-page/cifereca_home.py"],
            ["src/cifereca/gui/book_widgets.py", "src/plugins/home-page/cifereca_home.py"],
            ["docs/README.md"],
        )
        for paths in cases:
            selected = mod.select(paths)
            with self.subTest(paths=paths), TemporaryDirectory() as temp:
                root = Path(temp)
                source = root / "changed-files"
                source.write_text("\n".join(paths) + "\n", encoding="utf-8")
                emitted = []
                for shard in range(3):
                    target = root / ("output-" + str(shard))
                    self.assertEqual(mod.main([
                        "--changed-files", str(source),
                        "--shard-count", "3", "--shard-index", str(shard),
                        "--github-output", str(target),
                    ]), 0)
                    result = dict(line.split("=", 1) for line in target.read_text().splitlines())
                    self.assertEqual(result["shard_index"], str(shard))
                    self.assertEqual(result["shard_count"], "3")
                    names = tuple(result["scenarios"].split())
                    self.assertEqual(int(result["count"]), len(names))
                    emitted.extend(names)
                self.assertEqual(len(emitted), len(selected))
                self.assertEqual(set(emitted), set(selected))
                self.assertEqual(len(set(emitted)), len(emitted))

    def test_invalid_shard_parameters_fail_before_publishing(self):
        with TemporaryDirectory() as temp:
            for count, index in ((0, 0), (9, 0), (3, -1), (3, 3)):
                target = Path(temp) / f"output-{count}-{index}"
                with self.subTest(count=count, index=index), self.assertRaises(SystemExit) as exc:
                    mod.main([
                        "--full", "--shard-count", str(count),
                        "--shard-index", str(index),
                        "--github-output", str(target),
                    ])
                self.assertEqual(exc.exception.code, 2)
                self.assertFalse(target.exists())

    def test_workflow_keeps_one_required_aggregated_gate_after_all_three_shards(self):
        source = (ROOT / ".github/workflows/e2e-smoke.yml").read_text(encoding="utf-8")
        self.assertIn("  startup:\n    name: E2E GTK · core\n    needs: [gtk_shards, synthetic_notice_matrix]", source)
        self.assertIn('test "$SHARDS_RESULT" = "success"', source)
        self.assertIn('test "$MATRIX_RESULT" = "success"', source)
        self.assertIn("MATRIX_RESULT: ${{ needs.synthetic_notice_matrix.result }}", source)
        self.assertIn("    strategy:\n      fail-fast: false\n      matrix:\n        shard: [0, 1, 2]", source)
        self.assertEqual(source.count('--shard-count 3 --shard-index "$E2E_SHARD_INDEX"'), 3)
        # Artifact API names are unique across matrix jobs, while raw probe
        # outputs remain unpublished.
        self.assertIn("name: e2e-core-summary-shard-${{ matrix.shard }}", source)
        self.assertNotIn("path: e2e-artifacts/", source)


if __name__ == "__main__":
    unittest.main()
