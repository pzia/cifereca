"""Only a qualified parent transaction owns delegated rollback."""
import pytest

from cifereca import dev_updater, updater


def test_standalone_keeps_rollback(monkeypatch):
    monkeypatch.setattr(updater._UPDATER_LOCK_DEPTH, "borrowed", False, raising=False)
    assert not dev_updater._parent_owns_rollback(["a.test"], has_core=False)


@pytest.mark.parametrize("state,packages,identity,has_core,accepted", [
    ("applying", ["a.test"], True, False, True),
    ("applied", ["a.test"], True, False, False),
    ("applying", ["b.test"], True, False, False),
    ("applying", ["a.test", "b.test"], True, False, False),
    ("applying", ["a.test"], False, False, False),
    ("applying", ["a.test"], True, True, False),
])
def test_parent_binding(monkeypatch, tmp_path, state, packages, identity, has_core, accepted):
    current = tmp_path / "releases" / "new"
    after = {"path": str(current)}
    monkeypatch.setattr(updater._UPDATER_LOCK_DEPTH, "borrowed", True, raising=False)
    monkeypatch.setattr(updater, "install_root", lambda: tmp_path)
    monkeypatch.setattr(updater, "_symlink_target", lambda _: current)
    monkeypatch.setattr(updater, "_core_identity", lambda _: after)
    monkeypatch.setattr(updater, "_transaction_for_release", lambda *_: (
        tmp_path / "journal", {"state": state,
        "core": {"after": after if identity else {}},
        "packages": {key: {} for key in packages}},
    ))
    if accepted:
        assert dev_updater._parent_owns_rollback(["a.test"], has_core=has_core)
    else:
        with pytest.raises(dev_updater.DevUpdateError):
            dev_updater._parent_owns_rollback(["a.test"], has_core=has_core)
