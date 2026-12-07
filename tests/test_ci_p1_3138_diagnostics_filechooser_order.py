"""CI P1 #3138: native GTK SAVE destination is prepared before show()."""
from __future__ import annotations

import ast
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "e2e" / "diagnostics_page_probe.py"


def test_capture_export_gtk_save_prepares_exact_fixture_before_native_activation():
    source = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = {node.name: node for node in ast.walk(tree)
                 if isinstance(node, ast.FunctionDef)}
    prepare = ast.get_source_segment(source, functions["capture_export"])
    capture = ast.get_source_segment(source, functions["capture_file_choice"])
    accept = ast.get_source_segment(source, functions["capture_accept"])
    saved = ast.get_source_segment(source, functions["capture_saved"])

    assert prepare.index("target.write_bytes") < prepare.index('press("space")')
    assert prepare.index("user-dirs.dirs") < prepare.index('press("space")')
    assert prepare.index('os.environ["XDG_CONFIG_HOME"] = str(config)') < prepare.index('press("space")')
    assert 'on_timeout=restore_config' in prepare
    assert "restore_config()" in ast.get_source_segment(source, functions["chooser_ready"])
    assert "CAPTURE-EXPORT-FIXTURE" in prepare and "CAPTURE-EXPORT-FIXTURE" in capture
    # Native GTK forbids mutating the chooser while visible. The exact
    # folder, name and GFile must resolve before ACCEPT, within the same budget.
    calls = {node.func.attr for node in ast.walk(functions["capture_file_choice"])
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not calls & {"set_current_name", "set_file", "set_current_folder"}
    assert "Gtk.FileChooserNative" in capture
    assert "exporter.dialog.get_current_folder().get_path() == str(out)" in capture
    assert "exporter.dialog.get_current_name() == target.name" in capture
    assert "exporter.dialog.get_file().get_path() == str(target)" in capture
    assert "seconds=5" in capture
    assert "capture_accept(exporter, target)" in capture
    assert "exporter.dialog.get_file().get_path() == str(target)" in accept
    assert 'exporter.dialog.emit("response", Gtk.ResponseType.ACCEPT)' in accept
    assert "assert raw == expected" in saved
    assert 'assert data["remote_upload"] is False' in saved
