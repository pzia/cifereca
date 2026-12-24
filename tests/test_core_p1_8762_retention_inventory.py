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


def test_retire_current_link_and_resume_after_interruption(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from cifereca import updater_rollback_retirement as retirement
    from cifereca.updater_retention_inventory import _release_transaction_record

    root = tmp_path / "runtime"
    current = release(root, "current-tree", 3 * DAY, tx="tx-old")
    old = release(root, "previous-tree", 4 * DAY)
    tx = transaction(root, "tx-old", 3 * DAY, current, before=old)
    (root / "current").symlink_to(current)
    (root / "previous").symlink_to(old)
    monkeypatch.setattr(updater, "_trusted_package_lease", nullcontext)
    original = (tx / "transaction.json").read_bytes()
    replace = retirement._replace_pointer

    def interrupted(*args):
        replace(*args)
        raise OSError("interruption after durable receipt")

    monkeypatch.setattr(retirement, "_replace_pointer", interrupted)
    with pytest.raises(OSError, match="interruption"):
        retirement.retire_expired_core_rollback_links(root, now=NOW)
    receipt = _release_transaction_record(root / "releases", current.name)
    assert receipt["schema"] == 2 and receipt["id"] == "tx-old"
    assert (root / "previous").is_symlink()
    assert updater._transaction_for_release(root, current) is None
    monkeypatch.setattr(retirement, "_replace_pointer", replace)
    result = retirement.retire_expired_core_rollback_links(root, now=NOW)
    assert result == {"retired_links": 0, "previous_removed": True}
    assert not (root / "previous").is_symlink()
    assert (root / "current").resolve() == current
    assert old.is_dir() and current.is_dir()
    assert (tx / "transaction.json").read_bytes() == original
    assert retirement.retire_expired_core_rollback_links(root, now=NOW) == {
        "retired_links": 0, "previous_removed": False}


@pytest.mark.parametrize("target", [None, "previous-tree"])
def test_expired_marker_fences_both_rollback_modes(tmp_path, monkeypatch, target):
    root = tmp_path / "runtime"
    current = release(root, "current-tree", 3 * DAY)
    old = release(root, "previous-tree", 4 * DAY)
    write(current / updater.TRANSACTION_FILE, {
        "schema": 2, "id": "tx-old", "release": current.name,
        "finalized_at": NOW - 3 * DAY, "expired_at": NOW})
    (root / "current").symlink_to(current)
    (root / "previous").symlink_to(old)
    monkeypatch.setattr(updater, "install_root", lambda: root)
    monkeypatch.setattr(updater, "_preflight_incomplete_recovery", lambda root: None)
    monkeypatch.setattr(updater, "_recover_incomplete_transactions", lambda root: [])
    monkeypatch.setattr(updater, "step", lambda label, function, *args: function(*args))
    with pytest.raises(updater.UpdateError, match="historique expiré"):
        updater.rollback(target)
    assert (root / "current").resolve() == current
    assert (root / "previous").resolve() == old


def test_retirement_refuses_unfinished_transaction(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from cifereca.updater_rollback_retirement import retire_expired_core_rollback_links
    root = tmp_path / "runtime"
    current = release(root, "current-tree", 3 * DAY, tx="tx")
    (root / "current").symlink_to(current)
    transaction(root, "tx", 3 * DAY, current, state="prepared")
    monkeypatch.setattr(updater, "_trusted_package_lease", nullcontext)
    before = (current / updater.TRANSACTION_FILE).read_bytes()
    with pytest.raises(ValueError, match="transaction_in_progress"):
        retire_expired_core_rollback_links(root, now=NOW)
    assert (current / updater.TRANSACTION_FILE).read_bytes() == before


def test_bad_expired_marker_is_not_a_legacy_install(tmp_path):
    root = tmp_path / "runtime"
    current = release(root, "current-tree", 3 * DAY)
    write(current / updater.TRANSACTION_FILE, {
        "schema": 2, "id": "tx-old", "release": "wrong-tree",
        "finalized_at": NOW - 3 * DAY, "expired_at": NOW})
    with pytest.raises(updater.UpdateError, match="invalide"):
        updater._transaction_for_release(root, current)
    report = inspect_core_transaction_history(root, now=NOW, strict_24h=True)
    assert "invalid_release_transaction_pointer" in report["blockers"]


def test_retire_plugin_previous_preserves_active_and_fences_fallback(tmp_path):
    from cifereca.updater_rollback_retirement import retire_expired_plugin_rollback_links
    from cifereca.plugins.packages import PackageStore
    from cifereca.plugins.errors import PackageInstallError
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    root.mkdir()
    plugin(packages, "1.0", 4 * DAY)
    plugin(packages, "2.0", 5 * DAY)
    plugin(packages, "3.0", 6 * DAY, proof=False)
    pointer = packages / "org.example.test" / "current.json"
    write(pointer, {"active": "1.0", "previous": "2.0"})
    before = (packages / "org.example.test" / "1.0" / "cifereca-plugin.json").read_bytes()
    assert retire_expired_plugin_rollback_links(root, packages, now=NOW) == {"retired_links": 1}
    store = PackageStore(packages)
    assert store.pointer("org.example.test") == {"active": "1.0", "previous": None}
    with pytest.raises(PackageInstallError, match="expired"):
        store.rollback("org.example.test")
    store.set_active("org.example.test", "1.0")
    with pytest.raises(PackageInstallError, match="expired"):
        store.rollback("org.example.test")
    assert retire_expired_plugin_rollback_links(root, packages, now=NOW) == {"retired_links": 0}
    assert (packages / "org.example.test" / "2.0").is_dir()
    assert (packages / "org.example.test" / "1.0" / "cifereca-plugin.json").read_bytes() == before


def test_retire_plugin_skips_whole_package_of_retained_transaction(tmp_path):
    from cifereca.updater_rollback_retirement import retire_expired_plugin_rollback_links
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    current = release(root, "current-tree", 60, tx="tx")
    (root / "current").symlink_to(current)
    transaction(root, "tx", 60, current, versions=["1.0"])
    plugin(packages, "1.0", 3 * DAY)
    plugin(packages, "2.0", 4 * DAY)
    pointer = packages / "org.example.test" / "current.json"
    write(pointer, {"active": "1.0", "previous": "2.0"})
    before = pointer.read_bytes()
    assert retire_expired_plugin_rollback_links(root, packages, now=NOW) == {"retired_links": 0}
    assert pointer.read_bytes() == before


def test_retire_plugin_refuses_unqualified_previous(tmp_path):
    from cifereca.updater_rollback_retirement import retire_expired_plugin_rollback_links
    root, packages = tmp_path / "runtime", tmp_path / "packages"
    root.mkdir()
    plugin(packages, "1.0", 3 * DAY)
    plugin(packages, "2.0", 4 * DAY, proof=False)
    pointer = packages / "org.example.test" / "current.json"
    write(pointer, {"active": "1.0", "previous": "2.0"})
    before = pointer.read_bytes()
    assert retire_expired_plugin_rollback_links(root, packages, now=NOW) == {"retired_links": 0}
    assert pointer.read_bytes() == before
