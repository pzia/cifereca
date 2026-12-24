"""#8762: executable strict maintenance on disposable owned stores only."""
from contextlib import nullcontext
import pytest

from cifereca import updater
from cifereca.updater_core_release_maintenance import core_release_maintenance
from cifereca.updater_transaction_maintenance import transaction_maintenance
from cifereca.updater_plugin_maintenance import plugin_history_maintenance
from cifereca.updater_maintenance_all import maintenance_all
from test_core_p1_8762_retention_inventory import DAY, NOW, release, transaction, plugin, write


@pytest.fixture
def stores(tmp_path, monkeypatch):
    runtime, packages, dev, core = (tmp_path / name for name in
                                     ("runtime", "packages", "dev", "core"))
    runtime.mkdir()
    packages.mkdir()
    monkeypatch.setattr(updater, "_trusted_package_lease", nullcontext)
    monkeypatch.setattr(updater, "_plugin_packages_root", lambda: packages)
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
