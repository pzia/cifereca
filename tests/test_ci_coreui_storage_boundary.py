"""Architectural gate against direct CoreUI Storage mutations (#8774)."""
from __future__ import annotations

from pathlib import Path

from scripts.ci_coreui_storage_boundary import (
    find_coreui_writes,
    storage_writer_names,
)


ROOT = Path(__file__).resolve().parents[1]
USB_WRITERS = {
    "device_local_reader_declare",
    "device_usb_binding_declare",
    "device_usb_binding_forget",
    "device_usb_directory_set",
    "device_usb_intent_set",
    "device_usb_reader_formats_set",
    "device_usb_reserve_pending_target",
    "device_usb_target_set",
}


def _project(tmp_path: Path, storage: str, gui: str) -> Path:
    root = tmp_path / "project"
    (root / "src/cifereca/gui").mkdir(parents=True)
    (root / "src/cifereca/builtin_ui").mkdir()
    (root / "src/cifereca/storage.py").write_text(storage, encoding="utf-8")
    (root / "src/cifereca/gui/actions.py").write_text(gui, encoding="utf-8")
    return root


def test_repository_has_no_direct_coreui_storage_writer():
    assert find_coreui_writes(ROOT) == []


def test_real_storage_inventory_covers_every_migrated_usb_writer():
    writers = storage_writer_names(ROOT / "src/cifereca/storage.py")
    assert USB_WRITERS <= writers
    assert "device_binding_get" not in writers
    assert "device_usb_send_choice" not in writers
    assert "__init__" not in writers


def test_gate_derives_sql_writers_and_internal_wrapper_calls(tmp_path):
    root = _project(
        tmp_path,
        '''\
class Storage:
    def read(self):
        return self._connect().execute("SELECT * FROM items").fetchall()
    def write(self):
        self._connect().execute("UPDATE items SET value=1")
    def wrapper(self):
        self.write()
''',
        '''\
def action(storage, scope, db, method):
    storage.read()
    scope[1].wrapper()
    getattr(storage, "write")()
    getattr(storage, method)()
    Storage()
    db.execute("DELETE FROM items")
    super().__init__()
''',
    )
    findings = find_coreui_writes(root)
    assert {(item["kind"], item.get("method")) for item in findings} == {
        ("direct_storage_write", "wrapper"),
        ("direct_storage_write", "write"),
        ("dynamic_storage_access", "getattr"),
        ("storage_instantiation", "Storage"),
        ("direct_sql_write", "execute"),
    }
    assert all(item["method"] not in {"read", "__init__"} for item in findings)


def test_reads_and_non_storage_initializers_remain_allowed(tmp_path):
    root = _project(
        tmp_path,
        '''\
class Storage:
    def read(self):
        return self._connect().execute("SELECT 1").fetchall()
''',
        '''\
def action(storage):
    storage.read()
    super().__init__()
''',
    )
    assert find_coreui_writes(root) == []


def test_parse_errors_fail_closed(tmp_path):
    root = _project(tmp_path, "class Storage:\n    pass\n", "def broken(:\n")
    findings = find_coreui_writes(root)
    assert [(item["kind"], item["method"]) for item in findings] == [
        ("parse_error", "SyntaxError"),
    ]


def test_pr_ci_runs_the_boundary_for_manual_and_relevant_changes():
    workflow = (ROOT / ".github/workflows/pr-ci.yml").read_text(encoding="utf-8")
    assert 'echo "coreui_storage_boundary=true"' in workflow
    assert "coreui_storage_boundary=false" in workflow
    assert "scripts/ci_coreui_storage_boundary.py" in workflow
    assert "test_ci_coreui_storage_boundary" in workflow
    assert "if: steps.scope.outputs.coreui_storage_boundary == 'true'" in workflow
    assert "run: python3 scripts/ci_coreui_storage_boundary.py" in workflow
