"""P0 #8768: preflight all rollback snapshots before package mutation."""
from pathlib import Path

import pytest

from cifereca import updater


def _package(root: Path, name: str, data: str) -> Path:
    package = root / name
    package.mkdir(parents=True)
    (package / "payload.txt").write_text(data, encoding="utf-8")
    return package


@pytest.mark.parametrize("failure", ["missing", "corrupt", "symlink"])
def test_invalid_later_backup_preserves_every_live_package(tmp_path, monkeypatch, failure):
    live = tmp_path / "live"
    transaction = tmp_path / "transaction"
    backups = transaction / "plugins"
    monkeypatch.setattr(updater, "_plugin_packages_root", lambda: live)
    first = _package(live, "a.test", "live-a")
    second = _package(live, "z.test", "live-z")
    saved_a = _package(backups, "a.test", "old-a")
    saved_z = _package(backups, "z.test", "old-z")
    rows = {name: {"before": updater._package_identity_at(name, saved)}
            for name, saved in [("a.test", saved_a), ("z.test", saved_z)]}
    if failure == "corrupt":
        (saved_z / "payload.txt").write_text("corrupt", encoding="utf-8")
    else:
        saved_z.rename(tmp_path / "moved")
        if failure == "symlink":
            saved_z.symlink_to(tmp_path / "moved", target_is_directory=True)
    with pytest.raises(updater.UpdateError):
        updater._restore_transaction_packages(transaction, {"packages": rows})
    assert (first / "payload.txt").read_text() == "live-a"
    assert (second / "payload.txt").read_text() == "live-z"


def test_qualified_backups_restore_and_remove_new_package(tmp_path, monkeypatch):
    live = tmp_path / "live"
    transaction = tmp_path / "transaction"
    backups = transaction / "plugins"
    monkeypatch.setattr(updater, "_plugin_packages_root", lambda: live)
    _package(live, "a.test", "live-a")
    new = _package(live, "new.test", "new")
    saved = _package(backups, "a.test", "old-a")
    before = updater._package_identity_at("a.test", saved)
    absent = updater._package_identity_at("new.test", backups / "new.test")
    rows = {"a.test": {"before": before}, "new.test": {"before": absent}}
    updater._restore_transaction_packages(transaction, {"packages": rows})
    assert updater._package_identity("a.test") == before
    assert not new.exists()
    updater._restore_transaction_packages(transaction, {"packages": rows})
    assert updater._package_identity("a.test") == before
    assert not new.exists()
