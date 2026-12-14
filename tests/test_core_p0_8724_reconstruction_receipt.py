"""Durable journal protocol, real files/links, isolated updater dependencies."""
import hashlib
import json
from pathlib import Path

import pytest
from cifereca import updater as u
from cifereca import updater_runtime_reconstruction as r

PARENT = "20261214T091000Z-abcdef12"
CHILD = "20261214T092000Z-abcdef34"


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "runtime"
    old = root / "releases/old"
    new = root / "releases/new"
    old.joinpath(".venv/bin").mkdir(parents=True)
    old.joinpath(".venv/bin/python").symlink_to(tmp_path / "missing")
    new.mkdir()
    root.joinpath("current").symlink_to(old)
    parent_folder = root / "transactions" / PARENT
    child_folder = root / "transactions" / CHILD
    parent_folder.mkdir(parents=True)
    child_folder.mkdir()
    ident = lambda path: {"path": str(path), "name": path.name}
    parent = {"schema": u.TRANSACTION_SCHEMA, "id": PARENT,
              "state": "restoration_incomplete", "restoration_errors": ["runtime_smoke_failed"],
              "restoration_proof": {"structure": "verified", "core": "failed", "plugins": "not_run"},
              "core": {"before_current": ident(old), "before_previous": None},
              "packages": {"fixture.plugin": {"before": {"active": "old"}}}}
    journal = parent_folder / "transaction.json"
    journal.write_text(json.dumps(parent, indent=3) + "\n")
    raw = journal.read_bytes()
    package = {"active": "old"}
    monkeypatch.setattr(u._UPDATER_LOCK_DEPTH, "count", 1, raising=False)
    monkeypatch.setattr(u, "_core_identity", ident)
    monkeypatch.setattr(u, "_package_identity", lambda _: dict(package))
    monkeypatch.setattr(u, "_smoke", lambda _: {"core_ready": True, "desktop_ready": True})
    monkeypatch.setattr(u, "_smoke_restored_plugins", lambda release, tx: {"plugin_count": 1})
    monkeypatch.setattr(u, "recovery_inspect", lambda _: {"incomplete_transactions": [
        {"id": PARENT, "state": "restoration_incomplete", "reasons": ["unclassified_restoration_failure"]}]})
    def verify(root, tx):
        assert root.joinpath("current").resolve() == old
        assert package == tx["packages"]["fixture.plugin"]["before"]
    monkeypatch.setattr(u, "_verify_restored_transaction_state", verify)
    plan = r.runtime_reconstruction_plan(root, PARENT)
    binding, original = r.child_binding(root, PARENT, plan["acknowledgement_sha256"])
    assert original == raw
    r.persist_original_parent(child_folder, binding, original)
    child = {"schema": u.TRANSACTION_SCHEMA, "id": CHILD, "state": "applied",
             "runtime_reconstruction": binding,
             "recovery_qualification": {"core": "passed", "desktop": "passed", "plugins": "passed", "preactivation": "passed"},
             "core": dict(parent["core"], after=ident(new)),
             "packages": {"fixture.plugin": {"before": {"active": "old"}, "after": {"active": "new"}}}}
    root.joinpath("current").unlink()
    root.joinpath("current").symlink_to(new)
    root.joinpath("previous").symlink_to(old)
    package["active"] = "new"
    child_journal = child_folder / "transaction.json"
    child_journal.write_text(json.dumps(child))
    return root, journal, raw, child_journal, child, package, old, new


def test_child_commit_and_parent_resume_are_idempotent(scenario, monkeypatch):
    root, journal, raw, child_journal, child, package, old, new = scenario
    original_save = u._save_transaction
    def interrupted(*args):
        raise KeyboardInterrupt()
    monkeypatch.setattr(u, "_save_transaction", interrupted)
    with pytest.raises(KeyboardInterrupt):
        r.finish_child(root, CHILD)
    assert journal.read_bytes() == raw
    assert root.joinpath("current").resolve() == new
    monkeypatch.setattr(u, "_save_transaction", original_save)
    receipt = r.finish_child(root, CHILD)
    assert receipt["old_runtime_restored"] is False
    assert receipt["child_sha256"] == hashlib.sha256(child_journal.read_bytes()).hexdigest()
    assert json.loads(journal.read_text())["state"] == "runtime_reconstructed"
    assert child_journal.with_name("reconstruction-parent.json").read_bytes() == raw
    terminal = journal.read_bytes()
    assert r.finish_child(root, CHILD) == receipt
    assert journal.read_bytes() == terminal
    assert old.is_dir() and new.is_dir()


@pytest.mark.parametrize("failure", ["not_applied", "missing_qualification", "wrong_parent", "changed_child_core",
                                      "changed_package", "missing_parent_package", "changed_parent", "archive_changed", "broken_native"])
def test_parent_not_finalized_on_unproven_child(scenario, monkeypatch, failure):
    root, journal, raw, child_journal, child, package, old, new = scenario
    if failure == "not_applied": child["state"] = "applying"
    elif failure == "missing_qualification": child.pop("recovery_qualification")
    elif failure == "wrong_parent": child["runtime_reconstruction"]["parent_id"] = CHILD
    elif failure == "changed_child_core": root.joinpath("current").unlink(); root.joinpath("current").symlink_to(old)
    elif failure == "changed_package": package["active"] = "foreign"
    elif failure == "missing_parent_package": child["packages"] = {}
    elif failure == "changed_parent": journal.write_bytes(raw + b"\n")
    elif failure == "archive_changed": child_journal.with_name("reconstruction-parent.json").write_bytes(raw + b"\n")
    elif failure == "broken_native": monkeypatch.setattr(u, "_smoke", lambda _: {"core_ready": True, "desktop_ready": False})
    child_journal.write_text(json.dumps(child))
    before = journal.read_bytes()
    with pytest.raises(u.UpdateError):
        r.finish_child(root, CHILD)
    assert journal.read_bytes() == before
    assert old.is_dir() and new.is_dir()


def test_parent_archive_is_write_once(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    with pytest.raises(FileExistsError):
        r.persist_original_parent(child_journal.parent, child["runtime_reconstruction"], raw)
    assert child_journal.with_name("reconstruction-parent.json").read_bytes() == raw


def test_no_unlocked_parent_commit(scenario, monkeypatch):
    root, journal, raw, *_ = scenario
    monkeypatch.setattr(u._UPDATER_LOCK_DEPTH, "count", 0)
    with pytest.raises(u.UpdateError, match="lease_required"):
        r.finish_child(root, CHILD)
    assert journal.read_bytes() == raw


def test_generic_preflight_is_fenced_until_parent_received(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    with pytest.raises(u.UpdateError, match="requires_explicit_resume"):
        r.guard_pending_reconstruction(root)
    assert journal.read_bytes() == raw
    r.finish_child(root, CHILD)
    r.guard_pending_reconstruction(root)
    # A legitimate later child journal transition does not rewrite the
    # immutable applied receipt, so the parent audit is still valid.
    child["state"] = "rolled_back"
    child_journal.write_text(json.dumps(child))
    r.guard_pending_reconstruction(root)


def test_committed_child_archive_cannot_be_replaced(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    r.finish_child(root, CHILD)
    saved = journal.read_bytes()
    archive = child_journal.with_name("reconstruction-child-applied.json")
    archive.write_bytes(archive.read_bytes() + b"\n")
    with pytest.raises(u.UpdateError, match="receipt_mismatch"):
        r.guard_pending_reconstruction(root)
    assert journal.read_bytes() == saved


def test_fresh_plugin_smoke_failure_preserves_parent(scenario, monkeypatch):
    root, journal, raw, child_journal, child, *_ = scenario
    def reject(release, tx):
        assert tx["packages"]["fixture.plugin"]["before"] == {"active": "new"}
        raise u.UpdateError("native_plugin_smoke_failed")
    monkeypatch.setattr(u, "_smoke_restored_plugins", reject)
    with pytest.raises(u.UpdateError, match="native_plugin_smoke_failed"):
        r.finish_child(root, CHILD)
    assert journal.read_bytes() == raw


def test_canonical_creation_publishes_parent_before_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    root = tmp_path / "runtime"
    old, new = root / "releases/old", root / "releases/new"
    old.joinpath(".venv/bin").mkdir(parents=True)
    old.joinpath(".venv/bin/python").symlink_to(tmp_path / "missing")
    new.mkdir()
    root.joinpath("current").symlink_to(old)
    folder = root / "transactions" / PARENT
    folder.mkdir(parents=True)
    ident = lambda path: {"path": str(path), "name": path.name} if path is not None else None
    parent = {"schema": u.TRANSACTION_SCHEMA, "id": PARENT,
              "state": "restoration_incomplete", "restoration_errors": ["runtime_smoke_failed"],
              "restoration_proof": {"structure": "verified", "core": "failed", "plugins": "not_run"},
              "core": {"before_current": ident(old), "before_previous": None}, "packages": {}}
    journal = folder / "transaction.json"
    journal.write_text(json.dumps(parent, indent=3))
    raw = journal.read_bytes()
    monkeypatch.setattr(u._UPDATER_LOCK_DEPTH, "count", 1, raising=False)
    monkeypatch.setattr(u, "_core_identity", ident)
    monkeypatch.setattr(u, "recovery_inspect", lambda _: {"incomplete_transactions": [
        {"id": PARENT, "state": "restoration_incomplete", "reasons": ["unclassified_restoration_failure"]}]})
    monkeypatch.setattr(u, "_verify_restored_transaction_state", lambda *_: None)
    plan = r.runtime_reconstruction_plan(root, PARENT)
    created, transaction = u._create_update_transaction(root, new, old, None, [],
        reconstruction=(PARENT, plan["acknowledgement_sha256"]))
    assert transaction["state"] == "prepared"
    assert transaction["runtime_reconstruction"]["parent_sha256"] == hashlib.sha256(raw).hexdigest()
    assert created.joinpath("reconstruction-parent.json").read_bytes() == raw
    assert json.loads(created.joinpath("transaction.json").read_text()) == transaction
    assert journal.read_bytes() == raw
    assert root.joinpath("current").resolve() == old
    with pytest.raises(u.UpdateError, match="requires_explicit_resume"):
        r.guard_pending_reconstruction(root)


def test_generic_canonical_recovery_never_replays_old_parent(scenario, monkeypatch):
    root, journal, raw, child_journal, child, *_ = scenario
    called = []
    def forbidden(*args):
        called.append(args)
        raise AssertionError("old parent restore would undo committed child")
    monkeypatch.setattr(u, "_complete_transaction_restore", forbidden)
    with pytest.raises(u.UpdateError, match="requires_explicit_resume"):
        u._recover_incomplete_transactions(root)
    assert called == [] and journal.read_bytes() == raw


def test_delegated_recovery_defers_dev_retention_only_for_bound_child(scenario, monkeypatch):
    root, journal, raw, child_journal, child, *_ = scenario
    child["state"] = "applying"
    monkeypatch.setattr(u, "_transaction_for_release", lambda *_: (child_journal.parent, child))
    monkeypatch.setattr(u._UPDATER_LOCK_DEPTH, "borrowed", False, raising=False)
    assert r.delegated_recovery_retention_deferred(root) is False
    monkeypatch.setattr(u._UPDATER_LOCK_DEPTH, "borrowed", True)
    assert r.delegated_recovery_retention_deferred(root) is True
    journal.write_bytes(raw + b"\n")
    with pytest.raises(u.UpdateError, match="retention_context_invalid"):
        r.delegated_recovery_retention_deferred(root)
    child.pop("runtime_reconstruction")
    assert r.delegated_recovery_retention_deferred(root) is False


def test_terminal_parent_cannot_lose_child(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    r.finish_child(root, CHILD)
    saved = journal.read_bytes()
    # Rename rather than remove evidence. Parent-driven observation must fail.
    child_journal.parent.rename(root / "detached-child")
    with pytest.raises(u.UpdateError):
        r.guard_pending_reconstruction(root)
    assert journal.read_bytes() == saved


def test_terminal_parent_cannot_lose_binding(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    r.finish_child(root, CHILD)
    child.pop("runtime_reconstruction")
    child_journal.write_text(json.dumps(child))
    with pytest.raises(u.UpdateError):
        r.guard_pending_reconstruction(root)


@pytest.mark.parametrize("field", ["core", "packages"])
def test_terminal_child_cannot_change_attested_identity(scenario, field):
    root, journal, raw, child_journal, child, *_ = scenario
    r.finish_child(root, CHILD)
    child[field] = {}
    child_journal.write_text(json.dumps(child))
    with pytest.raises(u.UpdateError, match="child_commit_invalid"):
        r.guard_pending_reconstruction(root)


def test_resume_only_receives_exact_child(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    receipt = r.resume_applied_child(root, CHILD)
    terminal = journal.read_bytes()
    assert receipt["old_runtime_restored"] is False
    assert r.resume_applied_child(root, CHILD) == receipt
    assert journal.read_bytes() == terminal


@pytest.mark.parametrize("state", ["prepared", "applying", "restoration_incomplete"])
def test_resume_refuses_uncommitted_child(scenario, state):
    root, journal, raw, child_journal, child, *_ = scenario
    child["state"] = state
    child_journal.write_text(json.dumps(child))
    with pytest.raises(u.UpdateError, match="child_not_applied"):
        r.resume_applied_child(root, CHILD)
    assert journal.read_bytes() == raw


@pytest.mark.parametrize("state", ["prepared", "applying", "restoration_incomplete", "unknown"])
def test_resume_refuses_other_unfinished_operation(scenario, state):
    root, journal, raw, child_journal, child, *_ = scenario
    other = root / "transactions/20261214T092001Z-abcdef56"
    other.mkdir()
    other.joinpath("transaction.json").write_text(json.dumps({
        "schema": u.TRANSACTION_SCHEMA, "id": other.name, "state": state}))
    with pytest.raises(u.UpdateError, match="other_transaction_pending"):
        r.resume_applied_child(root, CHILD)
    assert journal.read_bytes() == raw


@pytest.mark.parametrize("state", ["prepared", "applying", "restoration_incomplete"])
def test_terminal_child_cannot_reenter_generic_restore(scenario, state):
    root, journal, raw, child_journal, child, *_ = scenario
    r.finish_child(root, CHILD)
    child["state"] = state
    child_journal.write_text(json.dumps(child))
    with pytest.raises(u.UpdateError, match="child_commit_invalid"):
        r.guard_pending_reconstruction(root)


def test_history_pins_both_journals_only_after_receipt(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    with pytest.raises(u.UpdateError):
        r.reconstruction_history_peer(root, CHILD, child)
    r.resume_applied_child(root, CHILD)
    parent = json.loads(journal.read_text())
    assert r.reconstruction_history_peer(root, PARENT, parent) == CHILD
    assert r.reconstruction_history_peer(root, CHILD, child) == PARENT
    assert r.reconstruction_history_peer(root, "ordinary", {"state": "applied"}) is None


def test_history_refuses_stale_inventory(scenario):
    root, journal, raw, child_journal, child, *_ = scenario
    r.resume_applied_child(root, CHILD)
    with pytest.raises(u.UpdateError, match="evidence_changed"):
        r.reconstruction_history_peer(root, PARENT, json.loads(raw) | {"state": "runtime_reconstructed"})
