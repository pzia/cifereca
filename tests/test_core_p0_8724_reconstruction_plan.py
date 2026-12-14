"""Read-only parent eligibility; does not execute or activate any runtime."""
import json
from pathlib import Path

import pytest
from cifereca import updater as u
from cifereca.updater_runtime_reconstruction import runtime_reconstruction_plan


@pytest.fixture
def parent(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    old = root / "releases" / "old"
    bindir = old / ".venv/bin"
    bindir.mkdir(parents=True)
    (root / "current").symlink_to(old)
    (bindir / "python").symlink_to(tmp_path / "missing-python")
    ident = "20261214T091000Z-abcdef12"
    folder = root / "transactions" / ident
    folder.mkdir(parents=True)
    journal = folder / "transaction.json"
    identity = {"path": str(old), "name": "old", "version": "old", "commit": None, "provenance": {}}
    tx = {"schema": u.TRANSACTION_SCHEMA, "id": ident, "state": "restoration_incomplete",
          "restoration_errors": ["runtime_smoke_failed"],
          "restoration_proof": {"structure": "verified", "core": "failed", "plugins": "not_run"},
          "core": {"before_current": identity, "before_previous": None}, "packages": {}}
    journal.write_text(json.dumps(tx))
    # Scoped unit fixtures for canonical dependencies. The parent test verifies
    # refusal even when these hooks are favourable; integration is still needed.
    calls = []
    def inspect(root):
        calls.append("inspect")
        return {"incomplete_transactions": [{"id": ident, "state": "restoration_incomplete",
                                              "reasons": ["unclassified_restoration_failure"]}]}
    def verify(root, transaction):
        calls.append("verify")
        assert (root / "current").resolve() == old
    monkeypatch.setattr(u, "recovery_inspect", inspect)
    monkeypatch.setattr(u, "_verify_restored_transaction_state", verify)
    monkeypatch.setattr(u, "_core_identity", lambda path: identity)
    return root, ident, journal, bindir, tx, calls


def test_exact_missing_interpreter_read_only(parent):
    root, ident, journal, bindir, tx, calls = parent
    before = journal.read_bytes()
    plan = runtime_reconstruction_plan(root, ident)
    assert plan["reason"] == "interpreter_missing"
    assert plan["activation_authorized"] is False
    assert plan["requires_new_generation"] is True
    assert journal.read_bytes() == before
    assert calls == ["inspect", "verify"]
    assert runtime_reconstruction_plan(root, ident) == plan
    journal.write_bytes(before + b"\n")
    assert runtime_reconstruction_plan(root, ident)["acknowledgement_sha256"] != plan["acknowledgement_sha256"]


def test_current_executable_not_eligible(parent):
    root, ident, journal, bindir, tx, calls = parent
    py = bindir / "python"
    py.unlink()
    py.symlink_to("/bin/sh")
    with pytest.raises(u.UpdateError, match="runtime_failure_not_proven"):
        runtime_reconstruction_plan(root, ident)


def test_other_failure_not_eligible(parent):
    root, ident, journal, bindir, tx, calls = parent
    tx["restoration_errors"] = ["verification"]
    journal.write_text(json.dumps(tx))
    with pytest.raises(u.UpdateError, match="failure_not_eligible"):
        runtime_reconstruction_plan(root, ident)
    assert not calls


def test_second_incomplete_parent_refused(parent, monkeypatch):
    root, ident, journal, bindir, tx, calls = parent
    monkeypatch.setattr(u, "recovery_inspect", lambda *_: {"incomplete_transactions": [{}, {}]})
    with pytest.raises(u.UpdateError, match="evidence_not_unique"):
        runtime_reconstruction_plan(root, ident)


def test_snapshot_or_package_mismatch_refused(parent, monkeypatch):
    root, ident, journal, bindir, tx, calls = parent
    monkeypatch.setattr(u, "recovery_inspect", lambda *_: {"incomplete_transactions": [
        {"id": ident, "state": "restoration_incomplete", "reasons": ["plugin_snapshot_mismatch"]}]})
    with pytest.raises(u.UpdateError, match="evidence_not_unique"):
        runtime_reconstruction_plan(root, ident)


def test_symlink_journal_refused(parent):
    root, ident, journal, bindir, tx, calls = parent
    real = journal.with_name("other.json")
    journal.rename(real)
    journal.symlink_to(real)
    with pytest.raises(u.UpdateError, match="journal_unavailable"):
        runtime_reconstruction_plan(root, ident)


def test_nonexecutable_file_plan(parent):
    root, ident, journal, bindir, tx, calls = parent
    py = bindir / "python"
    py.unlink()
    py.write_text("not executable")
    py.chmod(0o600)
    assert runtime_reconstruction_plan(root, ident)["reason"] == "interpreter_not_executable"
