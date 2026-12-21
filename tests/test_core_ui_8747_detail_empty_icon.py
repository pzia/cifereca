"""Exercise the real empty-detail method with a bounded GTK theme fixture."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(("requested", "available", "display", "expected"), [
    ("book-open-symbolic", {"document-open-symbolic"}, True, "document-open-symbolic"),
    ("book-open-symbolic", {"book-open-symbolic", "document-open-symbolic"}, True, "book-open-symbolic"),
    ("system-search-symbolic", {"system-search-symbolic"}, True, "system-search-symbolic"),
    ("missing-symbolic", set(), True, None),
    ("book-open-symbolic", {"document-open-symbolic"}, False, None),
    ("", {"document-open-symbolic"}, True, None),
])
def test_empty_detail_resolves_only_available_icons(requested, available, display, expected):
    path = Path(__file__).resolve().parents[1] / "src/cifereca/gui/detail_panel.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    panel = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "DetailPanel")
    empty = next(node for node in panel.body if isinstance(node, ast.FunctionDef) and node.name == "empty")
    calls = []
    status = SimpleNamespace(
        set_title=lambda value: calls.append(("title", value)),
        set_description=lambda value: calls.append(("description", value)),
        set_icon_name=lambda value: calls.append(("icon", value)),
        set_vexpand=lambda value: calls.append(("expand", value)),
    )
    theme = SimpleNamespace(has_icon=lambda name: name in available)
    screen = object() if display else None
    def get_for_display(value):
        assert value is screen and value is not None
        return theme
    namespace = {
        "Adw": SimpleNamespace(StatusPage=lambda: status),
        "Gtk": SimpleNamespace(IconTheme=SimpleNamespace(get_for_display=get_for_display)),
        "clear_box": lambda box: calls.append(("clear", box)),
    }
    exec(compile(ast.Module(body=[empty], type_ignores=[]), str(path), "exec"), namespace)
    host = SimpleNamespace(
        content=object(), get_display=lambda: screen,
        _cancel_meta_request=lambda: calls.append(("cancel", True)),
        _clear_actions=lambda: calls.append(("actions", True)),
        _append_content=lambda widget: calls.append(("append", widget)),
    )
    namespace["empty"](host, "Consultation locale", "Observations en cache", requested)
    assert [value for kind, value in calls if kind == "icon"] == ([] if expected is None else [expected])
    assert ("title", "Consultation locale") in calls
    assert ("description", "Observations en cache") in calls
    assert ("cancel", True) in calls and ("actions", True) in calls
    assert calls[-1] == ("append", status)
    assert host._rendered_search_detail is None
    assert host._private_series_request_token is None
    assert host._pending_action_focus_key == ""
