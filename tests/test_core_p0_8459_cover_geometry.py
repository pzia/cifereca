"""Exercise the actual GTK geometry helper without a display."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


def test_cover_geometry_only_changes_when_dimensions_change():
    path = Path(__file__).resolve().parents[1] / "src/cifereca/gui/book_widgets.py"
    tree = ast.parse(path.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CoverView")
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "_set_logical_size")
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    apply = namespace["_set_logical_size"]
    host = SimpleNamespace(_logical_size=(58, 86), set_size_request=Mock(),
                           picture=SimpleNamespace(set_size_request=Mock()),
                           placeholder=SimpleNamespace(set_pixel_size=Mock()))
    apply(host, 58, 86)
    host.set_size_request.assert_not_called()
    host.picture.set_size_request.assert_not_called()
    host.placeholder.set_pixel_size.assert_not_called()
    apply(host, 30, 45)
    apply(host, 30, 45)
    apply(host, 58, 86)
    assert host.set_size_request.call_count == 2
    assert host.picture.set_size_request.call_count == 2
    assert host.placeholder.set_pixel_size.call_count == 2
    assert host._logical_size == (58, 86)
