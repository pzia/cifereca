"""#925: garbage collection is a real nested update phase, including failure."""
from __future__ import annotations

import io

import pytest

from cifereca import updater
from cifereca.update_progress import update_operation
from tests.test_updater import _transactional_update_fixture, _release_with_plugin_manifest


@pytest.mark.parametrize("fails", [False, True])
def test_cleanup_phase_preserves_call_and_committed_transaction(tmp_path, monkeypatch, fails):
    root, _old, packages, baseline = _transactional_update_fixture(tmp_path, monkeypatch)
    previous = updater._symlink_target(root / "current").resolve()
    source = _release_with_plugin_manifest(tmp_path / "next-source", "3.0.0")
    original_gc, calls = updater._strict_postcommit_cleanup, []
    def collect(actual_root):
        calls.append(actual_root)
        # Cleanup must not run before plugins are applied and the Core +
        # plugins transaction has been durably marked as successful.
        current = updater._symlink_target(actual_root / "current")
        assert current is not None
        linked = updater._transaction_for_release(actual_root, current)
        assert linked is not None and linked[1]["state"] == "applied"
        if fails:
            raise RuntimeError("PRIVATE-TOKEN /home/private/runtime")
        return original_gc(actual_root)
    monkeypatch.setattr(updater, "_strict_postcommit_cleanup", collect)
    events, stream = [], io.StringIO()
    with update_operation("source", callback=events.append, stream=stream):
        result = updater.install_source(source, keep=4)
    assert result["ok"] is True
    current = updater._symlink_target(root / "current")
    assert current != previous and current.name.startswith("3.0.0-")
    assert updater._transaction_for_release(root, current)[1]["state"] == "applied"
    assert not [e for e in events if e["stage"] == "rollback"]
    if fails:
        assert result["cleanup"]["deferred"] == 1
        assert result["cleanup"]["removed"] is None
    assert calls == [root]
    cleanup = [e for e in events if e["stage"] == "cleanup"]
    assert [e["status"] for e in cleanup] == ["RUNNING", "ERROR" if fails else "OK"]
    if fails:
        assert cleanup[-1]["reason_code"] == "internal_error"
        receipt = updater._read_retention_attempt(root)
        assert receipt["receipt_status"] == "recorded"
        assert receipt["trigger"] == "postcommit"
        assert receipt["result"] == {"removed": None, "deferred": 1, "reason": "cleanup_failed"}
        assert "PRIVATE" not in repr(receipt)
    else:
        assert updater._read_retention_attempt(root)["trigger"] == "postcommit"
    assert events[-1]["outcome"] == "success"
    assert "PRIVATE" not in stream.getvalue() + repr(events)
    assert "percent" not in repr(events)
