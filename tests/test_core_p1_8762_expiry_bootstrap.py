"""#8762: break the expiry/GC dependency cycle without deleting trees."""
import pytest

from cifereca.updater_rollback_retirement import expire_terminal_rollback_dependencies
from cifereca.updater_retention_inventory import (
    inspect_core_transaction_history, _read_transaction_for_inspection,
    _rollback_expiration,
)
from tests.test_core_p1_8762_retention_inventory import (
    NOW, DAY, release, transaction, snapshot,
)


@pytest.mark.parametrize("state", ["applied", "restoration_incomplete"])
def test_expiry_bootstrap_requires_terminal_journal(tmp_path, state):
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    packages.mkdir()
    current = release(root, "current-tree", 60, tx="tx")
    old = release(root, "old-tree", DAY * 3)
    folder = transaction(root, "tx", 60, current, state=state, before=old)
    from tests.test_core_p1_8762_retention_inventory import write
    journal = _read_transaction_for_inspection(folder)
    journal["core"]["before_previous"] = {"path": str(root / "releases" / "lost")}
    write(folder / "transaction.json", journal)
    (root / "current").symlink_to(current)
    before = snapshot(tmp_path)
    assert "incomplete_reference_graph" in inspect_core_transaction_history(
        root, now=NOW, strict_24h=True)["blockers"]
    if state != "applied":
        with pytest.raises(ValueError, match="transaction_in_progress"):
            expire_terminal_rollback_dependencies(root, packages, now=NOW, apply=False)
        assert snapshot(tmp_path) == before
        return
    plan = expire_terminal_rollback_dependencies(root, packages, now=NOW, apply=False)
    assert plan["candidate_rollbacks"] == 1
    assert snapshot(tmp_path) == before
    result = expire_terminal_rollback_dependencies(
        root, packages, now=NOW, acknowledge=plan["acknowledgement_sha256"])
    assert result["retired_rollbacks"] == 1
    assert _rollback_expiration(_read_transaction_for_inspection(folder))
    assert "incomplete_reference_graph" not in inspect_core_transaction_history(
        root, now=NOW, strict_24h=True)["blockers"]
    assert current.is_dir() and old.is_dir()
    assert (root / "current").resolve() == current


def test_bootstrap_does_not_invent_age_from_missing_dependency(tmp_path):
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    packages.mkdir()
    current = release(root, "current-tree", 60, tx="tx")
    transaction(root, "tx", 60, current, before=root / "releases" / "lost")
    (root / "current").symlink_to(current)
    before = snapshot(tmp_path)
    plan = expire_terminal_rollback_dependencies(root, packages, now=NOW, apply=False)
    assert plan["candidate_rollbacks"] == 0
    assert snapshot(tmp_path) == before
