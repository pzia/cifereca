"""#8762: strict 24h preview, on real temporary store trees, no mutation."""
from datetime import datetime, timezone
import json

import pytest

from cifereca import updater
from cifereca.updater_retention_inventory import (
    _name_id, inspect_core_transaction_history,
)
from cifereca.updater_retention_plugins import (
    _identity, inspect_updater_retention_readonly,
)

NOW = 2_000_000_000
DAY = 86400


def stamp(age):
    return datetime.fromtimestamp(NOW - age, timezone.utc)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def release(root, name, age, tx=None, legacy=False):
    folder = root / "releases" / name
    receipt = {"version": "1.0"}
    if not legacy:
        receipt["installed_at"] = stamp(age).isoformat()
    write(folder / ".cifereca-install.json", receipt)
    if tx:
        write(folder / updater.TRANSACTION_FILE, {"schema": 1, "id": tx})
    return folder


def transaction(root, name, age, after, *, state="applied", before=None, versions=()):
    folder = root / "transactions" / name
    data = {
        "schema": updater.TRANSACTION_SCHEMA, "id": name, "state": state,
        "created_at": stamp(age).strftime("%Y%m%dT%H%M%SZ"),
        "core": {"after": {"path": str(after)} if after else None,
                 "before_current": {"path": str(before)} if before else None,
                 "before_previous": None},
        "packages": {},
    }
    if versions:
        data["packages"]["org.example.test"] = {
            "before": {"exists": True, "versions": list(versions)},
            "after": {"exists": True, "versions": list(versions)},
        }
        (folder / "plugins").mkdir(parents=True)
    write(folder / "transaction.json", data)
    return folder


def plugin(root, version, age, *, proof=True):
    path = root / "org.example.test" / version
    write(path / "cifereca-plugin.json", {"package": {
        "id": "org.example.test", "version": version}})
    if proof:
        write(path / ".cifereca-install.json", {
            "installed_at": stamp(age).isoformat(), "sha256": "a" * 64})
    return path


def by_id(report):
    return {row["object_id"]: row for row in report["plan"]["objects"]}


def snapshot(root):
    return {str(p.relative_to(root)): (
        ("link", str(p.readlink())) if p.is_symlink() else
        ("dir",) if p.is_dir() else ("file", p.read_bytes())
    ) for p in root.rglob("*")}


def test_expired_current_journal_and_previous_preview_only(tmp_path):
    root = tmp_path / "runtime"
    current = release(root, "current-tree", 3 * DAY, tx="tx-old")
    old = release(root, "previous-tree", 4 * DAY)
    transaction(root, "tx-old", 3 * DAY, current, before=old)
    (root / "current").symlink_to(current)
    (root / "previous").symlink_to(old)
    original = snapshot(root)
    result = inspect_core_transaction_history(root, now=NOW, strict_24h=True)
    rows = by_id(result)
    assert rows[_name_id("release", current.name)]["decision"] == "retain"
    assert rows[_name_id("release", old.name)]["decision"] == "candidate"
    assert rows[_name_id("transaction", "tx-old")]["decision"] == "candidate"
    assert result["rollback_links_requiring_retirement"] == 1
    assert result["previous_requires_retirement"] is True
    assert result["pointer_retirement_implemented"] is False
    assert result["safe_to_apply"] is False
    assert snapshot(root) == original
    legacy = inspect_core_transaction_history(root, now=NOW)
    assert by_id(legacy)[_name_id("transaction", "tx-old")]["decision"] == "retain"


@pytest.mark.parametrize("state,age,expected", [
    ("applied", DAY, "candidate"),
    ("applied", DAY - 1, "retain"),
    ("restoration_incomplete", DAY * 3, "retain"),
])
def test_orphan_core_ref_only_expired_final_is_eligible(tmp_path, state, age, expected):
    root = tmp_path / "runtime"
    current = release(root, "current-tree", age, tx="tx")
    (root / "current").symlink_to(current)
    transaction(root, "tx", age, current, state=state,
                before=root / "releases" / "lost")
    result = inspect_core_transaction_history(root, now=NOW, strict_24h=True)
    assert by_id(result)[_name_id("transaction", "tx")]["decision"] == expected
    assert ("unresolved_transaction_reference" in result["blockers"]) == (expected == "retain")


def test_unknown_date_and_wrong_journal_binding_still_protect(tmp_path):
    root = tmp_path / "runtime"
    current = release(root, "current-tree", DAY * 3, tx="tx", legacy=True)
    other = release(root, "other-tree", DAY * 4)
    (root / "current").symlink_to(current)
    transaction(root, "tx", DAY * 3, other)
    result = inspect_core_transaction_history(root, now=NOW, strict_24h=True)
    assert by_id(result)[_name_id("transaction", "tx")]["decision"] == "retain"
    assert result["rollback_links_requiring_retirement"] == 0


def test_cross_store_17_expired_missing_versions_and_unknown_owned(tmp_path):
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    current = release(root, "current-tree", 3 * DAY, tx="tx-old")
    (root / "current").symlink_to(current)
    transaction(root, "tx-old", 3 * DAY, current,
                versions=[f"missing-{i}" for i in range(17)])
    plugin(packages, "active", 4 * DAY)
    plugin(packages, "previous", 5 * DAY)
    plugin(packages, "unknown", 6 * DAY, proof=False)
    write(packages / "org.example.test" / "current.json",
          {"active": "active", "previous": "previous"})
    before = snapshot(tmp_path)
    report = inspect_updater_retention_readonly(root, packages, now=NOW, strict_24h=True)
    edges = report["cross_store_reference_inspection"]
    assert edges["unresolved_edges"] == 17
    assert edges["expired_only_unresolved_edges"] == 17
    assert edges["unresolved_retained_edges"] == 0
    assert "transaction_plugin_version_missing" not in edges["blockers"]
    rows = {r["object_id"]: r for r in report["plans"]["plugin_versions"]["objects"]}
    for version, expected in (("active", "retain"), ("previous", "candidate"), ("unknown", "retain")):
        assert rows[_identity("plugin_version", "org.example.test\0" + version)]["decision"] == expected
    assert report["safe_to_apply"] is False and snapshot(tmp_path) == before


def test_missing_plugin_version_of_live_transaction_remains_blocker(tmp_path):
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    current = release(root, "current-tree", 60, tx="tx-live")
    (root / "current").symlink_to(current)
    transaction(root, "tx-live", 60, current, versions=["missing"])
    report = inspect_updater_retention_readonly(root, packages, now=NOW, strict_24h=True)
    edges = report["cross_store_reference_inspection"]
    assert edges["unresolved_retained_edges"] == 1
    assert edges["expired_only_unresolved_edges"] == 0
    assert "transaction_plugin_version_missing" in edges["blockers"]
