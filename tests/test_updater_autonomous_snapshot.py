"""Standalone snapshot envelope invariants (#8771)."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import venv

import pytest

import cifereca.updater_snapshot as snapshot
import cifereca.updater_snapshot_transaction as transaction
import cifereca.updater_snapshot_restore as restore
import cifereca.updater_snapshot_core_restore as core_restore
import cifereca.updater_autonomous_transaction as autonomous
import cifereca.updater_autonomous_installer as autonomous_installer
import cifereca.updater_autonomous_retention as retention
from cifereca.updater_snapshot import (
    create_snapshot, materialize_snapshot, snapshot_expired, validate_snapshot,
)
from cifereca.updater_snapshot_runtime import smoke_restored_snapshot


@pytest.fixture
def trees(tmp_path):
    store, core, plugins = (tmp_path / name for name in ("store", "core", "plugins"))
    for path in (store, core, plugins):
        path.mkdir()
    (core / "app").write_bytes(b"working core")
    (core / "app").chmod(0o755)
    (plugins / "package").mkdir()
    (plugins / "package" / "active").write_bytes(b"working plugin")
    return store, core, plugins


def test_snapshot_survives_loss_of_source(trees, tmp_path):
    store, core, plugins = trees
    photo = create_snapshot(store, core, plugins, now=100)
    shutil.rmtree(core)
    shutil.rmtree(plugins)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    assert (destination / "core/app").read_bytes() == b"working core"
    assert (destination / "core/app").stat().st_mode & 0o777 == 0o755
    assert (destination / "plugins/package/active").read_bytes() == b"working plugin"


def test_expiration_exact_and_protected(trees):
    photo = create_snapshot(*trees, now=100)
    assert not snapshot_expired(photo, now=86499, protected=False)
    assert snapshot_expired(photo, now=86500, protected=False)
    assert not snapshot_expired(photo, now=86500, protected=True)


def test_tampering_refused_before_materialization(trees, tmp_path):
    photo = create_snapshot(*trees, now=100)
    (photo / "core/app").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="snapshot_integrity_failed"):
        materialize_snapshot(photo, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


def test_symlink_refused_without_publication(trees):
    store, core, plugins = trees
    (core / "link").symlink_to(plugins, target_is_directory=True)
    with pytest.raises(ValueError, match="snapshot_unsupported_entry"):
        create_snapshot(*trees)
    assert list(store.iterdir()) == []


def test_existing_destination_untouched(trees, tmp_path):
    photo = create_snapshot(*trees)
    destination = tmp_path / "existing"
    destination.mkdir()
    (destination / "user-data").write_bytes(b"preserve")
    with pytest.raises(ValueError, match="snapshot_destination_exists"):
        materialize_snapshot(photo, destination)
    assert (destination / "user-data").read_bytes() == b"preserve"


def test_manifest_cannot_reference_other_photo(trees):
    photo = create_snapshot(*trees)
    manifest = validate_snapshot(photo)
    assert set(manifest) == {"schema", "id", "created_at", "trees"}
    assert set(manifest["trees"]) == {"core", "plugins"}


def test_real_venv_restored_at_original_path(trees, tmp_path):
    store, core, plugins = trees
    python = Path(sys._base_executable)
    env = core / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=True,
                    system_site_packages=True).create(env)
    command = env / "bin/check"
    command.write_text(f"#!{env / 'bin/python'}\nprint('restored')\n", encoding="utf-8")
    command.chmod(0o755)
    assert subprocess.check_output([str(command)], text=True).strip() == "restored"
    photo = create_snapshot(store, core, plugins, python=python, now=100)
    assert snapshot_expired(photo, now=86500, protected=False, python=python)
    shutil.rmtree(core)
    shutil.rmtree(plugins)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination, python=python)
    (destination / "core").rename(core)
    (destination / "plugins").rename(plugins)
    assert subprocess.check_output([str(command)], text=True).strip() == "restored"
    assert (plugins / "package/active").read_bytes() == b"working plugin"


def test_external_venv_link_requires_independent_trust(trees):
    store, core, plugins = trees
    env = core / ".venv/bin"
    env.mkdir(parents=True)
    python = Path(sys._base_executable)
    (env / "python").symlink_to(python)
    with pytest.raises(ValueError, match="snapshot_untrusted_python"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []
    photo = create_snapshot(store, core, plugins, python=python)
    with pytest.raises(ValueError, match="snapshot_untrusted_python"):
        validate_snapshot(photo)


def test_venv_link_cannot_escape_to_arbitrary_file(trees):
    store, core, plugins = trees
    env = core / ".venv/bin"
    env.mkdir(parents=True)
    (env / "python").symlink_to("../../app")
    with pytest.raises(ValueError, match="snapshot_unsupported_entry"):
        create_snapshot(store, core, plugins, python=Path(sys._base_executable))
    assert list(store.iterdir()) == []


def test_plugin_symlink_still_refused(trees):
    store, core, plugins = trees
    (plugins / "link").symlink_to(core / "app")
    with pytest.raises(ValueError, match="snapshot_unsupported_entry"):
        create_snapshot(store, core, plugins, python=Path(sys._base_executable))
    assert list(store.iterdir()) == []


def test_exact_resource_boundaries_allow_snapshot(trees, monkeypatch):
    store, core, plugins = trees
    size = (core / "app").stat().st_size + (plugins / "package/active").stat().st_size
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_ENTRIES", 3)
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_BYTES", size)
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_DEPTH", 2)
    photo = create_snapshot(store, core, plugins)
    assert set(validate_snapshot(photo)["trees"]) == {"core", "plugins"}


def test_entry_budget_is_shared_and_leaves_no_publication(trees, monkeypatch):
    store, core, plugins = trees
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_ENTRIES", 2)
    with pytest.raises(ValueError, match="snapshot_entry_limit"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


def test_byte_budget_is_shared_and_leaves_no_publication(trees, monkeypatch):
    store, core, plugins = trees
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_BYTES", 1)
    with pytest.raises(ValueError, match="snapshot_byte_limit"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


def test_depth_budget_leaves_no_publication(trees, monkeypatch):
    store, core, plugins = trees
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_DEPTH", 1)
    with pytest.raises(ValueError, match="snapshot_depth_limit"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


def test_manifest_write_budget_leaves_no_publication(trees, monkeypatch):
    store, core, plugins = trees
    monkeypatch.setattr(snapshot, "MAX_MANIFEST_BYTES", 1)
    with pytest.raises(ValueError, match="snapshot_manifest_limit"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


def test_manifest_read_budget_blocks_validation_and_materialization(trees, tmp_path, monkeypatch):
    photo = create_snapshot(*trees)
    monkeypatch.setattr(snapshot, "MAX_MANIFEST_BYTES", 1)
    with pytest.raises(ValueError, match="snapshot_manifest_limit"):
        validate_snapshot(photo)
    destination = tmp_path / "restored"
    with pytest.raises(ValueError, match="snapshot_manifest_limit"):
        materialize_snapshot(photo, destination)
    assert not destination.exists()


def test_source_mutation_during_copy_is_refused(trees, monkeypatch):
    store, core, plugins = trees
    original = snapshot._copy_tree

    def mutate_before_copy(source, destination, rows, **kwargs):
        if Path(source) == core:
            (core / "app").write_bytes(b"corrupt core")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", mutate_before_copy)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


def test_snapshot_mutation_during_materialization_is_refused(trees, tmp_path, monkeypatch):
    photo = create_snapshot(*trees)
    original = snapshot._copy_tree

    def mutate_before_copy(source, destination, rows, **kwargs):
        if Path(source) == photo / "core":
            (photo / "core/app").write_bytes(b"corrupt core")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", mutate_before_copy)
    destination = tmp_path / "restored"
    with pytest.raises(ValueError, match="snapshot_integrity_failed"):
        materialize_snapshot(photo, destination)
    assert not destination.exists()


def test_special_file_is_refused_without_opening_it(trees):
    store, core, plugins = trees
    os.mkfifo(core / "fifo")
    with pytest.raises(ValueError, match="snapshot_unsupported_entry"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


def test_regular_file_replaced_by_symlink_during_hash_is_refused(trees, tmp_path, monkeypatch):
    store, core, plugins = trees
    external = tmp_path / "external"
    external.write_bytes(b"outside")
    original = snapshot._hash_file

    def swap_before_hash(directory, name, expected):
        if name == "app" and not (core / "original").exists():
            (core / "app").rename(core / "original")
            (core / "app").symlink_to(external)
        return original(directory, name, expected)

    monkeypatch.setattr(snapshot, "_hash_file", swap_before_hash)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, plugins)
    assert list(store.iterdir()) == []


@pytest.fixture
def package_trees(tmp_path):
    store, core, packages = (tmp_path / name for name in ("store", "core", "packages"))
    for path in (store, core, packages):
        path.mkdir()
    (core / "app").write_bytes(b"working core")
    return store, core, packages


def _write_package(root, package_id, versions, *, active, previous=None):
    package = root / package_id
    for version, payload in versions.items():
        target = package / version
        target.mkdir(parents=True, exist_ok=True)
        (target / "payload.bin").write_bytes(payload)
        manifest = {
            "manifest": 1,
            "package": {
                "id": package_id,
                "version": version,
                "name": package_id,
                "publisher": "tests",
                "plugin_api": ">=1,<2",
            },
            "plugins": [{
                "id": f"fixture.{package_id}",
                "type": "transport",
                "entrypoint": "fixture_plugin:PLUGIN",
            }],
        }
        (target / "cifereca-plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (package / "current.json").write_text(
        json.dumps({"active": active, "previous": previous}), encoding="utf-8")


def _write_core(core, version="1.0.0"):
    (core / "pyproject.toml").write_text(
        '[project]\nname = "cifereca"\nversion = "' + version + '"\n'
        'requires-python = ">=3.11"\n\n[project.scripts]\n'
        'cifereca = "cifereca.__main__:main"\n'
        'cifereca-cli = "cifereca.cli:main"\n'
        'cifereca-update = "cifereca.updater:main"\n',
        encoding="utf-8")
    (core / "VERSION").write_text(version + "\n", encoding="utf-8")


def _set_requires(packages, package_id, version, *requires):
    path = packages / package_id / version / "cifereca-plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["plugins"][0]["requires"] = list(requires)
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _restore_original(photo, core, plugins, tmp_path):
    assert not core.exists() and not plugins.exists()
    staging = tmp_path / "staging"
    materialize_snapshot(photo, staging)
    (staging / "core").rename(core)
    (staging / "plugins").rename(plugins)


def _qualified_photo(store, core, packages):
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    return create_snapshot(store, core, packages, active_packages=True,
                           enabled_plugins=["fixture.org.active"])


def test_active_package_projection_is_autonomous_and_excludes_history(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    _write_package(packages, "org.disabled", {"9.0.0": b"disabled"}, active=None)
    photo = create_snapshot(store, core, packages, active_packages=True, now=100)
    manifest = validate_snapshot(photo)
    assert set(manifest["active_packages"]) == {"org.active"}
    assert manifest["active_packages"]["org.active"]["version"] == "2.0.0"
    shutil.rmtree(core)
    shutil.rmtree(packages)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    restored = destination / "plugins"
    assert (restored / "org.active/2.0.0/payload.bin").read_bytes() == b"current"
    assert not (restored / "org.active/1.0.0").exists()
    assert not (restored / "org.disabled").exists()
    pointer = json.loads((restored / "org.active/current.json").read_text(encoding="utf-8"))
    assert pointer == {"active": "2.0.0", "previous": "1.0.0"}
    from cifereca.plugins import PackageStore
    active = PackageStore(restored).active_packages()
    assert [(item.manifest.package.id, item.manifest.package.version) for item in active] == [
        ("org.active", "2.0.0")]


def test_active_projection_budget_excludes_inactive_bytes(package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old" * 1000, "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    projected = [
        core / "app",
        packages / "org.active/current.json",
        packages / "org.active/2.0.0/cifereca-plugin.json",
        packages / "org.active/2.0.0/payload.bin",
    ]
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_BYTES", sum(path.stat().st_size for path in projected))
    photo = create_snapshot(store, core, packages, active_packages=True)
    assert validate_snapshot(photo)["active_packages"]["org.active"]["version"] == "2.0.0"


def test_inactive_inspection_is_entry_bounded_without_copying_its_bytes(package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.disabled", {"9.0.0": b"disabled" * 1000}, active=None)
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_ENTRIES", 2)
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_BYTES", (core / "app").stat().st_size)
    with pytest.raises(ValueError, match="snapshot_entry_limit"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_active_pointer_change_during_copy_is_refused(package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    original = snapshot._copy_tree

    def switch_before_copy(source, destination, rows, **kwargs):
        if Path(source) == packages / "org.active/2.0.0":
            (packages / "org.active/current.json").write_text(
                json.dumps({"active": "1.0.0", "previous": "2.0.0"}), encoding="utf-8")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", switch_before_copy)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_active_package_manifest_identity_mismatch_is_refused(package_trees):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    path = packages / "org.active/1.0.0/cifereca-plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["package"]["version"] = "9.0.0"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_plugin_manifest_identity"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_legacy_package_layout_is_refused_closed(package_trees):
    store, core, packages = package_trees
    target = packages / "org.active/versions/1.0.0"
    target.mkdir(parents=True)
    (target / "payload.bin").write_bytes(b"legacy")
    (packages / "org.active/current.json").write_text(
        json.dumps({"active": "1.0.0", "previous": None}), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_legacy_packages_unsupported"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_active_pointer_symlink_is_refused(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    external = tmp_path / "pointer.json"
    external.write_text('{"active":"1.0.0"}', encoding="utf-8")
    (packages / "org.active/current.json").unlink()
    (packages / "org.active/current.json").symlink_to(external)
    with pytest.raises(ValueError, match="snapshot_package_pointer_invalid"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_malformed_inactive_pointer_is_not_silently_ignored(package_trees):
    store, core, packages = package_trees
    _write_package(packages, "org.disabled", {"1.0.0": b"disabled"}, active=None)
    (packages / "org.disabled/current.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_package_pointer_invalid"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_active_projection_metadata_tampering_is_refused(package_trees):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True)
    path = photo / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["active_packages"]["org.active"]["version"] = "1.0.0"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_manifest_invalid"):
        validate_snapshot(photo)


def test_active_package_addition_during_copy_is_refused(package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    original = snapshot._copy_tree

    def add_before_copy(source, destination, rows, **kwargs):
        if Path(source) == packages / "org.active/1.0.0":
            _write_package(packages, "org.new", {"1.0.0": b"new"}, active="1.0.0")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", add_before_copy)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_inactive_history_change_does_not_block_active_projection(package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    original = snapshot._copy_tree

    def change_history_before_copy(source, destination, rows, **kwargs):
        if Path(source) == packages / "org.active/2.0.0":
            (packages / "org.active/1.0.0/payload.bin").write_bytes(b"changed history")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", change_history_before_copy)
    photo = create_snapshot(store, core, packages, active_packages=True)
    assert validate_snapshot(photo)["active_packages"]["org.active"]["version"] == "2.0.0"
    assert not (photo / "plugins/org.active/1.0.0").exists()


def test_duplicate_snapshot_manifest_keys_are_refused(trees):
    photo = create_snapshot(*trees)
    path = photo / "manifest.json"
    payload = path.read_text(encoding="utf-8")
    path.write_text(payload.replace('"schema":1', '"schema":1,"schema":1', 1), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_manifest_invalid"):
        validate_snapshot(photo)


def test_empty_active_package_store_is_valid(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = create_snapshot(store, core, packages, active_packages=True)
    assert validate_snapshot(photo)["active_packages"] == {}
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    assert (destination / "plugins").is_dir()
    assert list((destination / "plugins").iterdir()) == []


def test_rollback_expired_marker_preserves_only_the_active_package(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous=None)
    (packages / "org.active/current.json").write_text(
        json.dumps({"active": "2.0.0", "previous": None, "rollback_expired": True}),
        encoding="utf-8")
    photo = create_snapshot(store, core, packages, active_packages=True)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    restored = destination / "plugins"
    assert json.loads((restored / "org.active/current.json").read_text(encoding="utf-8")) == {
        "active": "2.0.0", "previous": None, "rollback_expired": True}
    assert not (restored / "org.active/1.0.0").exists()
    from cifereca.plugins import PackageStore
    assert PackageStore(restored).active_version("org.active") == "2.0.0"


def test_duplicate_active_pointer_keys_are_refused(package_trees):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    (packages / "org.active/current.json").write_text(
        '{"active":"1.0.0","active":"2.0.0","previous":null}', encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_package_pointer_invalid"):
        create_snapshot(store, core, packages, active_packages=True)
    assert list(store.iterdir()) == []


def test_static_qualification_binds_core_graph_and_survives_source_loss(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core, "1.2.3")
    _write_package(packages, "org.dep", {"1.0.0": b"dependency"}, active="1.0.0")
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    _set_requires(packages, "org.active", "2.0.0", "fixture.org.dep")
    (packages / "org.active/2.0.0/fixture_plugin.py").write_text(
        'raise RuntimeError("entrypoint must not be imported")\n', encoding="utf-8")
    enabled = ["fixture.org.active", "fixture.org.dep"]
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=enabled, now=100)
    evidence = validate_snapshot(photo)["qualification"]
    assert evidence["core"] == {"name": "cifereca", "version": "1.2.3"}
    assert evidence["runtime"] == "unverified"
    assert evidence["order"] == ["fixture.org.dep", "fixture.org.active"]
    shutil.rmtree(core)
    shutil.rmtree(packages)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    assert (destination / "plugins/org.active/2.0.0/payload.bin").read_bytes() == b"current"


def test_static_qualification_refuses_disabled_dependency(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.dep", {"1.0.0": b"dependency"}, active="1.0.0")
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    _set_requires(packages, "org.active", "1.0.0", "fixture.org.dep")
    with pytest.raises(ValueError, match="snapshot_dependency_disabled"):
        create_snapshot(store, core, packages, active_packages=True,
                        enabled_plugins=["fixture.org.active"])
    assert list(store.iterdir()) == []


def test_static_qualification_refuses_incompatible_plugin_api(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    path = packages / "org.active/1.0.0/cifereca-plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["package"]["plugin_api"] = ">=99,<100"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_plugin_qualification_failed"):
        create_snapshot(store, core, packages, active_packages=True,
                        enabled_plugins=["fixture.org.active"])
    assert list(store.iterdir()) == []


def test_static_qualification_namespaces_only_enabled_packages(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    for package_id in ("org.a", "org.b"):
        _write_package(packages, package_id, {"1.0.0": b"current"}, active="1.0.0")
        (packages / package_id / "1.0.0/shared.py").write_text("VALUE = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_namespace_conflict"):
        create_snapshot(store, core, packages, active_packages=True,
                        enabled_plugins=["fixture.org.a", "fixture.org.b"])
    assert list(store.iterdir()) == []
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.a"])
    assert validate_snapshot(photo)["qualification"]["enabled"] == ["fixture.org.a"]


def test_static_qualification_refuses_invalid_core_metadata(package_trees):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    with pytest.raises(ValueError, match="snapshot_core_qualification_failed"):
        create_snapshot(store, core, packages, active_packages=True,
                        enabled_plugins=["fixture.org.active"])
    assert list(store.iterdir()) == []


def test_static_qualification_evidence_tampering_is_refused(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"])
    path = photo / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["qualification"]["core"]["version"] = "9.0.0"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_qualification_mismatch"):
        validate_snapshot(photo)


def test_static_qualification_requires_active_projection(trees):
    store, core, plugins = trees
    with pytest.raises(ValueError, match="snapshot_qualification_requires_active_packages"):
        create_snapshot(store, core, plugins, enabled_plugins=[])
    assert list(store.iterdir()) == []


def test_static_qualification_allows_empty_enabled_core_only(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    photo = create_snapshot(store, core, packages, active_packages=True, enabled_plugins=[])
    evidence = validate_snapshot(photo)["qualification"]
    assert evidence["enabled"] == []
    assert evidence["packages"] == {}
    assert evidence["order"] == []
    assert evidence["runtime"] == "unverified"


def test_static_qualification_refuses_dependency_cycle(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.a", {"1.0.0": b"a"}, active="1.0.0")
    _write_package(packages, "org.b", {"1.0.0": b"b"}, active="1.0.0")
    _set_requires(packages, "org.a", "1.0.0", "fixture.org.b")
    _set_requires(packages, "org.b", "1.0.0", "fixture.org.a")
    with pytest.raises(ValueError, match="snapshot_dependency_cycle"):
        create_snapshot(store, core, packages, active_packages=True,
                        enabled_plugins=["fixture.org.a", "fixture.org.b"])
    assert list(store.iterdir()) == []


def test_static_qualification_refuses_only_enabled_conflicts(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.a", {"1.0.0": b"a"}, active="1.0.0")
    _write_package(packages, "org.b", {"1.0.0": b"b"}, active="1.0.0")
    path = packages / "org.a/1.0.0/cifereca-plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["plugins"][0]["conflicts"] = ["fixture.org.b"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_plugin_conflict"):
        create_snapshot(store, core, packages, active_packages=True,
                        enabled_plugins=["fixture.org.a", "fixture.org.b"])
    assert list(store.iterdir()) == []
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.a"])
    assert validate_snapshot(photo)["qualification"]["enabled"] == ["fixture.org.a"]


def test_static_qualification_does_not_mutate_source_files(package_trees):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")

    def contents(root):
        return {path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*") if path.is_file()}

    before = (contents(core), contents(packages))
    create_snapshot(store, core, packages, active_packages=True,
                    enabled_plugins=["fixture.org.active"])
    assert (contents(core), contents(packages)) == before


def test_runtime_smoke_executes_at_original_restored_paths(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    command = core / "runtime-check"
    command.write_text(
        f"#!{sys.executable}\n"
        "import json,sys\n"
        "from pathlib import Path\n"
        "payload=(Path(sys.argv[1])/\"org.active/1.0.0/payload.bin\").read_bytes()\n"
        "print(json.dumps({\"core_ready\":True,\"plugins_ready\":payload==b\"current\"}))\n",
        encoding="utf-8")
    command.chmod(0o755)
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"])
    shutil.rmtree(core)
    shutil.rmtree(packages)
    _restore_original(photo, core, packages, tmp_path)

    def smoke(restored_core, restored_plugins):
        assert restored_core == core
        assert restored_plugins == packages
        output = subprocess.check_output(
            [str(restored_core / "runtime-check"), str(restored_plugins)], text=True)
        return json.loads(output)

    evidence = smoke_restored_snapshot(photo, core, packages, smoke=smoke)
    assert evidence["snapshot"] == photo.name
    assert evidence["enabled"] == ["fixture.org.active"]
    assert evidence["core_ready"] is True
    assert evidence["plugins_ready"] is True
    assert len(evidence["qualification_sha256"]) == 64
    assert "desktop_ready" not in evidence


def test_runtime_smoke_refuses_restored_drift_before_callback(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"])
    shutil.rmtree(core)
    shutil.rmtree(packages)
    _restore_original(photo, core, packages, tmp_path)
    (packages / "org.active/1.0.0/payload.bin").write_bytes(b"drift")

    def unexpected(*_):
        raise AssertionError("smoke must not run")

    with pytest.raises(ValueError, match="snapshot_restored_plugins_mismatch"):
        smoke_restored_snapshot(photo, core, packages, smoke=unexpected)


def test_runtime_smoke_sanitizes_callback_failure(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"])
    shutil.rmtree(core)
    shutil.rmtree(packages)
    _restore_original(photo, core, packages, tmp_path)

    def fail(*_):
        raise ValueError("raw sensitive error")

    with pytest.raises(ValueError, match="^snapshot_runtime_smoke_failed$"):
        smoke_restored_snapshot(photo, core, packages, smoke=fail)
    assert (packages / "org.active/1.0.0/payload.bin").read_bytes() == b"current"


def test_runtime_smoke_detects_mutation_without_healing(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"])
    shutil.rmtree(core)
    shutil.rmtree(packages)
    _restore_original(photo, core, packages, tmp_path)

    def mutate(restored_core, restored_plugins):
        (restored_plugins / "org.active/1.0.0/payload.bin").write_bytes(b"mutated")
        return {"core_ready": True, "plugins_ready": True}

    with pytest.raises(ValueError, match="snapshot_runtime_mutation"):
        smoke_restored_snapshot(photo, core, packages, smoke=mutate)
    assert (packages / "org.active/1.0.0/payload.bin").read_bytes() == b"mutated"


def test_runtime_smoke_rejects_unbounded_and_negative_results(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"])
    shutil.rmtree(core)
    shutil.rmtree(packages)
    _restore_original(photo, core, packages, tmp_path)
    with pytest.raises(ValueError, match="snapshot_runtime_smoke_result_invalid"):
        smoke_restored_snapshot(
            photo, core, packages,
            smoke=lambda *_: {"core_ready": True, "plugins_ready": True, "raw": "secret"})
    with pytest.raises(ValueError, match="snapshot_runtime_smoke_failed"):
        smoke_restored_snapshot(
            photo, core, packages,
            smoke=lambda *_: {"core_ready": True, "plugins_ready": False})


def test_runtime_smoke_requires_static_qualification(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(store, core, packages, active_packages=True)
    shutil.rmtree(core)
    shutil.rmtree(packages)
    _restore_original(photo, core, packages, tmp_path)

    def unexpected(*_):
        raise AssertionError("smoke must not run")

    with pytest.raises(ValueError, match="snapshot_qualification_required"):
        smoke_restored_snapshot(photo, core, packages, smoke=unexpected)


class SimulatedCrash(Exception):
    pass


def test_transaction_recovers_applied_and_complete_idempotently(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    applied = transaction.begin_snapshot_materialization(photo, destination, journal)
    assert applied["state"] == "applied"

    def smoke(restored_core, restored_plugins):
        assert restored_core == destination / "core"
        assert restored_plugins == destination / "plugins"
        return {"core_ready": True, "plugins_ready": True}

    complete = transaction.recover_snapshot_materialization(journal, smoke=smoke)
    assert complete["state"] == "complete"
    assert complete["runtime"]["core_ready"] is True
    assert complete["runtime"]["plugins_ready"] is True
    before = journal.read_bytes()
    assert transaction.recover_snapshot_materialization(journal) == complete
    assert journal.read_bytes() == before


def test_transaction_recovers_crash_before_copy(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    original = transaction.materialize_snapshot

    def crash(*_, **__):
        raise SimulatedCrash()

    monkeypatch.setattr(transaction, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    assert json.loads(journal.read_text(encoding="utf-8"))["state"] == "pending"
    assert not destination.exists()
    monkeypatch.setattr(transaction, "materialize_snapshot", original)
    receipt = transaction.recover_snapshot_materialization(journal)
    assert receipt["state"] == "applied"
    assert (destination / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"current"


def test_transaction_recovers_crash_after_publishing_journal(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    original = transaction.materialize_snapshot

    def crash(*args, **kwargs):
        callback = kwargs["_before_publish"]

        def crash_callback(stage, manifest):
            callback(stage, manifest)
            raise SimulatedCrash()

        kwargs["_before_publish"] = crash_callback
        return original(*args, **kwargs)

    monkeypatch.setattr(transaction, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    assert json.loads(journal.read_text(encoding="utf-8"))["state"] == "publishing"
    assert not destination.exists()
    monkeypatch.setattr(transaction, "materialize_snapshot", original)
    assert transaction.recover_snapshot_materialization(journal)["state"] == "applied"


def test_transaction_recovers_rename_without_copying_again(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    original = transaction.materialize_snapshot

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise SimulatedCrash()

    monkeypatch.setattr(transaction, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    assert json.loads(journal.read_text(encoding="utf-8"))["state"] == "publishing"
    assert (destination / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"current"

    def unexpected(*_, **__):
        raise AssertionError("copy must not run after a durable rename")

    monkeypatch.setattr(transaction, "materialize_snapshot", unexpected)
    assert transaction.recover_snapshot_materialization(journal)["state"] == "applied"


def test_transaction_recovers_smoke_pending(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"

    def crash(*_):
        raise SimulatedCrash()

    with pytest.raises(ValueError, match="snapshot_runtime_smoke_failed"):
        transaction.begin_snapshot_materialization(photo, destination, journal, smoke=crash)
    assert json.loads(journal.read_text(encoding="utf-8"))["state"] == "smoke_pending"
    with pytest.raises(ValueError, match="snapshot_runtime_smoke_required"):
        transaction.recover_snapshot_materialization(journal)
    receipt = transaction.recover_snapshot_materialization(
        journal, smoke=lambda *_: {"core_ready": True, "plugins_ready": True})
    assert receipt["state"] == "complete"
    assert receipt["runtime"]["plugins_ready"] is True


def test_transaction_preserves_foreign_destination_on_recovery(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"

    def crash(*_, **__):
        raise SimulatedCrash()

    monkeypatch.setattr(transaction, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    destination.mkdir()
    foreign = destination / "user-data"
    foreign.write_bytes(b"preserve")
    with pytest.raises(ValueError, match="snapshot_recovery_destination_mismatch"):
        transaction.recover_snapshot_materialization(journal)
    assert foreign.read_bytes() == b"preserve"
    assert json.loads(journal.read_text(encoding="utf-8"))["state"] == "pending"


def test_transaction_rejects_runtime_journal_tampering(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    transaction.begin_snapshot_materialization(
        photo, destination, journal,
        smoke=lambda *_: {"core_ready": True, "plugins_ready": True})
    record = json.loads(journal.read_text(encoding="utf-8"))
    record["runtime"]["qualification_sha256"] = "0" * 64
    journal.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_transaction_journal_invalid"):
        transaction.recover_snapshot_materialization(journal)
    assert (destination / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"current"


def test_transaction_refuses_existing_destination_and_journal(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    destination.mkdir()
    foreign = destination / "user-data"
    foreign.write_bytes(b"preserve")
    journal = tmp_path / "transaction.json"
    with pytest.raises(ValueError, match="snapshot_destination_exists"):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    assert foreign.read_bytes() == b"preserve"
    assert not journal.exists()
    other = tmp_path / "other"
    journal.write_bytes(b"foreign journal")
    with pytest.raises(ValueError, match="snapshot_transaction_journal_exists"):
        transaction.begin_snapshot_materialization(photo, other, journal)
    assert journal.read_bytes() == b"foreign journal"
    assert not other.exists()


def test_materialize_late_destination_is_never_replaced(trees, tmp_path, monkeypatch):
    photo = create_snapshot(*trees)
    destination = tmp_path / "restored"
    original = snapshot._rename_noreplace

    def late(destination_fd, staged, target, code):
        destination.mkdir()
        (destination / "user-data").write_bytes(b"preserve")
        return original(destination_fd, staged, target, code)

    monkeypatch.setattr(snapshot, "_rename_noreplace", late)
    with pytest.raises(ValueError, match="snapshot_destination_exists"):
        materialize_snapshot(photo, destination)
    assert (destination / "user-data").read_bytes() == b"preserve"
    assert not list(tmp_path.glob(".restore-*"))


def test_transaction_rejects_overlap_tampering(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"

    def crash(*_, **__):
        raise SimulatedCrash()

    monkeypatch.setattr(transaction, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    record = json.loads(journal.read_text(encoding="utf-8"))
    record["destination"] = str(photo)
    journal.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_transaction_overlap"):
        transaction.recover_snapshot_materialization(journal)
    assert validate_snapshot(photo)["id"] == photo.name
    with pytest.raises(ValueError, match="snapshot_transaction_overlap"):
        transaction.begin_snapshot_materialization(photo, photo, tmp_path / "other.json")
    assert not (tmp_path / "other.json").exists()


def _crash_materialization_process(photo, destination, journal, *, during_copy=False):
    script = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[4])
import cifereca.updater_snapshot_transaction as transaction
original = transaction.materialize_snapshot
def crash(*args, **kwargs):
    callback = kwargs["_before_publish"]
    def exit_process(stage, manifest):
        callback(stage, manifest)
        os._exit(23)
    kwargs["_before_publish"] = exit_process
    return original(*args, **kwargs)
if sys.argv[5] == "copy":
    import cifereca.updater_snapshot as snapshot
    original_copy_file = snapshot._copy_file
    def copy_and_exit(*args):
        original_copy_file(*args)
        os._exit(24)
    snapshot._copy_file = copy_and_exit
else:
    transaction.materialize_snapshot = crash
transaction.begin_snapshot_materialization(
    Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(photo), str(destination), str(journal),
         str(Path(__file__).resolve().parents[1] / "src"),
         "copy" if during_copy else "publish"],
        text=True, capture_output=True, check=False, timeout=30)
    assert completed.returncode == (24 if during_copy else 23), completed.stderr
    record = json.loads(journal.read_text(encoding="utf-8"))
    assert record["state"] == "publishing"
    assert Path(record["stage"]).is_dir()
    assert not destination.exists()
    return record


def test_transaction_cleans_only_its_owned_stage_after_real_process_crash(
        package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    owned = Path(record["stage"])
    foreign = tmp_path / ".restore-foreign"
    foreign.mkdir()
    preserved = foreign / "user-data"
    preserved.write_bytes(b"preserve")

    receipt = transaction.recover_snapshot_materialization(journal)

    assert receipt["state"] == "applied"
    assert set(receipt) == {"schema", "id", "state", "snapshot"}
    assert not owned.exists()
    assert preserved.read_bytes() == b"preserve"
    assert (destination / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"current"


def test_transaction_cleans_partial_stage_after_copy_process_crash(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal, during_copy=True)
    owned = Path(record["stage"])

    receipt = transaction.recover_snapshot_materialization(journal)

    assert receipt["state"] == "applied"
    assert not owned.exists()
    assert (destination / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"current"


def test_transaction_refuses_foreign_content_in_owned_stage(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    stage = Path(record["stage"])
    foreign = stage / "core/user-data"
    foreign.write_bytes(b"preserve")

    with pytest.raises(ValueError, match="snapshot_recovery_stage_foreign"):
        transaction.recover_snapshot_materialization(journal)

    assert foreign.read_bytes() == b"preserve"
    assert stage.is_dir()
    assert not destination.exists()


def test_transaction_refuses_symlink_substitution_of_owned_stage(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    stage = Path(record["stage"])
    shutil.rmtree(stage)
    external = tmp_path / "external"
    external.mkdir()
    preserved = external / "user-data"
    preserved.write_bytes(b"preserve")
    stage.symlink_to(external, target_is_directory=True)

    with pytest.raises(ValueError, match="snapshot_recovery_stage_unowned"):
        transaction.recover_snapshot_materialization(journal)

    assert stage.is_symlink()
    assert preserved.read_bytes() == b"preserve"
    assert not destination.exists()


def test_transaction_refuses_stage_identity_tampering(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    stage = Path(record["stage"])
    record["stage_identity"]["ino"] += 1
    journal.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError, match="snapshot_recovery_stage_unowned"):
        transaction.recover_snapshot_materialization(journal)

    assert stage.is_dir()
    assert not destination.exists()


def test_transaction_refuses_pre_stage_journal_schema(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    stage = Path(record["stage"])
    record["schema"] = 1
    journal.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError, match="snapshot_transaction_journal_invalid"):
        transaction.recover_snapshot_materialization(journal)

    assert stage.is_dir()
    assert not destination.exists()


def test_transaction_rejects_stage_parent_tampering_without_deletion(package_trees, tmp_path):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    foreign = photo.parent / Path(record["stage"]).name
    foreign.mkdir()
    preserved = foreign / "user-data"
    preserved.write_bytes(b"preserve")
    record["stage"] = str(foreign)
    journal.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError, match="snapshot_transaction_journal_invalid"):
        transaction.recover_snapshot_materialization(journal)

    assert preserved.read_bytes() == b"preserve"
    assert not destination.exists()


def test_transaction_refuses_preexisting_deterministic_stage(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"

    class FixedId:
        hex = "a" * 32

    monkeypatch.setattr(transaction, "uuid4", lambda: FixedId())
    stage = tmp_path / f".restore-{FixedId.hex}"
    stage.mkdir()
    preserved = stage / "user-data"
    preserved.write_bytes(b"preserve")

    with pytest.raises(ValueError, match="snapshot_transaction_stage_exists"):
        transaction.begin_snapshot_materialization(photo, destination, journal)

    assert preserved.read_bytes() == b"preserve"
    assert not journal.exists()
    assert not destination.exists()


def test_owned_stage_cleanup_is_entry_bounded(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    record = _crash_materialization_process(photo, destination, journal)
    stage = Path(record["stage"])
    manifest = validate_snapshot(photo)
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_ENTRIES", 1)

    with pytest.raises(ValueError, match="snapshot_entry_limit"):
        transaction._cleanup_owned_stage(record, manifest, None)

    assert stage.is_dir()
    assert not destination.exists()


def test_recovery_preserves_stage_ambiguity_after_durable_rename(
        package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    photo = _qualified_photo(store, core, packages)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    original = transaction.materialize_snapshot

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise SimulatedCrash()

    monkeypatch.setattr(transaction, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        transaction.begin_snapshot_materialization(photo, destination, journal)
    record = json.loads(journal.read_text(encoding="utf-8"))
    stage = Path(record["stage"])
    stage.mkdir()
    preserved = stage / "user-data"
    preserved.write_bytes(b"preserve")

    with pytest.raises(ValueError, match="snapshot_recovery_stage_overlap"):
        transaction.recover_snapshot_materialization(journal)

    assert preserved.read_bytes() == b"preserve"
    assert (destination / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"current"


def test_managed_projection_preserves_pointers_without_inactive_payloads(
        package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"old", "2.0.0": b"current"},
                   active="2.0.0", previous="1.0.0")
    _write_package(packages, "org.inactive", {"9.0.0": b"inactive"},
                   active=None, previous="9.0.0")
    _write_package(packages, "org.unmanaged", {"8.0.0": b"unmanaged"}, active=None)
    photo = create_snapshot(
        store, core, packages, active_packages=True,
        enabled_plugins=["fixture.org.active"],
        managed_packages=["org.active", "org.inactive", "org.absent"])

    manifest = validate_snapshot(photo)
    assert manifest["managed_packages"] == {
        "org.active": {
            "present": True,
            "pointer_sha256": manifest["active_packages"]["org.active"]["pointer_sha256"],
            "active": "2.0.0",
        },
        "org.inactive": {
            "present": True,
            "pointer_sha256": manifest["trees"]["plugins"]["org.inactive/current.json"]["sha256"],
            "active": None,
        },
        "org.absent": {"present": False, "pointer_sha256": None, "active": None},
    }
    assert (photo / "plugins/org.inactive/current.json").is_file()
    assert not (photo / "plugins/org.inactive/9.0.0").exists()
    assert not (photo / "plugins/org.active/1.0.0").exists()
    assert not (photo / "plugins/org.unmanaged").exists()
    assert not (photo / "plugins/org.absent").exists()

    shutil.rmtree(core)
    shutil.rmtree(packages)
    assert validate_snapshot(photo)["qualification"]["runtime"] == "unverified"
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    assert json.loads((destination / "plugins/org.inactive/current.json").read_text()) == {
        "active": None, "previous": "9.0.0",
    }
    assert not (destination / "plugins/org.inactive/9.0.0").exists()
    assert (destination / "plugins/org.active/2.0.0/payload.bin").read_bytes() == b"current"


def test_managed_projection_metadata_tampering_is_refused(package_trees):
    store, core, packages = package_trees
    _write_package(packages, "org.inactive", {"9.0.0": b"inactive"}, active=None)
    photo = create_snapshot(store, core, packages, active_packages=True,
                            managed_packages=["org.inactive", "org.absent"])
    path = photo / "manifest.json"
    original = path.read_bytes()
    mutations = (
        ("org.inactive", "active", "9.0.0"),
        ("org.inactive", "pointer_sha256", "0" * 64),
        ("org.absent", "present", True),
    )
    for package_id, key, value in mutations:
        manifest = json.loads(original)
        manifest["managed_packages"][package_id][key] = value
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="snapshot_manifest_invalid"):
            validate_snapshot(photo)
        path.write_bytes(original)


def test_managed_inactive_pointer_change_during_copy_is_refused(
        package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    _write_package(packages, "org.inactive", {"9.0.0": b"inactive"},
                   active=None, previous=None)
    original = snapshot._copy_tree

    def change_pointer(source, destination, rows, **kwargs):
        if Path(source) == packages / "org.active/1.0.0":
            (packages / "org.inactive/current.json").write_text(
                json.dumps({"active": None, "previous": "9.0.0"}), encoding="utf-8")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", change_pointer)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, packages, active_packages=True,
                        managed_packages=["org.active", "org.inactive"])
    assert list(store.iterdir()) == []


def test_managed_absent_package_appearance_during_copy_is_refused(
        package_trees, monkeypatch):
    store, core, packages = package_trees
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    original = snapshot._copy_tree

    def add_package(source, destination, rows, **kwargs):
        if Path(source) == packages / "org.active/1.0.0":
            _write_package(packages, "org.late", {"1.0.0": b"late"}, active=None)
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", add_package)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, packages, active_packages=True,
                        managed_packages=["org.active", "org.late"])
    assert list(store.iterdir()) == []


def test_managed_projection_input_is_strict(package_trees):
    store, core, packages = package_trees
    with pytest.raises(ValueError, match="snapshot_managed_requires_active_packages"):
        create_snapshot(store, core, packages, managed_packages=[])
    for value in ("org.active", ["org.active", "org.active"], ["../invalid"]):
        with pytest.raises(ValueError, match="snapshot_managed_packages_invalid"):
            create_snapshot(store, core, packages, active_packages=True, managed_packages=value)
    assert list(store.iterdir()) == []


def _active_restore_fixture(tmp_path, monkeypatch, *, technical_config=None):
    from cifereca import updater
    store, core, packages = (tmp_path / name for name in ("store", "core", "packages"))
    for path in (store, core, packages):
        path.mkdir()
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"before"},
                   active="1.0.0", previous=None)
    _write_package(packages, "org.inactive", {"9.0.0": b"old-inactive"},
                   active=None, previous="9.0.0")
    _write_package(packages, "org.unmanaged", {"7.0.0": b"unmanaged"}, active="7.0.0")
    managed = ["org.active", "org.inactive", "org.absent"]
    photo = create_snapshot(
        store, core, packages, active_packages=True,
        enabled_plugins=["fixture.org.active", "fixture.org.unmanaged"],
        managed_packages=managed, technical_config=technical_config)
    unmanaged_before = updater._package_identity_at("org.unmanaged", packages / "org.unmanaged")

    (packages / "org.active/1.0.0/payload.bin").write_bytes(b"after-same-version")
    _write_package(packages, "org.active", {"2.0.0": b"after-new-version"},
                   active="2.0.0", previous="1.0.0")
    _write_package(packages, "org.inactive", {"10.0.0": b"after-inactive"},
                   active="10.0.0", previous="9.0.0")
    _write_package(packages, "org.absent", {"3.0.0": b"after-absent"}, active="3.0.0")
    preserved = packages / "user-data"
    preserved.write_bytes(b"preserve")
    monkeypatch.setattr(updater, "_plugin_packages_root", lambda: packages)
    expected_after = restore.capture_managed_identities(packages, managed)
    journal = tmp_path / "restore.json"
    return photo, packages, journal, managed, expected_after, unmanaged_before, preserved


def _assert_active_restored(packages, unmanaged_before, preserved):
    from cifereca import updater
    assert (packages / "org.active/1.0.0/payload.bin").read_bytes() == b"before"
    assert not (packages / "org.active/2.0.0").exists()
    assert json.loads((packages / "org.active/current.json").read_text()) == {
        "active": "1.0.0", "previous": None,
    }
    assert json.loads((packages / "org.inactive/current.json").read_text()) == {
        "active": None, "previous": "9.0.0",
    }
    assert [path.name for path in (packages / "org.inactive").iterdir()] == ["current.json"]
    assert not (packages / "org.absent").exists()
    assert updater._package_identity_at("org.unmanaged", packages / "org.unmanaged") == unmanaged_before
    assert preserved.read_bytes() == b"preserve"


def test_active_functional_restore_replaces_only_managed_packages(tmp_path, monkeypatch):
    photo, packages, journal, managed, expected, unmanaged, preserved = _active_restore_fixture(
        tmp_path, monkeypatch)
    receipt = restore.begin_active_functional_restore(
        photo, packages, journal, managed_packages=managed, expected_after=expected)

    assert receipt["state"] == "complete"
    assert receipt["managed_count"] == 3
    assert set(receipt) == {"schema", "id", "state", "snapshot", "managed_count"}
    _assert_active_restored(packages, unmanaged, preserved)
    assert not list(tmp_path.glob(".restore-*"))
    assert json.loads(journal.read_text())["state"] == "complete"
    before = journal.read_bytes()
    assert restore.recover_active_functional_restore(journal) == receipt
    assert journal.read_bytes() == before


def test_active_functional_restore_refuses_stale_after_without_mutation(tmp_path, monkeypatch):
    photo, packages, journal, managed, expected, _, _ = _active_restore_fixture(tmp_path, monkeypatch)
    payload = packages / "org.active/1.0.0/payload.bin"
    payload.write_bytes(b"concurrent-change")

    with pytest.raises(ValueError, match="snapshot_restore_state_changed"):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected)

    assert payload.read_bytes() == b"concurrent-change"
    assert not journal.exists()
    assert not list(tmp_path.glob(".restore-*"))


def test_active_functional_restore_recovers_partial_package_mutation(tmp_path, monkeypatch):
    from cifereca import updater
    photo, packages, journal, managed, expected, unmanaged, preserved = _active_restore_fixture(
        tmp_path, monkeypatch)
    original = updater._restore_transaction_packages

    def partial(path, transaction):
        package_id = sorted(transaction["packages"])[0]
        original(path, {"packages": {package_id: transaction["packages"][package_id]}})
        raise SimulatedCrash()

    monkeypatch.setattr(updater, "_restore_transaction_packages", partial)
    with pytest.raises(SimulatedCrash):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected)
    assert json.loads(journal.read_text())["state"] == "restoring"

    monkeypatch.setattr(updater, "_restore_transaction_packages", original)
    receipt = restore.recover_active_functional_restore(journal)
    assert receipt["state"] == "complete"
    _assert_active_restored(packages, unmanaged, preserved)


def test_active_functional_restore_recovers_preparing_crash(tmp_path, monkeypatch):
    photo, packages, journal, managed, expected, unmanaged, preserved = _active_restore_fixture(
        tmp_path, monkeypatch)
    original = restore.materialize_snapshot

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise SimulatedCrash()

    monkeypatch.setattr(restore, "materialize_snapshot", crash)
    with pytest.raises(SimulatedCrash):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected)
    record = json.loads(journal.read_text())
    assert record["state"] == "preparing"
    assert Path(record["stage"]).is_dir()

    monkeypatch.setattr(restore, "materialize_snapshot", original)
    receipt = restore.recover_active_functional_restore(journal)
    assert receipt["state"] == "complete"
    _assert_active_restored(packages, unmanaged, preserved)


def test_active_functional_restore_verification_failure_blocks_recovery(tmp_path, monkeypatch):
    from cifereca import updater
    photo, packages, journal, managed, expected, _, _ = _active_restore_fixture(tmp_path, monkeypatch)
    original = updater._restore_transaction_packages

    def corrupt(path, transaction):
        original(path, transaction)
        (packages / "org.active/current.json").write_text(
            json.dumps({"active": None, "previous": None}), encoding="utf-8")

    monkeypatch.setattr(updater, "_restore_transaction_packages", corrupt)
    with pytest.raises(ValueError, match="snapshot_restore_verification_failed"):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected)
    record = json.loads(journal.read_text())
    assert record["state"] == "verification_failed"
    assert Path(record["stage"]).is_dir()

    def unexpected(*args, **kwargs):
        raise AssertionError("verification failure must not authorize another deletion")

    monkeypatch.setattr(updater, "_restore_transaction_packages", unexpected)
    with pytest.raises(ValueError, match="snapshot_restore_verification_failed"):
        restore.recover_active_functional_restore(journal)
    assert json.loads((packages / "org.active/current.json").read_text()) == {
        "active": None, "previous": None,
    }


def test_active_functional_restore_requires_exact_managed_scope(tmp_path, monkeypatch):
    photo, packages, journal, _, expected, _, _ = _active_restore_fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="snapshot_restore_scope_invalid"):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=["org.active"], expected_after=expected)
    assert not journal.exists()
    assert not list(tmp_path.glob(".restore-*"))


def test_runtime_smoke_accepts_managed_inactive_pointer_projection(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    _write_package(packages, "org.inactive", {"9.0.0": b"inactive"}, active=None)
    photo = create_snapshot(
        store, core, packages, active_packages=True,
        enabled_plugins=["fixture.org.active"],
        managed_packages=["org.active", "org.inactive"])
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)

    evidence = smoke_restored_snapshot(
        photo, destination / "core", destination / "plugins",
        smoke=lambda *_: {"core_ready": True, "plugins_ready": True})

    assert evidence["core_ready"] is True
    assert evidence["plugins_ready"] is True


def test_active_functional_recovery_preserves_symlink_substitution(tmp_path, monkeypatch):
    from cifereca import updater
    photo, packages, journal, managed, expected, _, _ = _active_restore_fixture(tmp_path, monkeypatch)
    original = updater._restore_transaction_packages

    def crash(*args, **kwargs):
        raise SimulatedCrash()

    monkeypatch.setattr(updater, "_restore_transaction_packages", crash)
    with pytest.raises(SimulatedCrash):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected)
    shutil.rmtree(packages / "org.inactive")
    external = tmp_path / "external"
    external.mkdir()
    preserved = external / "user-data"
    preserved.write_bytes(b"preserve")
    (packages / "org.inactive").symlink_to(external, target_is_directory=True)

    with pytest.raises(ValueError, match="snapshot_restore_state_changed"):
        restore.recover_active_functional_restore(journal)

    assert (packages / "org.inactive").is_symlink()
    assert preserved.read_bytes() == b"preserve"
    assert json.loads(journal.read_text())["state"] == "restoring"
    monkeypatch.setattr(updater, "_restore_transaction_packages", original)


def _write_technical_config(root):
    root.mkdir(parents=True, exist_ok=True)
    path = root / "plugins-state.json"
    value = {
        "enabled": {"fixture.org.active": True},
        "priority": {"fixture.org.active": 10},
        "active_packages": {"org.active": "1.0.0"},
        "identity_enabled": {"fixture.org.active": {"identity-a": True}},
    }
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def test_technical_config_is_autonomous_and_exact(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    config = _write_technical_config(tmp_path / "config")
    original = config.read_bytes()
    photo = create_snapshot(
        store, core, packages, active_packages=True,
        enabled_plugins=["fixture.org.active"], managed_packages=["org.active"],
        technical_config=config)
    assert set(validate_snapshot(photo)["trees"]) == {"core", "plugins", "technical"}

    shutil.rmtree(core)
    shutil.rmtree(packages)
    config.unlink()
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    restored = destination / "technical/plugins-state.json"
    assert restored.read_bytes() == original
    assert restored.stat().st_mode & 0o777 == 0o600
    assert [path.name for path in (destination / "technical").iterdir()] == ["plugins-state.json"]
    evidence = smoke_restored_snapshot(
        photo, destination / "core", destination / "plugins",
        technical=destination / "technical",
        smoke=lambda *_: {"core_ready": True, "plugins_ready": True})
    assert evidence["plugins_ready"] is True


def test_technical_config_smoke_detects_mutation_without_healing(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    config = _write_technical_config(tmp_path / "config")
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"], technical_config=config)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    restored = destination / "technical/plugins-state.json"

    def mutate(*_):
        restored.write_bytes(b"{}\n")
        return {"core_ready": True, "plugins_ready": True}

    with pytest.raises(ValueError, match="snapshot_runtime_mutation"):
        smoke_restored_snapshot(photo, destination / "core", destination / "plugins",
                                technical=destination / "technical", smoke=mutate)
    assert restored.read_bytes() == b"{}\n"
    with pytest.raises(ValueError, match="snapshot_restored_technical_mismatch"):
        smoke_restored_snapshot(photo, destination / "core", destination / "plugins",
                                smoke=lambda *_: {"core_ready": True, "plugins_ready": True})


def test_technical_config_input_is_strict(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    config = _write_technical_config(tmp_path / "config")
    with pytest.raises(ValueError, match="snapshot_technical_config_invalid"):
        create_snapshot(store, core, packages, technical_config=config.with_name("other.json"))
    original = config.read_bytes()
    for payload in (b'{"enabled": [], "priority": {}, "active_packages": {}, "identity_enabled": {}}\n',
                    b'{"unknown": {}}\n'):
        config.write_bytes(payload)
        with pytest.raises(ValueError, match="snapshot_technical_config_invalid"):
            create_snapshot(store, core, packages, technical_config=config)
    config.write_bytes(original)
    monkeypatch.setattr(snapshot, "MAX_TECHNICAL_CONFIG_BYTES", 1)
    with pytest.raises(ValueError, match="snapshot_technical_config_invalid"):
        create_snapshot(store, core, packages, technical_config=config)
    assert list(store.iterdir()) == []


def test_technical_config_default_empty_object_is_preserved(package_trees, tmp_path):
    store, core, packages = package_trees
    config = tmp_path / "config/plugins-state.json"
    config.parent.mkdir()
    config.write_bytes(b"{}\n")
    photo = create_snapshot(store, core, packages, technical_config=config)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)
    assert (destination / "technical/plugins-state.json").read_bytes() == b"{}\n"


def test_technical_config_source_mutation_is_refused(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    config = _write_technical_config(tmp_path / "config")
    original = snapshot._copy_tree

    def mutate(source, destination, rows, **kwargs):
        if Path(source) == core:
            config.write_bytes(b"{}\n")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", mutate)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, packages, technical_config=config)
    assert list(store.iterdir()) == []


def test_materialization_transaction_includes_technical_config(package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    config = _write_technical_config(tmp_path / "config")
    original = config.read_bytes()
    photo = create_snapshot(store, core, packages, active_packages=True,
                            enabled_plugins=["fixture.org.active"], technical_config=config)
    destination = tmp_path / "restored"
    journal = tmp_path / "transaction.json"
    receipt = transaction.begin_snapshot_materialization(
        photo, destination, journal,
        smoke=lambda *_: {"core_ready": True, "plugins_ready": True})

    assert receipt["state"] == "complete"
    assert (destination / "technical/plugins-state.json").read_bytes() == original
    assert transaction.recover_snapshot_materialization(journal) == receipt


def _technical_restore_fixture(tmp_path, monkeypatch):
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    config = _write_technical_config(config_home / "cifereca")
    original = config.read_bytes()
    photo, packages, journal, managed, expected, unmanaged, preserved = _active_restore_fixture(
        tmp_path, monkeypatch, technical_config=config)
    return config, original, photo, packages, journal, managed, expected, unmanaged, preserved


def test_active_restore_restores_exact_technical_config(tmp_path, monkeypatch):
    config, original, photo, packages, journal, managed, expected, unmanaged, preserved = \
        _technical_restore_fixture(tmp_path, monkeypatch)
    config.write_text(json.dumps({
        "enabled": {"fixture.org.active": False},
        "priority": {"fixture.org.active": 99},
        "active_packages": {},
        "identity_enabled": {"fixture.org.active": {"identity-a": False}},
    }), encoding="utf-8")
    config.chmod(0o644)
    expected_technical = restore.capture_technical_identity(config)
    other = config.parent / "other.json"
    other.write_bytes(b"preserve")

    receipt = restore.begin_active_functional_restore(
        photo, packages, journal, managed_packages=managed, expected_after=expected,
        technical_config=config, expected_technical_after=expected_technical)

    assert receipt["state"] == "complete"
    assert config.read_bytes() == original
    assert config.stat().st_mode & 0o777 == 0o600
    assert other.read_bytes() == b"preserve"
    _assert_active_restored(packages, unmanaged, preserved)
    assert not list(config.parent.glob(".plugins-state.json.*.tmp"))
    assert restore.recover_active_functional_restore(journal) == receipt


def test_active_restore_refuses_stale_technical_after(tmp_path, monkeypatch):
    config, _, photo, packages, journal, managed, expected, _, _ = \
        _technical_restore_fixture(tmp_path, monkeypatch)
    expected_technical = restore.capture_technical_identity(config)
    concurrent = json.dumps({
        "enabled": {}, "priority": {}, "active_packages": {}, "identity_enabled": {},
    }).encode("utf-8")
    config.write_bytes(concurrent)
    payload = packages / "org.active/2.0.0/payload.bin"

    with pytest.raises(ValueError, match="snapshot_restore_state_changed"):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected,
            technical_config=config, expected_technical_after=expected_technical)

    assert config.read_bytes() == concurrent
    assert payload.read_bytes() == b"after-new-version"
    assert not journal.exists()


def test_active_restore_recovers_technical_temporary_after_crash(tmp_path, monkeypatch):
    config, original, photo, packages, journal, managed, expected, unmanaged, preserved = \
        _technical_restore_fixture(tmp_path, monkeypatch)
    config.write_text(json.dumps({
        "enabled": {}, "priority": {}, "active_packages": {}, "identity_enabled": {},
    }), encoding="utf-8")
    expected_technical = restore.capture_technical_identity(config)
    real_replace = restore.os.replace
    real_unlink = restore.os.unlink

    def crash_replace(*args, **kwargs):
        raise SimulatedCrash()

    def keep_technical_temporary(path, *args, **kwargs):
        if ".plugins-state.json." in Path(path).name:
            return None
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(restore.os, "replace", crash_replace)
    monkeypatch.setattr(restore.os, "unlink", keep_technical_temporary)
    with pytest.raises(SimulatedCrash):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected,
            technical_config=config, expected_technical_after=expected_technical)
    record = json.loads(journal.read_text())
    temporary = Path(record["technical_temporary"])
    assert temporary.is_file()
    assert record["state"] == "restoring"

    monkeypatch.setattr(restore.os, "replace", real_replace)
    monkeypatch.setattr(restore.os, "unlink", real_unlink)
    receipt = restore.recover_active_functional_restore(journal)
    assert receipt["state"] == "complete"
    assert not temporary.exists()
    assert config.read_bytes() == original
    _assert_active_restored(packages, unmanaged, preserved)


def test_active_restore_recreates_absent_technical_config(tmp_path, monkeypatch):
    config, original, photo, packages, journal, managed, expected, _, _ = \
        _technical_restore_fixture(tmp_path, monkeypatch)
    config.unlink()
    expected_technical = restore.capture_technical_identity(config)
    assert expected_technical == {"exists": False, "row": None}

    receipt = restore.begin_active_functional_restore(
        photo, packages, journal, managed_packages=managed, expected_after=expected,
        technical_config=config, expected_technical_after=expected_technical)

    assert receipt["state"] == "complete"
    assert config.read_bytes() == original



def _core_restore_fixture(tmp_path):
    store = tmp_path / "store"
    packages = tmp_path / "packages"
    releases = tmp_path / "releases"
    target = releases / "old-release"
    journal = tmp_path / "journal" / "restore.json"
    for path in (store, packages, target, journal.parent):
        path.mkdir(parents=True)
    _write_core(target, "1.0.0")
    runner = target / "runner"
    runner.write_text("#!/bin/sh\nprintf 'before-core'\n", encoding="utf-8")
    runner.chmod(0o755)
    app = target / "app"
    app.write_text(f"#!{runner}\n", encoding="utf-8")
    app.chmod(0o755)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(
        store, target, packages, active_packages=True,
        enabled_plugins=["fixture.org.active"], managed_packages=["org.active"], now=100)
    _write_core(target, "2.0.0")
    runner.write_text("#!/bin/sh\nprintf 'after-core'\n", encoding="utf-8")
    expected = core_restore.capture_core_identity(target)
    preserved = releases / "unrelated"
    preserved.write_bytes(b"preserve")
    return photo, target, journal, expected, preserved


def _core_smoke(target, expected_path):
    assert target == expected_path
    output = subprocess.check_output([str(target / "app")], text=True)
    assert output == "before-core"
    return {"core_ready": True, "desktop_ready": False}


def test_core_restore_recovers_original_absolute_runtime_and_is_idempotent(tmp_path):
    photo, target, journal, expected, preserved = _core_restore_fixture(tmp_path)
    receipt = core_restore.begin_core_restore(
        photo, target, journal, expected_after=expected, now=101,
        smoke=lambda path: _core_smoke(path, target))

    assert receipt["state"] == "complete"
    assert receipt["runtime"] == {
        "schema": 1, "snapshot": validate_snapshot(photo)["id"],
        "core_ready": True, "desktop_ready": False,
    }
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"
    assert (target / "VERSION").read_text() == "1.0.0\n"
    assert preserved.read_bytes() == b"preserve"
    assert not list(target.parent.glob(".core-restore-*"))
    assert not list(target.parent.glob(".core-retired-*"))
    assert not list(target.parent.glob(".restore-*"))
    before = journal.read_bytes()
    assert core_restore.recover_core_restore(journal) == receipt
    assert journal.read_bytes() == before


def test_core_restore_refuses_stale_after_and_identical_inode_substitution(tmp_path):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    original = target.with_name("original-after")
    target.rename(original)
    shutil.copytree(original, target)
    assert core_restore.capture_core_identity(target)["rows"] == expected["rows"]

    with pytest.raises(ValueError, match="snapshot_core_restore_state_changed"):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: {"core_ready": True})

    assert (target / "VERSION").read_text() == "2.0.0\n"
    assert (original / "VERSION").read_text() == "2.0.0\n"
    assert not journal.exists()


def test_core_restore_refuses_symlink_target_without_deletion(tmp_path):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    original = target.with_name("original-after")
    target.rename(original)
    target.symlink_to(original, target_is_directory=True)

    with pytest.raises(ValueError, match="snapshot_core_restore_state_changed"):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: {"core_ready": True})

    assert target.is_symlink()
    assert (original / "VERSION").read_text() == "2.0.0\n"
    assert not journal.exists()


def test_core_restore_recovers_owned_partial_copy(tmp_path, monkeypatch):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    original = core_restore._copy_tree

    def crash_copy(source, destination, rows, **kwargs):
        callback = kwargs["_after_create"]
        def after_create(created, info):
            callback(created, info)
            (created / "app").write_bytes(b"partial")
            raise SimulatedCrash()
        kwargs["_after_create"] = after_create
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(core_restore, "_copy_tree", crash_copy)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: _core_smoke(path, target))
    record = json.loads(journal.read_text())
    assert record["state"] == "publishing"
    assert Path(record["work"]).is_dir()
    assert (target / "VERSION").read_text() == "2.0.0\n"

    monkeypatch.setattr(core_restore, "_copy_tree", original)
    receipt = core_restore.recover_core_restore(
        journal, smoke=lambda path: _core_smoke(path, target))
    assert receipt["state"] == "complete"
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"


def test_core_restore_preserves_foreign_partial_stage(tmp_path, monkeypatch):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    original = core_restore._copy_tree

    def crash_copy(source, destination, rows, **kwargs):
        callback = kwargs["_after_create"]
        def after_create(created, info):
            callback(created, info)
            (created / "foreign").write_bytes(b"preserve")
            raise SimulatedCrash()
        kwargs["_after_create"] = after_create
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(core_restore, "_copy_tree", crash_copy)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: {"core_ready": True})
    record = json.loads(journal.read_text())
    foreign = Path(record["work"]) / "foreign"

    with pytest.raises(ValueError, match="snapshot_core_restore_stage_foreign"):
        core_restore.recover_core_restore(journal, smoke=lambda path: {"core_ready": True})
    assert foreign.read_bytes() == b"preserve"
    assert (target / "VERSION").read_text() == "2.0.0\n"


@pytest.mark.parametrize("crash_call", [1, 2, 3])
def test_core_restore_recovers_each_durable_rename_without_recopy(
        tmp_path, monkeypatch, crash_call):
    photo, target, journal, expected, preserved = _core_restore_fixture(tmp_path)
    original = core_restore._rename_noreplace
    calls = 0

    def crash_rename(*args):
        nonlocal calls
        calls += 1
        original(*args)
        if calls == crash_call:
            raise SimulatedCrash()

    monkeypatch.setattr(core_restore, "_rename_noreplace", crash_rename)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: _core_smoke(path, target))
    record = json.loads(journal.read_text())
    assert record["state"] == {1: "publishing", 2: "retiring", 3: "restoring"}[crash_call]

    monkeypatch.setattr(core_restore, "_rename_noreplace", original)
    def no_copy(*args, **kwargs):
        raise AssertionError("durable stage must not be copied again")
    monkeypatch.setattr(core_restore, "_copy_tree", no_copy)
    receipt = core_restore.recover_core_restore(
        journal, smoke=lambda path: _core_smoke(path, target))

    assert receipt["state"] == "complete"
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"
    assert preserved.read_bytes() == b"preserve"
    assert not Path(record["retired"]).exists()


def test_core_restore_smoke_failure_preserves_retired_after_and_locks_recovery(tmp_path):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    def failed_smoke(path):
        raise RuntimeError("untrusted output")

    with pytest.raises(ValueError, match="snapshot_core_restore_smoke_failed"):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101, smoke=failed_smoke)
    record = json.loads(journal.read_text())
    retired = Path(record["retired"])
    assert record["state"] == "verification_failed"
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"
    assert (retired / "VERSION").read_text() == "2.0.0\n"

    with pytest.raises(ValueError, match="snapshot_core_restore_verification_failed"):
        core_restore.recover_core_restore(journal, smoke=lambda path: {"core_ready": True})
    assert (retired / "VERSION").read_text() == "2.0.0\n"


def test_core_restore_detects_smoke_mutation_without_cleanup(tmp_path):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    def mutating_smoke(path):
        (path / "VERSION").write_text("mutated\n", encoding="utf-8")
        return {"core_ready": True}

    with pytest.raises(ValueError, match="snapshot_core_restore_smoke_failed"):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101, smoke=mutating_smoke)
    record = json.loads(journal.read_text())
    assert record["state"] == "verification_failed"
    assert (target / "VERSION").read_text() == "mutated\n"
    assert (Path(record["retired"]) / "VERSION").read_text() == "2.0.0\n"


def test_core_restore_refuses_retired_substitution_after_crash(tmp_path, monkeypatch):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    original = core_restore._rename_noreplace
    calls = 0
    def crash_second(*args):
        nonlocal calls
        calls += 1
        original(*args)
        if calls == 2:
            raise SimulatedCrash()
    monkeypatch.setattr(core_restore, "_rename_noreplace", crash_second)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: {"core_ready": True})
    monkeypatch.setattr(core_restore, "_rename_noreplace", original)
    record = json.loads(journal.read_text())
    retired = Path(record["retired"])
    foreign = tmp_path / "foreign-after"
    retired.rename(foreign)
    retired.symlink_to(foreign, target_is_directory=True)

    with pytest.raises(ValueError, match="snapshot_core_restore_state_changed"):
        core_restore.recover_core_restore(journal, smoke=lambda path: {"core_ready": True})
    assert retired.is_symlink()
    assert (foreign / "VERSION").read_text() == "2.0.0\n"


def test_core_restore_expiration_is_exact_but_active_recovery_is_protected(
        tmp_path, monkeypatch):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    with pytest.raises(ValueError, match="snapshot_core_restore_expired"):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=86500,
            smoke=lambda path: {"core_ready": True})
    assert not journal.exists()

    original = core_restore._rename_noreplace
    calls = 0
    def crash_second(*args):
        nonlocal calls
        calls += 1
        original(*args)
        if calls == 2:
            raise SimulatedCrash()
    monkeypatch.setattr(core_restore, "_rename_noreplace", crash_second)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: _core_smoke(path, target))
    monkeypatch.setattr(core_restore, "_rename_noreplace", original)
    receipt = core_restore.recover_core_restore(
        journal, smoke=lambda path: _core_smoke(path, target))
    assert receipt["state"] == "complete"



def _crash_core_restore_process(photo, target, journal, crash_call):
    script = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[4])
import cifereca.updater_snapshot_core_restore as core_restore
photo, target, journal = map(Path, sys.argv[1:4])
crash_call = int(sys.argv[5])
expected = core_restore.capture_core_identity(target)
original = core_restore._rename_noreplace
calls = 0
def crash_rename(*args):
    global calls
    calls += 1
    original(*args)
    if calls == crash_call:
        os._exit(40 + crash_call)
core_restore._rename_noreplace = crash_rename
core_restore.begin_core_restore(
    photo, target, journal, expected_after=expected, now=101,
    smoke=lambda path: {"core_ready": True})
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(photo), str(target), str(journal),
         str(Path(__file__).resolve().parents[1] / "src"), str(crash_call)],
        text=True, capture_output=True, check=False, timeout=30)
    assert completed.returncode == 40 + crash_call, completed.stderr
    return json.loads(journal.read_text(encoding="utf-8"))


@pytest.mark.parametrize("crash_call", [1, 2, 3])
def test_core_restore_recovers_real_process_crash_at_each_rename(
        tmp_path, crash_call):
    photo, target, journal, _, preserved = _core_restore_fixture(tmp_path)
    record = _crash_core_restore_process(photo, target, journal, crash_call)
    assert record["state"] == {1: "publishing", 2: "retiring", 3: "restoring"}[crash_call]

    receipt = core_restore.recover_core_restore(
        journal, smoke=lambda path: _core_smoke(path, target))
    assert receipt["state"] == "complete"
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"
    assert preserved.read_bytes() == b"preserve"
    assert not Path(record["retired"]).exists()


def test_core_restore_recovers_real_process_crash_during_copy(tmp_path):
    photo, target, journal, _, _ = _core_restore_fixture(tmp_path)
    script = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[4])
import cifereca.updater_snapshot as snapshot
import cifereca.updater_snapshot_core_restore as core_restore
photo, target, journal = map(Path, sys.argv[1:4])
expected = core_restore.capture_core_identity(target)
original = snapshot._copy_file
def copy_and_exit(*args):
    original(*args)
    os._exit(49)
snapshot._copy_file = copy_and_exit
core_restore.begin_core_restore(
    photo, target, journal, expected_after=expected, now=101,
    smoke=lambda path: {"core_ready": True})
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(photo), str(target), str(journal),
         str(Path(__file__).resolve().parents[1] / "src")],
        text=True, capture_output=True, check=False, timeout=30)
    assert completed.returncode == 49, completed.stderr
    record = json.loads(journal.read_text(encoding="utf-8"))
    assert record["state"] == "publishing"
    assert Path(record["work"]).is_dir()
    assert (target / "VERSION").read_text() == "2.0.0\n"

    receipt = core_restore.recover_core_restore(
        journal, smoke=lambda path: _core_smoke(path, target))
    assert receipt["state"] == "complete"
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"



def test_core_restore_invalid_journal_state_is_refused_without_mutation(tmp_path):
    photo, target, journal, _, _ = _core_restore_fixture(tmp_path)
    record = _crash_core_restore_process(photo, target, journal, 2)
    record["state"] = []
    journal.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError, match="snapshot_core_restore_journal_invalid"):
        core_restore.recover_core_restore(journal, smoke=lambda path: {"core_ready": True})
    assert not target.exists()
    assert (Path(record["retired"]) / "VERSION").read_text() == "2.0.0\n"


def test_core_restore_complete_recovery_refuses_modified_retired_tree(tmp_path, monkeypatch):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    original = core_restore._cleanup_retired
    def crash_cleanup(record, python):
        raise SimulatedCrash()
    monkeypatch.setattr(core_restore, "_cleanup_retired", crash_cleanup)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=expected, now=101,
            smoke=lambda path: _core_smoke(path, target))
    record = json.loads(journal.read_text(encoding="utf-8"))
    assert record["state"] == "complete"
    retired = Path(record["retired"])
    foreign = retired / "foreign"
    foreign.write_bytes(b"preserve")
    monkeypatch.setattr(core_restore, "_cleanup_retired", original)

    with pytest.raises(ValueError, match="snapshot_core_restore_stage_changed"):
        core_restore.recover_core_restore(journal)
    assert foreign.read_bytes() == b"preserve"
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"



def test_core_restore_real_venv_runs_at_original_path(tmp_path):
    store = tmp_path / "store"
    core = tmp_path / "core"
    packages = tmp_path / "packages"
    for path in (store, core, packages):
        path.mkdir()
    _write_core(core)
    python = Path(sys._base_executable)
    environment = core / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=True,
                    system_site_packages=True).create(environment)
    command = environment / "bin/check"
    command.write_text(f"#!{environment / 'bin/python'}\nprint('before-venv')\n", encoding="utf-8")
    command.chmod(0o755)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    photo = create_snapshot(
        store, core, packages, python=python, active_packages=True,
        enabled_plugins=["fixture.org.active"], managed_packages=["org.active"], now=100)
    command.write_text(f"#!{environment / 'bin/python'}\nprint('after-venv')\n", encoding="utf-8")
    expected = core_restore.capture_core_identity(core, python=python)
    journal = tmp_path / "journal.json"

    def smoke(restored):
        assert restored == core
        assert subprocess.check_output([str(command)], text=True).strip() == "before-venv"
        return {"core_ready": True}

    receipt = core_restore.begin_core_restore(
        photo, core, journal, expected_after=expected, python=python, now=101, smoke=smoke)
    assert receipt["state"] == "complete"
    assert subprocess.check_output([str(command)], text=True).strip() == "before-venv"



def test_core_restore_recreates_deleted_release_from_independent_photo(tmp_path):
    photo, target, journal, _, preserved = _core_restore_fixture(tmp_path)
    shutil.rmtree(target)

    receipt = core_restore.begin_core_restore(
        photo, target, journal, expected_after=None, now=101,
        smoke=lambda path: _core_smoke(path, target))

    assert receipt["state"] == "complete"
    assert receipt["schema"] == 2
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"
    assert preserved.read_bytes() == b"preserve"
    record = json.loads(journal.read_text(encoding="utf-8"))
    assert record["after"] is None
    assert not Path(record["retired"]).exists()
    assert core_restore.recover_core_restore(journal) == receipt


def test_core_restore_absent_after_refuses_concurrent_target_creation(tmp_path):
    photo, target, journal, _, _ = _core_restore_fixture(tmp_path)
    shutil.rmtree(target)
    target.mkdir()
    preserved = target / "concurrent"
    preserved.write_bytes(b"preserve")

    with pytest.raises(ValueError, match="snapshot_core_restore_state_changed"):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=None, now=101,
            smoke=lambda path: {"core_ready": True})
    assert preserved.read_bytes() == b"preserve"
    assert not journal.exists()


def test_core_restore_absent_after_recovers_publication_crash_without_recopy(
        tmp_path, monkeypatch):
    photo, target, journal, _, _ = _core_restore_fixture(tmp_path)
    shutil.rmtree(target)
    original = core_restore._rename_noreplace
    calls = 0
    def crash_second(*args):
        nonlocal calls
        calls += 1
        original(*args)
        if calls == 2:
            raise SimulatedCrash()
    monkeypatch.setattr(core_restore, "_rename_noreplace", crash_second)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=None, now=101,
            smoke=lambda path: _core_smoke(path, target))
    record = json.loads(journal.read_text(encoding="utf-8"))
    assert record["state"] == "restoring"
    assert record["after"] is None
    assert subprocess.check_output([str(target / "app")], text=True) == "before-core"

    monkeypatch.setattr(core_restore, "_rename_noreplace", original)
    def no_copy(*args, **kwargs):
        raise AssertionError("durable publication must not be copied again")
    monkeypatch.setattr(core_restore, "_copy_tree", no_copy)
    receipt = core_restore.recover_core_restore(
        journal, smoke=lambda path: _core_smoke(path, target))
    assert receipt["state"] == "complete"


def test_core_restore_absent_recovery_preserves_concurrent_target(tmp_path, monkeypatch):
    photo, target, journal, _, _ = _core_restore_fixture(tmp_path)
    shutil.rmtree(target)
    original = core_restore._rename_noreplace
    def crash_first(*args):
        original(*args)
        raise SimulatedCrash()
    monkeypatch.setattr(core_restore, "_rename_noreplace", crash_first)
    with pytest.raises(SimulatedCrash):
        core_restore.begin_core_restore(
            photo, target, journal, expected_after=None, now=101,
            smoke=lambda path: {"core_ready": True})
    monkeypatch.setattr(core_restore, "_rename_noreplace", original)
    target.mkdir()
    preserved = target / "concurrent"
    preserved.write_bytes(b"preserve")

    with pytest.raises(ValueError, match="snapshot_core_restore_state_changed"):
        core_restore.recover_core_restore(journal, smoke=lambda path: {"core_ready": True})
    assert preserved.read_bytes() == b"preserve"



def test_technical_config_absence_is_autonomous_and_exact(tmp_path, monkeypatch):
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    config = config_home / "cifereca/plugins-state.json"
    photo, packages, journal, managed, expected, unmanaged, preserved = _active_restore_fixture(
        tmp_path, monkeypatch, technical_config=config)
    manifest = validate_snapshot(photo)
    assert manifest["technical_config"] == {"exists": False}
    assert set(manifest["trees"]) == {"core", "plugins"}

    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"enabled": {"fixture.org.active": False}}), encoding="utf-8")
    other = config.parent / "other.json"
    other.write_bytes(b"preserve")
    expected_technical = restore.capture_technical_identity(config)
    receipt = restore.begin_active_functional_restore(
        photo, packages, journal, managed_packages=managed, expected_after=expected,
        technical_config=config, expected_technical_after=expected_technical)

    assert receipt["state"] == "complete"
    assert not config.exists()
    assert other.read_bytes() == b"preserve"
    assert not list(config.parent.glob(".plugins-state.json.*.tmp"))
    _assert_active_restored(packages, unmanaged, preserved)
    assert restore.recover_active_functional_restore(journal) == receipt


def test_technical_config_absence_recovers_atomic_remove_after_crash(tmp_path, monkeypatch):
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    config = config_home / "cifereca/plugins-state.json"
    photo, packages, journal, managed, expected, unmanaged, preserved = _active_restore_fixture(
        tmp_path, monkeypatch, technical_config=config)
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"enabled": {}}), encoding="utf-8")
    other = config.parent / "other.json"
    other.write_bytes(b"preserve")
    expected_technical = restore.capture_technical_identity(config)
    original = restore._rename_noreplace

    def crash_remove(directory, staged, target, code):
        original(directory, staged, target, code)
        if staged == "plugins-state.json":
            raise SimulatedCrash()

    monkeypatch.setattr(restore, "_rename_noreplace", crash_remove)
    with pytest.raises(SimulatedCrash):
        restore.begin_active_functional_restore(
            photo, packages, journal, managed_packages=managed, expected_after=expected,
            technical_config=config, expected_technical_after=expected_technical)
    record = json.loads(journal.read_text(encoding="utf-8"))
    temporary = Path(record["technical_temporary"])
    assert record["state"] == "restoring"
    assert not config.exists()
    assert temporary.is_file()

    monkeypatch.setattr(restore, "_rename_noreplace", original)
    receipt = restore.recover_active_functional_restore(journal)
    assert receipt["state"] == "complete"
    assert not config.exists()
    assert not temporary.exists()
    assert other.read_bytes() == b"preserve"
    _assert_active_restored(packages, unmanaged, preserved)


def test_technical_config_absent_source_mutation_is_refused(package_trees, tmp_path, monkeypatch):
    store, core, packages = package_trees
    config = tmp_path / "config/cifereca/plugins-state.json"
    original = snapshot._copy_tree

    def appear_before_copy(source, destination, rows, **kwargs):
        if Path(source) == core:
            config.parent.mkdir(parents=True)
            config.write_text("{}", encoding="utf-8")
        return original(source, destination, rows, **kwargs)

    monkeypatch.setattr(snapshot, "_copy_tree", appear_before_copy)
    with pytest.raises(ValueError, match="snapshot_source_changed"):
        create_snapshot(store, core, packages, technical_config=config)
    assert list(store.iterdir()) == []


def test_technical_config_absent_manifest_state_is_bound_to_tree(package_trees, tmp_path):
    store, core, packages = package_trees
    config = tmp_path / "config/cifereca/plugins-state.json"
    photo = create_snapshot(store, core, packages, technical_config=config)
    path = photo / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["technical_config"] = {"exists": True}
    path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="snapshot_manifest_invalid"):
        validate_snapshot(photo)


def test_runtime_smoke_reads_live_technical_file_without_inventorying_config_dir(
        package_trees, tmp_path):
    store, core, packages = package_trees
    _write_core(core)
    _write_package(packages, "org.active", {"1.0.0": b"current"}, active="1.0.0")
    config = _write_technical_config(tmp_path / "config")
    other = config.parent / "other.json"
    other.write_bytes(b"preserve")
    photo = create_snapshot(
        store, core, packages, active_packages=True,
        enabled_plugins=["fixture.org.active"], managed_packages=["org.active"],
        technical_config=config)
    destination = tmp_path / "restored"
    materialize_snapshot(photo, destination)

    def smoke(*_):
        assert other.read_bytes() == b"preserve"
        return {"core_ready": True, "plugins_ready": True}

    evidence = smoke_restored_snapshot(
        photo, destination / "core", destination / "plugins",
        technical_file=config, smoke=smoke)
    assert evidence["core_ready"] is True
    assert other.read_bytes() == b"preserve"


def test_core_restore_defers_retired_cleanup_until_explicit_finalization(tmp_path):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    receipt = core_restore.begin_core_restore(
        photo, target, journal, expected_after=expected, now=101,
        smoke=lambda path: _core_smoke(path, target), defer_cleanup=True)
    record = json.loads(journal.read_text(encoding="utf-8"))
    retired = Path(record["retired"])
    assert receipt["cleanup_deferred"] is True
    assert (retired / "VERSION").read_text() == "2.0.0\n"
    assert core_restore.recover_core_restore(journal) == receipt
    assert retired.is_dir()

    finalized = core_restore.finalize_core_restore_cleanup(journal)
    assert "cleanup_deferred" not in finalized
    assert not retired.exists()
    assert core_restore.recover_core_restore(journal) == finalized


def test_core_restore_deferred_cleanup_recovers_after_cleanup_crash(tmp_path, monkeypatch):
    photo, target, journal, expected, _ = _core_restore_fixture(tmp_path)
    receipt = core_restore.begin_core_restore(
        photo, target, journal, expected_after=expected, now=101,
        smoke=lambda path: _core_smoke(path, target), defer_cleanup=True)
    record = json.loads(journal.read_text(encoding="utf-8"))
    retired = Path(record["retired"])
    original = core_restore._cleanup_retired

    def crash_after_cleanup(value, python):
        original(value, python)
        raise SimulatedCrash()

    monkeypatch.setattr(core_restore, "_cleanup_retired", crash_after_cleanup)
    with pytest.raises(SimulatedCrash):
        core_restore.finalize_core_restore_cleanup(journal)
    assert not retired.exists()
    assert json.loads(journal.read_text(encoding="utf-8"))["cleanup_deferred"] is True

    monkeypatch.setattr(core_restore, "_cleanup_retired", original)
    finalized = core_restore.finalize_core_restore_cleanup(journal)
    assert finalized["state"] == "complete"
    assert "cleanup_deferred" not in finalized



def test_technical_config_absent_parent_symlink_is_refused(package_trees, tmp_path):
    store, core, packages = package_trees
    external = tmp_path / "external"
    external.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(external, target_is_directory=True)
    config = linked / "cifereca/plugins-state.json"

    with pytest.raises(ValueError):
        create_snapshot(store, core, packages, technical_config=config)
    assert list(store.iterdir()) == []
    assert list(external.iterdir()) == []



def _autonomous_fixture(tmp_path, monkeypatch, *, delete_old=False, absent_technical=False,
                        present_after=True, prepared=False):
    from cifereca import updater
    root = tmp_path / "runtime"
    old = root / "releases/1.0.0-old"
    older = root / "releases/0.9.0-older"
    new = root / "releases/2.0.0-new"
    for path in (old, older, new):
        path.mkdir(parents=True)
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write_core(old, "1.0.0")
    runner = old / "runner"
    runner.write_text("#!/bin/sh\nprintf 'before-core'\n", encoding="utf-8")
    runner.chmod(0o755)
    app = old / "app"
    app.write_text(f"#!{runner}\n", encoding="utf-8")
    app.chmod(0o755)
    _write_core(new, "2.0.0")
    packages = updater._plugin_packages_root()
    packages.mkdir(parents=True)
    _write_package(packages, "org.active", {"1.0.0": b"before"}, active="1.0.0")
    _write_package(packages, "org.unmanaged", {"9.0.0": b"unmanaged"},
                   active=None, previous="9.0.0")
    technical = updater.config_dir(create=False) / "plugins-state.json"
    if not absent_technical:
        _write_technical_config(technical.parent)
    original_technical = technical.read_bytes() if technical.exists() else None
    updater._replace_symlink(root / "current", old)
    updater._replace_symlink(root / "previous", older)
    managed = ["org.active", "org.absent"]
    journal, _ = autonomous.prepare_autonomous_transaction(
        root, old, new, managed_packages=managed,
        enabled_plugins=["fixture.org.active"], technical_config=technical, now=100)
    if prepared:
        return {
            "root": root, "old": old, "older": older, "new": new, "packages": packages,
            "technical": technical, "original_technical": original_technical,
            "journal": journal, "managed": managed,
        }
    autonomous.mark_autonomous_applying(journal)

    updater._replace_symlink(root / "previous", old)
    updater._replace_symlink(root / "current", new)
    _write_package(packages, "org.active", {"2.0.0": b"after"},
                   active="2.0.0", previous="1.0.0")
    _write_package(packages, "org.absent", {"3.0.0": b"absent-after"}, active="3.0.0")
    technical.parent.mkdir(parents=True, exist_ok=True)
    if present_after:
        technical.write_text(json.dumps({
            "enabled": {"fixture.org.active": False}, "priority": {},
            "active_packages": {}, "identity_enabled": {},
        }), encoding="utf-8")
    elif technical.exists():
        technical.unlink()
    other = technical.parent / "other.json"
    other.write_bytes(b"preserve")
    if delete_old:
        shutil.rmtree(old)
    autonomous.complete_autonomous_transaction(journal)
    return {
        "root": root, "old": old, "older": older, "new": new, "packages": packages,
        "technical": technical, "original_technical": original_technical, "other": other,
        "journal": journal, "managed": managed,
    }


def _autonomous_smoke(fixture):
    def smoke(core, packages):
        assert core == fixture["old"]
        assert packages == fixture["packages"]
        assert subprocess.check_output([str(core / "app")], text=True) == "before-core"
        return {"core_ready": True, "plugins_ready": True, "desktop_ready": False}
    return smoke


def _autonomous_launchers(fixture, calls):
    def write(root, current, previous):
        calls.append((root, current, previous))
        launcher = root.parent / "bin/launcher"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text(str(current), encoding="utf-8")
    return write


def _assert_autonomous_restored(fixture, calls):
    from cifereca import updater
    assert updater._symlink_target(fixture["root"] / "current") == fixture["old"]
    assert updater._symlink_target(fixture["root"] / "previous") == fixture["older"]
    assert subprocess.check_output([str(fixture["old"] / "app")], text=True) == "before-core"
    active = fixture["packages"] / "org.active"
    assert (active / "1.0.0/payload.bin").read_bytes() == b"before"
    assert not (active / "2.0.0").exists()
    assert not (fixture["packages"] / "org.absent").exists()
    assert (fixture["packages"] / "org.unmanaged/9.0.0/payload.bin").read_bytes() == b"unmanaged"
    technical = fixture["technical"]
    if fixture["original_technical"] is None:
        assert not technical.exists()
    else:
        assert technical.read_bytes() == fixture["original_technical"]
    assert fixture["other"].read_bytes() == b"preserve"
    assert calls[-1] == (fixture["root"], fixture["old"], fixture["older"])
    assert (fixture["root"].parent / "bin/launcher").read_text() == str(fixture["old"])


def test_autonomous_transaction_rolls_back_combined_verify_state(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    calls = []
    receipt = autonomous.rollback_autonomous_transaction(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))

    assert receipt["state"] == "rolled_back"
    assert receipt["runtime"]["core_ready"] is True
    assert receipt["runtime"]["plugins_ready"] is True
    _assert_autonomous_restored(fixture, calls)
    assert not (fixture["journal"].parent / "core.json").exists()
    before = fixture["journal"].read_bytes()
    assert autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls)) == receipt
    assert fixture["journal"].read_bytes() == before


def test_autonomous_transaction_recreates_deleted_core_and_preserves_unmanaged(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch, delete_old=True,
                                  absent_technical=True)
    calls = []
    receipt = autonomous.rollback_autonomous_transaction(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))

    assert receipt["state"] == "rolled_back"
    _assert_autonomous_restored(fixture, calls)
    core_journal = fixture["journal"].parent / "core.json"
    record = json.loads(core_journal.read_text(encoding="utf-8"))
    assert record["after"] is None
    assert "cleanup_deferred" not in record
    assert not Path(record["retired"]).exists()
    assert autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls)) == receipt


@pytest.mark.parametrize("kind", ["managed", "unmanaged", "technical", "core", "links"])
def test_autonomous_transaction_refuses_any_post_update_drift_before_mutation(
        tmp_path, monkeypatch, kind):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    if kind == "managed":
        (fixture["packages"] / "org.active/2.0.0/payload.bin").write_bytes(b"drift")
    elif kind == "unmanaged":
        (fixture["packages"] / "org.unmanaged/9.0.0/payload.bin").write_bytes(b"drift")
    elif kind == "technical":
        fixture["technical"].write_text("{}", encoding="utf-8")
    elif kind == "core":
        (fixture["old"] / "VERSION").write_text("drift\n", encoding="utf-8")
    else:
        from cifereca import updater
        updater._replace_symlink(fixture["root"] / "current", fixture["older"])

    with pytest.raises(ValueError, match="snapshot_transaction_state_changed"):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "applied"
    from cifereca import updater
    if kind != "links":
        assert updater._symlink_target(fixture["root"] / "current") == fixture["new"]
    assert not (fixture["journal"].parent / "packages.json").exists()


def test_autonomous_transaction_expiration_is_exact(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="snapshot_transaction_expired"):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=86500, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "applied"
    assert (fixture["packages"] / "org.active/2.0.0/payload.bin").read_bytes() == b"after"


def test_autonomous_transaction_recovers_completed_package_child(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    original = autonomous._restore_packages
    def crash_after_packages(journal, record, python):
        original(journal, record, python)
        raise SimulatedCrash()
    monkeypatch.setattr(autonomous, "_restore_packages", crash_after_packages)
    with pytest.raises(SimulatedCrash):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "packages_restoring"
    assert (fixture["journal"].parent / "packages.json").is_file()

    monkeypatch.setattr(autonomous, "_restore_packages", original)
    calls = []
    receipt = autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "rolled_back"
    _assert_autonomous_restored(fixture, calls)


def test_autonomous_transaction_recovers_restored_links_and_repeats_launcher_writer(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    original = autonomous._restore_links
    def crash_after_links(journal, record, writer):
        original(journal, record, writer)
        raise SimulatedCrash()
    monkeypatch.setattr(autonomous, "_restore_links", crash_after_links)
    calls = []
    with pytest.raises(SimulatedCrash):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, calls))
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "links_restoring"
    assert len(calls) == 1

    monkeypatch.setattr(autonomous, "_restore_links", original)
    receipt = autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "rolled_back"
    assert len(calls) == 2
    _assert_autonomous_restored(fixture, calls)


def test_autonomous_transaction_smoke_failure_locks_without_touching_unmanaged(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    def failed_smoke(*_):
        raise RuntimeError("untrusted")
    with pytest.raises(ValueError, match="snapshot_transaction_smoke_failed"):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=failed_smoke,
            write_launchers=_autonomous_launchers(fixture, []))
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "restoration_incomplete"
    assert (fixture["packages"] / "org.unmanaged/9.0.0/payload.bin").read_bytes() == b"unmanaged"
    assert fixture["other"].read_bytes() == b"preserve"
    with pytest.raises(ValueError, match="snapshot_transaction_restoration_incomplete"):
        autonomous.recover_autonomous_transaction(
            fixture["journal"], smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))


def test_autonomous_transaction_marks_failed_update_restoration(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    record["state"] = "applying"
    record.pop("core_after")
    record.pop("core_mode")
    record.pop("packages_after")
    record.pop("unmanaged_after")
    record.pop("technical_after")
    record.pop("links_after")
    fixture["journal"].write_text(json.dumps(record), encoding="utf-8")
    autonomous.complete_autonomous_transaction(fixture["journal"], update_failed=True, now=101)
    calls = []
    receipt = autonomous.rollback_autonomous_transaction(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "update_failed_restored"
    _assert_autonomous_restored(fixture, calls)



def test_autonomous_recovery_preserves_active_operation_before_core_child_exists(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch, delete_old=True)
    original = autonomous._restore_core
    def crash_before_core(journal, record, python):
        raise SimulatedCrash()
    monkeypatch.setattr(autonomous, "_restore_core", crash_before_core)
    with pytest.raises(SimulatedCrash):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert not (fixture["journal"].parent / "core.json").exists()
    monkeypatch.setattr(autonomous, "_restore_core", original)
    original_begin = core_restore.begin_core_restore
    def checked_begin(*args, **kwargs):
        assert kwargs["now"] == 101
        return original_begin(*args, **kwargs)
    monkeypatch.setattr(core_restore, "begin_core_restore", checked_begin)
    calls = []
    receipt = autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "rolled_back"
    _assert_autonomous_restored(fixture, calls)


def test_autonomous_recovery_preserves_unjournaled_link_temporary(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    original = autonomous._write
    def crash_temporary(journal, record, **kwargs):
        if "link_temporary" in record:
            raise SimulatedCrash()
        return original(journal, record, **kwargs)
    monkeypatch.setattr(autonomous, "_write", crash_temporary)
    with pytest.raises(SimulatedCrash):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    temporary = fixture["root"] / f".current.{record['id']}.tmp"
    assert temporary.is_symlink()
    monkeypatch.setattr(autonomous, "_write", original)

    with pytest.raises(ValueError, match="snapshot_transaction_temporary_invalid"):
        autonomous.recover_autonomous_transaction(
            fixture["journal"], smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert temporary.is_symlink()
    from cifereca import updater
    assert updater._symlink_target(fixture["root"] / "current") == fixture["new"]


def test_autonomous_transaction_refuses_unsafe_absent_technical_parent(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch, present_after=False)
    config_parent = fixture["technical"].parent
    original = tmp_path / "original-config"
    config_parent.rename(original)
    config_parent.symlink_to(original, target_is_directory=True)

    with pytest.raises(ValueError):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert config_parent.is_symlink()
    assert (fixture["packages"] / "org.active/2.0.0/payload.bin").read_bytes() == b"after"
    assert not (fixture["journal"].parent / "packages.json").exists()


@pytest.mark.parametrize("point", ["packages", "links"])
def test_autonomous_transaction_recovers_real_process_crash_at_parent_boundaries(
        tmp_path, monkeypatch, point):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    script = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[2])
import cifereca.updater_autonomous_transaction as autonomous
point = sys.argv[3]
name = "_restore_" + point
original = getattr(autonomous, name)
code = 61 if point == "packages" else 62
def crash(*args):
    original(*args)
    os._exit(code)
setattr(autonomous, name, crash)
autonomous.rollback_autonomous_transaction(
    Path(sys.argv[1]), now=101,
    smoke=lambda *_: {"core_ready": True, "plugins_ready": True},
    write_launchers=lambda *_: None)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(fixture["journal"]),
         str(Path(__file__).resolve().parents[1] / "src"), point],
        text=True, capture_output=True, check=False, timeout=45)
    assert completed.returncode == (61 if point == "packages" else 62), completed.stderr
    expected_state = "packages_restoring" if point == "packages" else "links_restoring"
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == expected_state

    calls = []
    receipt = autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "rolled_back"
    _assert_autonomous_restored(fixture, calls)



class _AutonomousRuntime:
    python = None

    def __init__(self, old, packages):
        self.old = old
        self.packages = packages
        self.launcher_calls = []

    def enabled_plugins(self):
        return ["fixture.org.active"]

    def smoke(self, core, packages):
        from cifereca import updater
        assert core == self.old
        assert packages == self.packages
        assert subprocess.check_output([str(core / "app")], text=True) == "before-core"
        assert (packages / "org.active/1.0.0/payload.bin").read_bytes() == b"before"
        return {"core_ready": True, "plugins_ready": True, "desktop_ready": False}

    def write_launchers(self, root, current, previous):
        from cifereca import updater
        self.launcher_calls.append((root, current, previous))
        return updater._write_launchers(root)


def _installer_fixture(tmp_path, monkeypatch, *, delete_old=False, fail_plugins=False):
    from cifereca import updater
    root = tmp_path / "runtime"
    old = root / "releases/1.0.0-old"
    older = root / "releases/0.9.0-older"
    old.mkdir(parents=True)
    older.mkdir(parents=True)
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write_core(old, "1.0.0")
    runner = old / "runner"
    runner.write_text("#!/bin/sh\nprintf 'before-core'\n", encoding="utf-8")
    runner.chmod(0o755)
    app = old / "app"
    app.write_text(f"#!{runner}\n", encoding="utf-8")
    app.chmod(0o755)

    def fake_venv(release, python):
        bindir = release / ".venv/bin"
        bindir.mkdir(parents=True, exist_ok=True)
        for name in (*updater.PUBLIC_COMMANDS, updater.DEV_COMMAND):
            path = bindir / name
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(0o755)
        (bindir / "python").write_text("", encoding="utf-8")
        return release / ".venv"

    fake_venv(old, sys.executable)
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: sys.executable)
    monkeypatch.setattr(updater, "_create_venv", fake_venv)
    monkeypatch.setattr(updater, "_smoke", lambda release: {"core_ready": True})
    monkeypatch.setattr(updater, "_build_release_plugin_snapshot",
                        lambda release, destination: destination / "snapshot.zip")
    monkeypatch.setattr(updater, "_snapshot_package_ids",
                        lambda snapshot: ["org.active", "org.absent"])
    packages = updater._plugin_packages_root()
    packages.mkdir(parents=True)
    _write_package(packages, "org.active", {"1.0.0": b"before"}, active="1.0.0")
    _write_package(packages, "org.unmanaged", {"9.0.0": b"unmanaged"},
                   active=None, previous="9.0.0")
    technical = updater.config_dir(create=False) / "plugins-state.json"
    _write_technical_config(technical.parent)
    original_technical = technical.read_bytes()
    other = technical.parent / "other.json"
    other.write_bytes(b"preserve")
    updater._replace_symlink(root / "current", old)
    updater._replace_symlink(root / "previous", older)
    source = tmp_path / "source"
    source.mkdir()
    _write_core(source, "2.0.0")

    def apply_plugins(release, snapshot):
        _write_package(packages, "org.active", {"2.0.0": b"after"},
                       active="2.0.0", previous="1.0.0")
        _write_package(packages, "org.absent", {"3.0.0": b"after-absent"}, active="3.0.0")
        technical.write_text(json.dumps({
            "enabled": {"fixture.org.active": False}, "priority": {},
            "active_packages": {}, "identity_enabled": {},
        }), encoding="utf-8")
        if delete_old:
            shutil.rmtree(old)
        if fail_plugins:
            raise updater.UpdateError("fixture plugin failure")
        return {"ok": True}

    monkeypatch.setattr(updater, "_apply_release_plugin_snapshot", apply_plugins)
    autonomous_installer.enable_autonomous_fixture(root)
    runtime = _AutonomousRuntime(old, packages)
    result = updater.install_source(
        source, _autonomous_authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
        _autonomous_runtime=runtime)
    return {
        "root": root, "old": old, "older": older, "new": Path(result["current"]),
        "packages": packages, "technical": technical, "original_technical": original_technical,
        "other": other, "source": source, "runtime": runtime, "result": result,
        "journal": Path(result["transaction"]),
    }


def _assert_installer_restored(fixture):
    from cifereca import updater
    assert updater._symlink_target(fixture["root"] / "current") == fixture["old"]
    assert updater._symlink_target(fixture["root"] / "previous") == fixture["older"]
    assert subprocess.check_output([str(fixture["old"] / "app")], text=True) == "before-core"
    assert (fixture["packages"] / "org.active/1.0.0/payload.bin").read_bytes() == b"before"
    assert not (fixture["packages"] / "org.active/2.0.0").exists()
    assert not (fixture["packages"] / "org.absent").exists()
    assert (fixture["packages"] / "org.unmanaged/9.0.0/payload.bin").read_bytes() == b"unmanaged"
    assert fixture["technical"].read_bytes() == fixture["original_technical"]
    assert fixture["other"].read_bytes() == b"preserve"


def test_install_source_and_rollback_use_only_marked_autonomous_authority(tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _installer_fixture(tmp_path, monkeypatch)
    assert fixture["result"]["authority"] == "autonomous-snapshot/1"
    assert fixture["result"]["cleanup"]["removed"] == 0
    assert fixture["result"]["cleanup"]["deferred"] == 0
    assert updater._symlink_target(fixture["root"] / "current") == fixture["new"]
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "applied"

    result = updater.rollback(
        _autonomous_authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
        _autonomous_runtime=fixture["runtime"])
    assert result["ok"] is True
    assert result["rollback"]["state"] == "rolled_back"
    assert result["snapshot"] == fixture["result"]["snapshot"]
    _assert_installer_restored(fixture)


def test_install_source_rollback_recreates_core_deleted_during_update(tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _installer_fixture(tmp_path, monkeypatch, delete_old=True)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    assert record["core_mode"] == "restore_absent"
    assert not fixture["old"].exists()

    result = updater.rollback(
        _autonomous_authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
        _autonomous_runtime=fixture["runtime"])
    assert result["rollback"]["state"] == "rolled_back"
    _assert_installer_restored(fixture)


def test_install_source_plugin_failure_automatically_restores_autonomous_photo(
        tmp_path, monkeypatch):
    from cifereca import updater
    with pytest.raises(updater.UpdateError, match="fixture plugin failure"):
        _installer_fixture(tmp_path, monkeypatch, fail_plugins=True)
    root = tmp_path / "runtime"
    old = root / "releases/1.0.0-old"
    journals = list((root / "autonomous-transactions").glob("*/transaction.json"))
    assert len(journals) == 1
    record = json.loads(journals[0].read_text(encoding="utf-8"))
    assert record["state"] == "update_failed_restored"
    assert updater._symlink_target(root / "current") == old
    packages = updater._plugin_packages_root()
    assert (packages / "org.active/1.0.0/payload.bin").read_bytes() == b"before"
    assert not (packages / "org.active/2.0.0").exists()
    assert not (packages / "org.absent").exists()
    technical = updater.config_dir(create=False) / "plugins-state.json"
    assert json.loads(technical.read_text(encoding="utf-8"))["enabled"]["fixture.org.active"] is True


def test_autonomous_authority_requires_marker_and_explicit_runtime(tmp_path, monkeypatch):
    from cifereca import updater
    root = tmp_path / "runtime"
    old = root / "releases/1.0.0-old"
    old.mkdir(parents=True)
    _write_core(old, "1.0.0")
    updater._replace_symlink(root / "current", old)
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    source = tmp_path / "source"
    source.mkdir()
    _write_core(source, "2.0.0")
    runtime = _AutonomousRuntime(old, updater._plugin_packages_root())

    with pytest.raises(updater.UpdateError, match="autonomous_marker_required"):
        updater.install_source(
            source, _autonomous_authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
            _autonomous_runtime=runtime)
    autonomous_installer.enable_autonomous_fixture(root)
    with pytest.raises(updater.UpdateError, match="autonomous_fixture_authority_required"):
        updater.install_source(source)
    assert updater._symlink_target(root / "current") == old
    assert not (root / "snapshots").exists()


def test_autonomous_initial_update_is_refused_before_activation(tmp_path, monkeypatch):
    from cifereca import updater
    root = tmp_path / "runtime"
    root.mkdir()
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    autonomous_installer.enable_autonomous_fixture(root)
    source = tmp_path / "source"
    source.mkdir()
    _write_core(source, "1.0.0")
    runtime = _AutonomousRuntime(root / "missing", updater._plugin_packages_root())

    with pytest.raises(updater.UpdateError, match="autonomous_initial_update_unsupported"):
        updater.install_source(
            source, _autonomous_authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
            _autonomous_runtime=runtime)
    assert not (root / "current").exists()
    assert not (root / "releases").exists()



def test_autonomous_prepared_recovery_abandons_only_proven_untouched_update(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch, prepared=True)
    calls = []
    receipt = autonomous.recover_autonomous_update(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))

    assert receipt["state"] == "abandoned_before_activation"
    assert receipt["schema"] == 2
    assert not calls
    from cifereca import updater
    assert updater._symlink_target(fixture["root"] / "current") == fixture["old"]
    assert (fixture["packages"] / "org.active/1.0.0/payload.bin").read_bytes() == b"before"
    assert fixture["new"].is_dir()
    before = fixture["journal"].read_bytes()
    assert autonomous.recover_autonomous_update(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls)) == receipt
    assert fixture["journal"].read_bytes() == before


def test_autonomous_applying_recovery_captures_partial_update_and_restores(
        tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _autonomous_fixture(tmp_path, monkeypatch, prepared=True)
    autonomous.mark_autonomous_applying(fixture["journal"])
    updater._replace_symlink(fixture["root"] / "previous", fixture["old"])
    updater._replace_symlink(fixture["root"] / "current", fixture["new"])
    _write_package(fixture["packages"], "org.active", {"2.0.0": b"after"},
                   active="2.0.0", previous="1.0.0")
    _write_package(fixture["packages"], "org.absent", {"3.0.0": b"after"}, active="3.0.0")
    fixture["technical"].write_text(json.dumps({
        "enabled": {"fixture.org.active": False}, "priority": {},
        "active_packages": {}, "identity_enabled": {},
    }), encoding="utf-8")
    fixture["other"] = fixture["technical"].parent / "other.json"
    fixture["other"].write_bytes(b"preserve")
    calls = []

    receipt = autonomous.recover_autonomous_update(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "update_failed_restored"
    _assert_autonomous_restored(fixture, calls)


def test_autonomous_applying_recovery_refuses_unknown_partial_state_without_core_activation(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch, prepared=True)
    autonomous.mark_autonomous_applying(fixture["journal"])
    (fixture["packages"] / "org.active/1.0.0/payload.bin").write_bytes(b"unknown")

    with pytest.raises(ValueError, match="snapshot_transaction_state_changed"):
        autonomous.recover_autonomous_update(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == "applying"
    assert (fixture["packages"] / "org.active/1.0.0/payload.bin").read_bytes() == b"unknown"
    assert not (fixture["journal"].parent / "packages.json").exists()


def _rewind_autonomous_applying(fixture):
    path = fixture["journal"]
    record = json.loads(path.read_text(encoding="utf-8"))
    for key in ("core_after", "core_mode", "packages_after", "unmanaged_after",
                "technical_after", "links_after", "runtime", "operation_started_at",
                "update_failed", "link_temporary"):
        record.pop(key, None)
    record["state"] = "applying"
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize("point", ["complete", "packages"])
def test_autonomous_update_recovery_survives_real_process_crash(
        tmp_path, monkeypatch, point):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    _rewind_autonomous_applying(fixture)
    script = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[2])
import cifereca.updater_autonomous_transaction as autonomous
point = sys.argv[3]
if point == "complete":
    original = autonomous.complete_autonomous_transaction
    code = 80
else:
    original = autonomous._restore_packages
    code = 81
def crash(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(code)
if point == "complete":
    autonomous.complete_autonomous_transaction = crash
else:
    autonomous._restore_packages = crash
autonomous.recover_autonomous_update(
    Path(sys.argv[1]), now=101,
    smoke=lambda *_: {"core_ready": True, "plugins_ready": True},
    write_launchers=lambda *_: None)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(fixture["journal"]),
         str(Path(__file__).resolve().parents[1] / "src"), point],
        text=True, capture_output=True, check=False, timeout=45)
    assert completed.returncode == (80 if point == "complete" else 81), completed.stderr
    expected = "update_failed" if point == "complete" else "packages_restoring"
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["state"] == expected

    calls = []
    if point == "complete":
        receipt = autonomous.recover_autonomous_update(
            fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, calls))
    else:
        receipt = autonomous.recover_autonomous_transaction(
            fixture["journal"], smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "update_failed_restored"
    _assert_autonomous_restored(fixture, calls)



def test_autonomous_schema1_applied_journal_remains_rollback_compatible(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    path = fixture["journal"]
    record = json.loads(path.read_text(encoding="utf-8"))
    record["schema"] = 1
    for key in ("packages_before", "unmanaged_before", "technical_before"):
        record.pop(key)
    path.write_text(json.dumps(record), encoding="utf-8")
    calls = []

    receipt = autonomous.rollback_autonomous_transaction(
        path, now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    assert receipt["state"] == "rolled_back"
    assert receipt["schema"] == 1
    _assert_autonomous_restored(fixture, calls)



def _migration_fixture(tmp_path, monkeypatch, state="applied"):
    from cifereca import updater
    root = tmp_path / "runtime"
    old = root / "releases/1.0.0-old"
    old.mkdir(parents=True)
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write_core(old, "1.0.0")
    manifest = old / "src/cifereca/plugin-release.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({
        "schema": 1, "packages": {"org.active": {"version": "1.0.0"}},
    }), encoding="utf-8")
    packages = updater._plugin_packages_root()
    packages.mkdir(parents=True)
    _write_package(packages, "org.active", {"0.5.0": b"history", "1.0.0": b"before"},
                   active="1.0.0", previous="0.5.0")
    technical = updater.config_dir(create=False) / "plugins-state.json"
    _write_technical_config(technical.parent)
    updater._replace_symlink(root / "current", old)
    legacy_release = root / "releases/2.0.0-legacy"
    legacy_release.mkdir()
    _write_core(legacy_release, "2.0.0")
    legacy_path, legacy = updater._create_update_transaction(
        root, legacy_release, old, None, ["org.active"])
    updater._save_transaction(legacy_path, legacy, state)
    runtime = _AutonomousRuntime(old, packages)
    return {
        "root": root, "old": old, "packages": packages, "technical": technical,
        "runtime": runtime, "legacy_path": legacy_path,
        "legacy_bytes": (legacy_path / "transaction.json").read_bytes(),
        "legacy_payload": (legacy_path / "plugins/org.active/0.5.0/payload.bin").read_bytes(),
    }


def test_conservative_migration_verifies_photo_and_preserves_legacy_history(
        tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _migration_fixture(tmp_path, monkeypatch)
    receipt = autonomous_installer.migrate_legacy_fixture(
        fixture["root"], authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
        runtime=fixture["runtime"], now=100)

    assert receipt["ok"] is True
    assert receipt["legacy_backup"] is False
    assert receipt["legacy_history_preserved"] is True
    assert receipt["legacy_transaction_count"] == 1
    assert (fixture["legacy_path"] / "transaction.json").read_bytes() == fixture["legacy_bytes"]
    assert (fixture["legacy_path"] / "plugins/org.active/0.5.0/payload.bin").read_bytes() == \
        fixture["legacy_payload"]
    photo = fixture["root"] / "snapshots" / receipt["snapshot"]
    manifest = validate_snapshot(photo)
    assert not (photo / "plugins/org.active/0.5.0").exists()
    assert (photo / "plugins/org.active/1.0.0/payload.bin").read_bytes() == b"before"
    migration = json.loads((fixture["root"] / "autonomous-migrations" /
                            f"{receipt['snapshot']}.json").read_text(encoding="utf-8"))
    assert migration["state"] == "photo_verified"
    assert migration["legacy_backup"] is False
    assert migration["coverage"] == "active_functional_only"
    autonomous_installer._check_legacy_absent(fixture["root"])
    assert autonomous_installer.requested(
        fixture["root"], autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
        fixture["runtime"])
    assert updater._symlink_target(fixture["root"] / "current") == fixture["old"]


def test_conservative_migration_refuses_unfinished_legacy_before_photo(
        tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _migration_fixture(tmp_path, monkeypatch, state="applying")
    with pytest.raises(updater.UpdateError, match="autonomous_legacy_authority_conflict"):
        autonomous_installer.migrate_legacy_fixture(
            fixture["root"], authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
            runtime=fixture["runtime"], now=100)
    assert not (fixture["root"] / "autonomous-snapshot.json").exists()
    assert not (fixture["root"] / "snapshots").exists()
    assert (fixture["legacy_path"] / "transaction.json").read_bytes() == fixture["legacy_bytes"]


def test_conservative_migration_source_mutation_prevents_authority_switch(
        tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _migration_fixture(tmp_path, monkeypatch)
    original = autonomous_installer.materialize_snapshot
    def mutate_after_copy(*args, **kwargs):
        result = original(*args, **kwargs)
        (fixture["packages"] / "org.active/1.0.0/payload.bin").write_bytes(b"changed")
        return result
    monkeypatch.setattr(autonomous_installer, "materialize_snapshot", mutate_after_copy)

    with pytest.raises(updater.UpdateError, match="autonomous_migration_source_changed"):
        autonomous_installer.migrate_legacy_fixture(
            fixture["root"], authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
            runtime=fixture["runtime"], now=100)
    assert not (fixture["root"] / "autonomous-snapshot.json").exists()
    assert not (fixture["root"] / "autonomous-migrations").exists()
    assert (fixture["legacy_path"] / "transaction.json").read_bytes() == fixture["legacy_bytes"]
    assert (fixture["packages"] / "org.active/1.0.0/payload.bin").read_bytes() == b"changed"



def test_retention_exact_expiration_marks_and_collects_expired_photo(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    photo = Path(json.loads(fixture["journal"].read_text(encoding="utf-8"))["photo"])
    recent = retention.plan_photo_retention(fixture["root"], now=86499)
    assert recent["recent"] == 1
    assert recent["candidates"] == []
    due = retention.plan_photo_retention(fixture["root"], now=86500)
    assert [row["id"] for row in due["candidates"]] == [photo.name]

    result = retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert result["removed"] == 1
    assert result["bytes_removed"] > 0
    assert not photo.exists()
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    assert record["photo_expired"] is True
    saved = json.loads((fixture["root"] / "autonomous-retention" /
                        f"{photo.name}.json").read_text(encoding="utf-8"))
    assert saved["state"] == "complete"
    with pytest.raises(ValueError, match="snapshot_transaction_expired"):
        autonomous.rollback_autonomous_transaction(
            fixture["journal"], now=86500, smoke=_autonomous_smoke(fixture),
            write_launchers=_autonomous_launchers(fixture, []))
    assert (fixture["packages"] / "org.active/2.0.0/payload.bin").read_bytes() == b"after"
    assert retention.plan_photo_retention(
        fixture["root"], now=86500)["already_collected"] == 1


def test_retention_protects_active_old_photo_and_preserves_unreferenced_trees(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch, prepared=True)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    photo = Path(record["photo"])
    orphan = create_snapshot(
        fixture["root"] / "snapshots", fixture["old"], fixture["packages"],
        active_packages=True, enabled_plugins=["fixture.org.active"],
        managed_packages=fixture["managed"], technical_config=fixture["technical"], now=50)
    foreign = fixture["root"] / "snapshots/foreign"
    foreign.mkdir()
    preserved = foreign / "user-data"
    preserved.write_bytes(b"preserve")

    plan = retention.plan_photo_retention(fixture["root"], now=86500)
    assert plan["protected"] == 1
    assert plan["candidates"] == []
    result = retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert result["removed"] == 0
    assert photo.is_dir()
    assert orphan.is_dir()
    assert preserved.read_bytes() == b"preserve"
    assert "photo_expired" not in json.loads(fixture["journal"].read_text(encoding="utf-8"))


def test_retention_collected_final_receipt_needs_no_photo(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    calls = []
    receipt = autonomous.rollback_autonomous_transaction(
        fixture["journal"], now=101, smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls))
    photo = Path(json.loads(fixture["journal"].read_text(encoding="utf-8"))["photo"])
    result = retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert result["removed"] == 1
    assert not photo.exists()
    before = fixture["journal"].read_bytes()
    assert autonomous.recover_autonomous_transaction(
        fixture["journal"], smoke=_autonomous_smoke(fixture),
        write_launchers=_autonomous_launchers(fixture, calls)) == receipt
    assert fixture["journal"].read_bytes() == before


def test_retention_has_no_generation_floor_and_exact_per_photo_expiration(
        tmp_path, monkeypatch):
    from cifereca import updater
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    first = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    newer = fixture["root"] / "releases/3.0.0-newer"
    newer.mkdir()
    _write_core(newer, "3.0.0")
    second_journal, _ = autonomous.prepare_autonomous_transaction(
        fixture["root"], fixture["new"], newer, managed_packages=fixture["managed"],
        enabled_plugins=[], technical_config=fixture["technical"], now=200)
    autonomous.mark_autonomous_applying(second_journal)
    updater._replace_symlink(fixture["root"] / "previous", fixture["new"])
    updater._replace_symlink(fixture["root"] / "current", newer)
    autonomous.complete_autonomous_transaction(second_journal)
    second = json.loads(second_journal.read_text(encoding="utf-8"))

    first_result = retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert first_result["removed"] == 1
    assert not Path(first["photo"]).exists()
    assert Path(second["photo"]).is_dir()
    assert "photo_expired" not in json.loads(second_journal.read_text(encoding="utf-8"))
    second_result = retention.collect_expired_photos(fixture["root"], now=86600, apply=True)
    assert second_result["removed"] == 1
    assert not Path(second["photo"]).exists()


def test_retention_refuses_symlink_substitution_without_marking_or_deletion(
        tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    photo = Path(record["photo"])
    foreign = fixture["root"] / "foreign-photo"
    photo.rename(foreign)
    photo.symlink_to(foreign, target_is_directory=True)

    assert retention.plan_photo_retention(fixture["root"], now=86500)["deferred"] == 1
    with pytest.raises(ValueError):
        retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert photo.is_symlink()
    assert (foreign / "manifest.json").is_file()
    assert "photo_expired" not in json.loads(fixture["journal"].read_text(encoding="utf-8"))


def test_retention_recovers_after_interruption_before_delete(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    photo = Path(record["photo"])
    original = retention.shutil.rmtree
    def crash(*args, **kwargs):
        raise SimulatedCrash()
    crash.avoids_symlink_attacks = True
    monkeypatch.setattr(retention.shutil, "rmtree", crash)
    with pytest.raises(SimulatedCrash):
        retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert photo.is_dir()
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["photo_expired"] is True
    saved_path = fixture["root"] / "autonomous-retention" / f"{photo.name}.json"
    assert json.loads(saved_path.read_text(encoding="utf-8"))["state"] == "planned"

    monkeypatch.setattr(retention.shutil, "rmtree", original)
    result = retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert result["removed"] == 1
    assert not photo.exists()
    assert json.loads(saved_path.read_text(encoding="utf-8"))["state"] == "complete"



def test_autonomous_startup_retention_uses_bounded_receipt_and_photo_writer(
        tmp_path, monkeypatch):
    from cifereca import updater
    from cifereca import updater_runtime_use
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    photo = Path(record["photo"])
    autonomous_installer._write_marker(fixture["root"])
    monkeypatch.setattr(updater_runtime_use, "_SELF_PREFIX", fixture["new"])
    monkeypatch.setattr(updater_runtime_use, "_SELF_MODULE", fixture["new"] / "module.py")

    result = updater._startup_retention()
    assert result["removed"] == 1, result
    assert not photo.exists()
    receipt = updater._read_retention_attempt(fixture["root"])
    assert receipt["receipt_status"] == "recorded"
    assert receipt["trigger"] == "startup"
    assert updater._startup_retention() == {"status": "not_due"}



def test_retention_recovers_real_crash_after_delete_before_complete(tmp_path, monkeypatch):
    fixture = _autonomous_fixture(tmp_path, monkeypatch)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    photo = Path(record["photo"])
    script = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[2])
import cifereca.updater_autonomous_retention as retention
original = retention._write_journal
def crash(path, value, *args, **kwargs):
    if Path(path).parent.name == "autonomous-retention" and value.get("state") == "complete":
        os._exit(90)
    return original(path, value, *args, **kwargs)
retention._write_journal = crash
retention.collect_expired_photos(Path(sys.argv[1]), now=86500, apply=True)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(fixture["root"]),
         str(Path(__file__).resolve().parents[1] / "src")],
        text=True, capture_output=True, check=False, timeout=45)
    assert completed.returncode == 90, completed.stderr
    assert not photo.exists()
    saved_path = fixture["root"] / "autonomous-retention" / f"{photo.name}.json"
    assert json.loads(saved_path.read_text(encoding="utf-8"))["state"] == "planned"
    assert json.loads(fixture["journal"].read_text(encoding="utf-8"))["photo_expired"] is True

    result = retention.collect_expired_photos(fixture["root"], now=86500, apply=True)
    assert result["removed"] == 0
    assert json.loads(saved_path.read_text(encoding="utf-8"))["state"] == "complete"
    assert retention.plan_photo_retention(
        fixture["root"], now=86500)["already_collected"] == 1



def test_autonomous_cli_status_details_verify_and_rollback(tmp_path, monkeypatch, capsys):
    from cifereca import updater
    fixture = _installer_fixture(tmp_path, monkeypatch)
    assert updater.main(["--status", "--json"]) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed["status_schema"] == 3
    assert observed["authority"] == "autonomous-snapshot/1"
    assert observed["transaction"]["state"] == "applied"
    assert observed["rollback_candidate_present"] is True
    assert observed["release_retention"]["minimum_generations"] == 0

    assert updater.main(["--status", "--details", "--json"]) == 0
    details = json.loads(capsys.readouterr().out)
    assert details["transaction"]["packages"]["org.active"]["active"] == "2.0.0"
    assert len(details["transactions"]) == 1

    assert updater.main([
        "--status", "--verify", "--json"],
        _autonomous_runtime=fixture["runtime"]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["ok"] is True
    assert verified["integrity"]["state"] == "match"
    assert verified["integrity"]["packages_compared"] == 2

    assert updater.main(["--rollback", "--json"]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["error"]["message"] == "autonomous_fixture_authority_required"
    assert updater._symlink_target(fixture["root"] / "current") == fixture["new"]

    assert updater.main([
        "--rollback", "--json"],
        _autonomous_authority=autonomous_installer.AUTONOMOUS_FIXTURE_AUTHORITY,
        _autonomous_runtime=fixture["runtime"]) == 0
    rolled_back = json.loads(capsys.readouterr().out)
    assert rolled_back["authority"] == "autonomous-snapshot/1"
    assert rolled_back["rollback"]["state"] == "rolled_back"
    _assert_installer_restored(fixture)


def test_autonomous_cli_retention_plan_and_legacy_maintenance_refusal(
        tmp_path, monkeypatch, capsys):
    from cifereca import updater
    fixture = _installer_fixture(tmp_path, monkeypatch)
    assert updater.main(["--retention-plan", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["unreferenced"] == "preserved"
    assert "candidates" in plan and "deferred" in plan
    assert "other_stores" not in plan

    assert updater.main(["--maintenance-all", "--json"]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["error"]["message"] == "autonomous_legacy_maintenance_disabled"
    assert updater._symlink_target(fixture["root"] / "current") == fixture["new"]
    assert Path(fixture["result"]["transaction"]).is_file()


def test_autonomous_cli_status_reports_collected_photo_without_hashing_payload(
        tmp_path, monkeypatch, capsys):
    from cifereca import updater
    fixture = _installer_fixture(tmp_path, monkeypatch)
    record = json.loads(fixture["journal"].read_text(encoding="utf-8"))
    photo = Path(record["photo"])
    result = retention.collect_expired_photos(
        fixture["root"], now=record["created_at"] + 86400, apply=True)
    assert result["removed"] == 1
    assert not photo.exists()

    assert updater.main(["--status", "--json"]) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed["rollback_expired"] is True
    assert observed["rollback_candidate_present"] is False
    assert observed["release_retention"]["already_collected"] == 1
    assert observed["integrity"] == {"state": "not_requested", "core": "metadata_only"}
