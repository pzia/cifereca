from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_ICON = "go-home-symbolic"
REMOVED_ICON = "view-dashboard-symbolic"


class TestHomeIcon8747(unittest.TestCase):
    def test_no_view_dashboard_symbolic_remains_in_source(self):
        offenders = []
        for path in (ROOT / "src").rglob("*.py"):
            if "tests" in path.parts:
                continue
            if REMOVED_ICON in path.read_text(encoding="utf-8"):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])

    def test_builtin_ui_dashboard_uses_go_home_symbolic(self):
        source = (ROOT / "src" / "cifereca" / "builtin_ui" / "pages.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        definitions = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "definitions":
                        definitions = ast.literal_eval(node.value)
                        break
        self.assertIsNotNone(definitions)
        self.assertIn(("dashboard", "Accueil", EXPECTED_ICON, "usage"), definitions)

    def test_home_plugin_dashboard_uses_go_home_symbolic(self):
        source = (ROOT / "src" / "plugins" / "home-page" / "cifereca_home.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        found = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "UiPageContribution"
                and len(node.args) >= 3
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "dashboard"
            ):
                found.append(
                    (
                        node.args[0].value,
                        node.args[1].value,
                        node.args[2].value,
                        node.args[5].value if len(node.args) >= 6 else "usage",
                    )
                )
        self.assertEqual(found, [("dashboard", "Accueil", EXPECTED_ICON, "usage")])

    def test_main_window_nav_items_dashboard_uses_go_home_symbolic(self):
        source = (ROOT / "src" / "cifereca" / "gui" / "main_window.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        nav_items = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "NAV_ITEMS":
                        nav_items = ast.literal_eval(node.value)
                        break
        self.assertIsNotNone(nav_items)
        self.assertIn(("dashboard", "Accueil", EXPECTED_ICON), nav_items)


if __name__ == "__main__":
    unittest.main()
