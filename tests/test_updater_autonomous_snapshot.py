"""Standalone snapshot envelope invariants (#8771)."""
import shutil

import pytest

from cifereca.updater_snapshot import (
    create_snapshot, materialize_snapshot, snapshot_expired, validate_snapshot,
)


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
