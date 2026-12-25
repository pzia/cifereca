"""#8762: executable strict maintenance on disposable owned stores only."""
from contextlib import nullcontext
import pytest

from cifereca import updater
from cifereca.updater_core_release_maintenance import core_release_maintenance
from cifereca.updater_transaction_maintenance import transaction_maintenance
from cifereca.updater_plugin_maintenance import plugin_history_maintenance
from cifereca.updater_maintenance_all import maintenance_all
from tests.test_core_p1_8762_retention_inventory import DAY, NOW, release, transaction, plugin, write
from cifereca.updater_runtime_use import _legacy_reader_present as _REAL_READER_PROBE


@pytest.fixture
def stores(tmp_path, monkeypatch):
    runtime, packages, dev, core = (tmp_path / name for name in
                                     ("runtime", "packages", "dev", "core"))
    runtime.mkdir()
    packages.mkdir()
    monkeypatch.setattr(updater, "_trusted_package_lease", nullcontext)
    monkeypatch.setattr(updater, "_plugin_packages_root", lambda: packages)
    # The real kernel reader lease is exercised here; process observation
    # has its own process-based tests, not unrelated CI worker dependencies.
    from cifereca import updater_runtime_use
    monkeypatch.setattr(updater_runtime_use, "_legacy_reader_present", lambda *a: False)
    return runtime, packages, dev, core


def execute(engine, *args, **options):
    plan = engine(*args, now=NOW, strict_24h=True, **options)
    return engine(*args, now=NOW, strict_24h=True, apply=True,
                  acknowledge=plan["acknowledgement_sha256"], **options)


def test_collect_expired_core_journals_and_plugins_without_floor(stores):
    runtime, packages, _, _ = stores
    current = release(runtime, "current-tree", 3 * DAY, tx="tx-old")
    old = release(runtime, "previous-tree", 4 * DAY)
    (runtime / "current").symlink_to(current)
    (runtime / "previous").symlink_to(old)
    journal = transaction(runtime, "tx-old", 3 * DAY, current,
                          before=old, versions=["missing"])
    for version, age in (("1.0", 3 * DAY), ("2.0", 4 * DAY), ("3.0", DAY - 1)):
        plugin(packages, version, age)
    unknown = plugin(packages, "0.9", 5 * DAY, proof=False)
    package = packages / "org.example.test"
    write(package / "current.json", {"active": "1.0", "previous": "2.0"})
    sentinel = runtime.parent / "library.sqlite"
    sentinel.write_bytes(b"untouched")

    core_plan = core_release_maintenance(runtime, now=NOW, keep=100, strict_24h=True)
    assert core_plan["minimum_generations"] == 0
    assert core_plan["candidate_releases"] == 1
    assert execute(core_release_maintenance, runtime, keep=100)["removed"] == 1
    assert not old.exists() and current.is_dir()
    assert execute(transaction_maintenance, runtime)["removed"] == 1
    assert not journal.exists()
    assert execute(plugin_history_maintenance, runtime, packages)["removed"] == 1
    assert not (package / "2.0").exists()
    assert (package / "1.0").is_dir() and (package / "3.0").is_dir()
    assert unknown.is_dir() and sentinel.read_bytes() == b"untouched"
    assert (runtime / "current").resolve() == current


def test_strict_plugin_gc_retains_whole_package_of_live_transaction(stores):
    runtime, packages, _, _ = stores
    current = release(runtime, "current-tree", 60, tx="tx-live")
    (runtime / "current").symlink_to(current)
    transaction(runtime, "tx-live", 60, current, versions=["1.0"])
    for version in ("1.0", "2.0", "3.0"):
        plugin(packages, version, 3 * DAY)
    package = packages / "org.example.test"
    write(package / "current.json", {"active": "1.0", "previous": "2.0"})
    assert execute(plugin_history_maintenance, runtime, packages)["removed"] == 0
    assert (package / "3.0").is_dir()


def test_strict_maintenance_all_reports_blocked_store_without_aborting(stores):
    runtime, packages, dev, core = stores
    (runtime / "releases").mkdir()
    (runtime / "releases" / "unsafe").symlink_to(runtime.parent)
    report = maintenance_all(runtime, packages, dev, core, now=NOW, strict_24h=True)
    assert report["mode"] == "plan"
    assert report["safe_to_apply"] is False
    assert report["stores"]["releases"]["status"] == "blocked"
    assert report["stores"]["releases"]["candidates"] is None
    assert report["stores"]["dev_backups"]["candidates"] == 0


def test_core_acknowledgement_binds_pointer_even_without_release_candidates(stores):
    runtime, _, _, _ = stores
    current = release(runtime, "current-tree", 3 * DAY, tx="tx-one")
    (runtime / "current").symlink_to(current)
    transaction(runtime, "tx-one", 3 * DAY, current)
    transaction(runtime, "tx-two", 4 * DAY, current)
    plan = core_release_maintenance(runtime, now=NOW, strict_24h=True)
    assert plan["candidate_releases"] == 0
    write(current / updater.TRANSACTION_FILE, {"schema": 1, "id": "tx-two"})
    with pytest.raises(ValueError, match="plan_changed"):
        core_release_maintenance(runtime, now=NOW, strict_24h=True, apply=True,
                                 acknowledge=plan["acknowledgement_sha256"])
    assert updater._transaction_for_release(runtime, current)[1]["id"] == "tx-two"


def test_plugin_acknowledgement_binds_previous_even_with_same_candidates(stores):
    runtime, packages, _, _ = stores
    for version in ("1.0", "2.0", "3.0"):
        plugin(packages, version, 3 * DAY)
    package = packages / "org.example.test"
    pointer = package / "current.json"
    write(pointer, {"active": "1.0", "previous": "2.0"})
    plan = plugin_history_maintenance(runtime, packages, now=NOW, strict_24h=True)
    assert plan["candidate_versions"] == 2
    write(pointer, {"active": "1.0", "previous": "3.0"})
    with pytest.raises(ValueError, match="plan_changed"):
        plugin_history_maintenance(runtime, packages, now=NOW, strict_24h=True, apply=True,
                                   acknowledge=plan["acknowledgement_sha256"])
    assert (package / "2.0").is_dir() and (package / "3.0").is_dir()


def test_recent_rollback_does_not_extend_expired_dependencies(stores):
    from cifereca.updater_rollback_retirement import expire_terminal_rollback_dependencies
    from cifereca.updater_retention_inventory import _read_transaction_for_inspection
    from cifereca.updater_retention_plugins import inspect_updater_retention_readonly
    runtime, packages, _, _ = stores
    current = release(runtime, "current-tree", 60, tx="tx-live")
    old = release(runtime, "previous-tree", 3 * DAY)
    (runtime / "current").symlink_to(current)
    (runtime / "previous").symlink_to(old)
    journal = transaction(runtime, "tx-live", 60, current, before=old, versions=["1.0", "2.0"])
    plugin(packages, "1.0", 3 * DAY)
    plugin(packages, "2.0", 60)
    package = packages / "org.example.test"
    write(package / "current.json", {"active": "2.0", "previous": "1.0"})
    original = _read_transaction_for_inspection(journal)
    assert expire_terminal_rollback_dependencies(runtime, packages, now=NOW) == {"retired_rollbacks": 1}
    recorded = _read_transaction_for_inspection(journal)
    assert {k: v for k, v in recorded.items() if k != "rollback_expired"} == original
    assert updater._release_rollback_expired(runtime, current)
    assert updater._transaction_for_release(runtime, current) is None
    assert expire_terminal_rollback_dependencies(runtime, packages, now=NOW) == {"retired_rollbacks": 0}
    assert execute(core_release_maintenance, runtime)["removed"] == 1
    assert execute(transaction_maintenance, runtime)["removed"] == 0
    assert execute(plugin_history_maintenance, runtime, packages)["removed"] == 1
    assert journal.is_dir() and (journal / "plugins").is_dir()
    assert current.is_dir() and (package / "2.0").is_dir()
    report = inspect_updater_retention_readonly(runtime, packages, now=NOW, strict_24h=True)
    assert report["cross_store_reference_inspection"]["unresolved_retained_edges"] == 0


def test_dependency_expiry_does_not_retire_recent_active_only(stores):
    from cifereca.updater_rollback_retirement import expire_terminal_rollback_dependencies
    runtime, packages, _, _ = stores
    current = release(runtime, "current-tree", 60, tx="tx-live")
    (runtime / "current").symlink_to(current)
    journal = transaction(runtime, "tx-live", 60, current, versions=["1.0"])
    plugin(packages, "1.0", 3 * DAY)
    write(packages / "org.example.test" / "current.json", {"active": "1.0", "previous": None})
    original = (journal / "transaction.json").read_bytes()
    assert expire_terminal_rollback_dependencies(runtime, packages, now=NOW) == {"retired_rollbacks": 0}
    assert (journal / "transaction.json").read_bytes() == original


def test_dependency_expiry_refuses_modified_terminal_receipt(stores):
    from cifereca.updater_rollback_retirement import expire_terminal_rollback_dependencies
    from cifereca.updater_retention_inventory import _read_transaction_for_inspection
    runtime, packages, _, _ = stores
    current = release(runtime, "current-tree", 60, tx="tx-live")
    old = release(runtime, "previous-tree", 3 * DAY)
    (runtime / "current").symlink_to(current)
    journal = transaction(runtime, "tx-live", 60, current, before=old)
    assert expire_terminal_rollback_dependencies(runtime, packages, now=NOW) == {"retired_rollbacks": 1}
    changed = _read_transaction_for_inspection(journal)
    changed["created_at"] = "20200101T000000Z"
    write(journal / "transaction.json", changed)
    with pytest.raises(ValueError, match="invalid_transaction_rollback_expiration"):
        _read_transaction_for_inspection(journal)
    with pytest.raises(updater.UpdateError, match="invalide"):
        updater._transaction_for_release(runtime, current)
    assert old.is_dir()


def test_legacy_previous_expiry_fences_both_fallbacks(stores, monkeypatch):
    runtime, _, _, _ = stores
    current = release(runtime, "current-tree", 60)
    old = release(runtime, "previous-tree", 3 * DAY)
    (runtime / "current").symlink_to(current)
    (runtime / "previous").symlink_to(old)
    monkeypatch.setattr(updater, "install_root", lambda: runtime)
    monkeypatch.setattr(updater.time, "time", lambda: NOW)
    with pytest.raises(updater.UpdateError, match="historique expiré"):
        updater.rollback()
    with pytest.raises(updater.UpdateError, match="historique expiré"):
        updater.rollback(old.name)
    assert (runtime / "previous").resolve() == old
    assert execute(core_release_maintenance, runtime)["removed"] == 1
    assert not old.exists() and not (runtime / "previous").exists()
    assert (runtime / "current").resolve() == current


def test_dependency_maintenance_plan_is_readonly_and_binds_journal(stores):
    from cifereca.updater_rollback_retirement import rollback_dependency_maintenance
    from tests.test_core_p1_8762_retention_inventory import snapshot
    runtime, packages, _, _ = stores
    current = release(runtime, "current-tree", 60, tx="tx-live")
    old = release(runtime, "previous-tree", 3 * DAY)
    (runtime / "current").symlink_to(current)
    journal = transaction(runtime, "tx-live", 60, current, before=old)
    before = snapshot(runtime)
    plan = rollback_dependency_maintenance(runtime, packages, now=NOW)
    assert plan["candidate_rollbacks"] == 1 and snapshot(runtime) == before
    with pytest.raises(ValueError, match="plan_changed"):
        rollback_dependency_maintenance(runtime, packages, now=NOW, apply=True,
                                        acknowledge="0" * 64)
    assert b"rollback_expired" not in (journal / "transaction.json").read_bytes()
    result = rollback_dependency_maintenance(runtime, packages, now=NOW, apply=True,
                                             acknowledge=plan["acknowledgement_sha256"])
    assert result["retired_rollbacks"] == 1
    assert updater._release_rollback_expired(runtime, current)


def test_automatic_sweep_with_unrelated_inaccessible_cwd_collects_owned_history(stores, tmp_path, monkeypatch):
    """Use the actual collector + kernel lease, not a bypass of reader checks."""
    import os
    from pathlib import Path
    from cifereca import updater_runtime_use as use
    from cifereca.updater_postcommit_retention import postcommit_updater_retention

    runtime, packages, dev, core = stores
    current = release(runtime, "current-tree", 60)
    old = release(runtime, "previous-tree", 3 * DAY)
    (runtime / "current").symlink_to(current)
    (runtime / "previous").symlink_to(old)
    plugin(packages, "1.0", 3 * DAY)
    plugin(packages, "2.0", 60)
    package = packages / "org.example.test"
    write(package / "current.json", {"active": "2.0", "previous": "1.0"})

    # The fixture normally replaces the process probe. Reuse its real
    # implementation saved before monkeypatching, against deterministic proc.
    proc = tmp_path / "fake-proc"
    process = proc / str(os.getpid() + 100000)
    process.mkdir(parents=True)
    (process / "cmdline").write_bytes(b"unrelated-desktop-service\0")
    original_readlink = os.readlink

    def readlink(path, *args, **kwargs):
        if Path(path) == process / "cwd":
            raise PermissionError("unrelated inaccessible cwd")
        return original_readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(use, "_legacy_reader_present",
                        lambda root, packages: _REAL_READER_PROBE(root, packages, proc=proc))
    result = postcommit_updater_retention(runtime, packages, dev, core, now=NOW, strict_24h=True)
    assert result["releases"]["removed"] == 1
    assert result["plugins"]["removed"] == 1
    assert current.is_dir() and not old.exists()
    assert (package / "2.0").is_dir() and not (package / "1.0").exists()
