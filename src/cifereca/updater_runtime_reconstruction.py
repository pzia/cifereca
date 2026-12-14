"""P0 #8724: read-only eligibility for a narrowly defined broken runtime.

Not a recovery engine and not an alternative to the existing preflight. The
caller of a future mutation must rederive this proof under the canonical Core
and package leases, bind it to a child transaction before activation, and
resolve the parent only after durable child evidence. No public bypass.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat

from . import updater as u


def _journal_bytes(path: Path) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or info.st_size > 128 * 1024 * 1024):
                raise u.UpdateError("recovery_parent_journal_unsafe")
            raw = stream.read(128 * 1024 * 1024 + 1)
            if len(raw) > 128 * 1024 * 1024:
                raise u.UpdateError("recovery_parent_journal_unsafe")
            return raw
    except OSError:
        raise u.UpdateError("recovery_parent_journal_unavailable") from None


def runtime_reconstruction_plan(root: Path, transaction_id: str, *, target_commit: str | None = None, target_sha256: str | None = None) -> dict:
    """Prove structural restoration and a missing/non-executable Python path.

    This plan never executes the old runtime. More complex loader failures
    require an additional isolated execution witness; never infer them from a
    stale smoke failure. Missing evidence and other incomplete transactions
    remain blocking. A plan is not authorization to install or skip recovery.
    """
    if transaction_id == 'direct':
        from .updater_direct_recovery import plan
        return plan(root, target_commit, target_sha256)
    target = None
    if target_commit is not None or target_sha256 is not None:
        from .updater_direct_recovery import _target
        target = _target(target_commit, target_sha256)
    if not re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8,24}", transaction_id):
        raise u.UpdateError("recovery_parent_id_invalid")
    store = root / "transactions"
    folder = store / transaction_id
    if (store.is_symlink() or folder.is_symlink()
            or not store.is_dir() or not folder.is_dir()):
        raise u.UpdateError("recovery_parent_store_unsafe")
    journal = folder / "transaction.json"
    raw = _journal_bytes(journal)
    try:
        parent = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise u.UpdateError("recovery_parent_journal_invalid") from None
    if (type(parent) is not dict or parent.get("schema") != u.TRANSACTION_SCHEMA
            or parent.get("id") != transaction_id
            or parent.get("state") != "restoration_incomplete"
            or parent.get("restoration_errors") != ["runtime_smoke_failed"]
            or parent.get("restoration_proof") != {"structure": "verified", "core": "failed", "plugins": "not_run"}):
        raise u.UpdateError("recovery_parent_failure_not_eligible")
    # The canonical inspector independently checks snapshot integrity, package
    # state, release-store paths, and all incomplete transactions.
    rows = u.recovery_inspect(root)["incomplete_transactions"]
    if (len(rows) != 1 or rows[0]["id"] != transaction_id
            or rows[0]["state"] != "restoration_incomplete"
            or rows[0]["reasons"] != ["unclassified_restoration_failure"]):
        raise u.UpdateError("recovery_parent_evidence_not_unique")
    if type(parent.get("core")) is not dict or type(parent.get("packages")) is not dict:
        raise u.UpdateError("recovery_parent_evidence_invalid")
    core = parent["core"]
    before = u._path_from_identity(core.get("before_current"))
    previous = u._path_from_identity(core.get("before_previous"))
    releases = root / "releases"
    if before is None or releases.is_symlink():
        raise u.UpdateError("recovery_parent_core_invalid")
    for path, key in ((before, "before_current"), (previous, "before_previous")):
        if path is not None and (path.parent != releases or path.is_symlink()
                                 or not path.is_dir() or u._core_identity(path) != core[key]):
            raise u.UpdateError("recovery_parent_core_identity_mismatch")
    u._verify_restored_transaction_state(root, parent)
    venv, bindir = before / ".venv", before / ".venv/bin"
    if any(p.is_symlink() or not p.is_dir() for p in (venv, bindir)):
        raise u.UpdateError("recovery_parent_runtime_layout_invalid")
    py = bindir / "python"
    if not py.exists():
        reason = "interpreter_missing"
    elif py.is_file() and not os.access(py, os.X_OK):
        reason = "interpreter_not_executable"
    else:
        raise u.UpdateError("recovery_parent_runtime_failure_not_proven")
    # Bind the receipt to the exact parent bytes and pointer/launcher state.
    links = {name: os.readlink(root / name) if (root / name).is_symlink() else None
             for name in ("current", "previous")}
    evidence = {"links": links, "python_link": os.readlink(py) if py.is_symlink() else None,
                "reason": reason}
    target_proof = {}
    if target is not None:
        from .updater_direct_recovery import _digest
        from .updater_reconstruction_install import _package_inventory, _quarantine_policy
        target_proof = {'target': target, 'inventory_sha256': _digest(_package_inventory(u._plugin_packages_root())),
                        'quarantine_hours': _quarantine_policy()}
        evidence.update(target_proof)
    if raw != _journal_bytes(journal):
        raise u.UpdateError("recovery_parent_evidence_changed")
    token = hashlib.sha256(b"cifereca.runtime-reconstruction/1\0" + raw + b"\0"
                           + json.dumps(evidence, sort_keys=True).encode("utf-8")).hexdigest()
    return {"ok": True, "read_only": True, "id": transaction_id,
            "reason": reason, "parent_sha256": hashlib.sha256(raw).hexdigest(),
            "acknowledgement_sha256": token, "requires_new_generation": True,
            "activation_authorized": False, **target_proof}


# The child journal embeds the exact original bytes, not a reconstruction of
# the JSON object. The caller must persist the child through the existing
# _create_update_transaction temporary-directory/rename protocol BEFORE switch.
# Parent resolution is a separate commit, never part of a rollback exception
# handler. These primitives do not install or activate anything.
_PARENT_ID = re.compile(r"\d{8}T\d{6}Z-[a-f0-9]{8,24}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")


def _require_updater_lease() -> None:
    if not getattr(u._UPDATER_LOCK_DEPTH, "count", 0):
        raise u.UpdateError("recovery_updater_lease_required")


def _checked_folder(root: Path, identifier: str) -> Path:
    if type(identifier) is not str or not _PARENT_ID.fullmatch(identifier):
        raise u.UpdateError("recovery_transaction_id_invalid")
    store = root / "transactions"
    folder = store / identifier
    if store.is_symlink() or folder.is_symlink() or not folder.is_dir():
        raise u.UpdateError("recovery_transaction_store_unsafe")
    return folder


def _read_bound_journal(root: Path, identifier: str) -> tuple[Path, bytes, dict]:
    folder = _checked_folder(root, identifier)
    raw = _journal_bytes(folder / "transaction.json")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise u.UpdateError("recovery_transaction_journal_invalid") from None
    if (type(value) is not dict or value.get("schema") != u.TRANSACTION_SCHEMA
            or value.get("id") != identifier):
        raise u.UpdateError("recovery_transaction_identity_invalid")
    return folder, raw, value


def child_binding(root: Path, parent_id: str, acknowledge: str, target_commit: str | None = None, target_sha256: str | None = None) -> tuple[dict, bytes]:
    """Re-derive exact operator plan under both canonical leases.

    Return metadata and immutable source bytes for the child transaction's
    *private temporary directory*. No journal or pointer mutation here.
    Caller must not retain this proof across a release of the package lease.
    """
    _require_updater_lease()
    if type(acknowledge) is not str or not _SHA.fullmatch(acknowledge):
        raise u.UpdateError("recovery_acknowledgement_invalid")
    with u._trusted_package_lease():
        from . import updater_direct_recovery as direct
        _, raw, parent = _read_bound_journal(root, parent_id)
        if parent.get('state') == direct.STATE:
            if target_commit is not None or target_sha256 is not None:
                raise u.UpdateError('recovery_direct_target_invalid')
            plan = direct.bound_plan(root, parent)
            plan['parent_sha256'] = hashlib.sha256(raw).hexdigest()
        else:
            plan = runtime_reconstruction_plan(root, parent_id, target_commit=target_commit, target_sha256=target_sha256)
        if not hmac.compare_digest(plan["acknowledgement_sha256"], acknowledge):
            raise u.UpdateError("recovery_parent_evidence_changed")
        _, raw, _ = _read_bound_journal(root, parent_id)
        if hashlib.sha256(raw).hexdigest() != plan["parent_sha256"]:
            raise u.UpdateError("recovery_parent_evidence_changed")
        binding = {"schema": 1, "parent_id": parent_id,
                   "parent_sha256": plan["parent_sha256"], "acknowledgement_sha256": acknowledge}
        if target_commit is not None:
            binding.update(schema=2, target=plan['target'], inventory_sha256=plan['inventory_sha256'],
                           quarantine_hours=plan['quarantine_hours'])
        return binding, raw


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_once(folder: Path, name: str, raw: bytes) -> None:
    fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT |
                 os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(folder)


def persist_original_parent(folder: Path, binding: dict, raw: bytes) -> None:
    """Write once and fsync before the child directory is published."""
    _require_updater_lease()
    if hashlib.sha256(raw).hexdigest() != binding.get("parent_sha256"):
        raise u.UpdateError("recovery_parent_evidence_changed")
    _write_once(folder, "reconstruction-parent.json", raw)


def _original_parent(folder: Path, binding: dict) -> tuple[bytes, dict]:
    base = {"schema", "parent_id", "parent_sha256", "acknowledgement_sha256"}
    target_fields = {'target', 'inventory_sha256', 'quarantine_hours'}
    if (type(binding) is not dict
            or (binding.get('schema'), set(binding)) not in ((1, base), (2, base | target_fields))
            or type(binding["parent_id"]) is not str
            or not _PARENT_ID.fullmatch(binding["parent_id"])
            or any(type(binding[k]) is not str or not _SHA.fullmatch(binding[k])
                   for k in ("parent_sha256", "acknowledgement_sha256"))):
        raise u.UpdateError("recovery_child_binding_invalid")
    if binding['schema'] == 2:
        from .updater_direct_recovery import _target
        target = binding['target']
        if (type(target) is not dict or _target(target.get('commit'), target.get('sha256')) != target
                or type(binding['inventory_sha256']) is not str or not _SHA.fullmatch(binding['inventory_sha256'])
                or type(binding['quarantine_hours']) is not int or binding['quarantine_hours'] <= 0):
            raise u.UpdateError('recovery_child_binding_invalid')
    raw = _journal_bytes(folder / "reconstruction-parent.json")
    if hashlib.sha256(raw).hexdigest() != binding["parent_sha256"]:
        raise u.UpdateError("recovery_parent_archive_mismatch")
    try:
        original = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise u.UpdateError("recovery_parent_archive_invalid") from None
    if (type(original) is not dict or original.get("id") != binding["parent_id"]
            or original.get("schema") != u.TRANSACTION_SCHEMA):
        raise u.UpdateError("recovery_parent_archive_invalid")
    from . import updater_direct_recovery as direct
    if original.get('state') == direct.STATE:
        if binding['schema'] != 1:
            raise u.UpdateError('recovery_direct_intent_invalid')
        direct.validate_intent(original)
        if original['direct_acknowledgement'] != binding['acknowledgement_sha256']:
            raise u.UpdateError('recovery_direct_intent_invalid')
        return raw, original
    if (original.get("state") != "restoration_incomplete"
            or original.get("restoration_errors") != ["runtime_smoke_failed"]
            or original.get("restoration_proof") != {"structure": "verified", "core": "failed", "plugins": "not_run"}):
        raise u.UpdateError("recovery_parent_archive_invalid")
    return raw, original


def _verify_child_structure(root: Path, child: dict, original: dict) -> Path:
    from .updater_direct_recovery import verify_child
    verify_child(original, child)
    core = child.get("core")
    if (type(core) is not dict or type(original.get("core")) is not dict
            or any(core.get(key) != original["core"].get(key)
                   for key in ("before_current", "before_previous"))):
        raise u.UpdateError("recovery_child_core_mismatch")
    after = u._path_from_identity(core.get("after"))
    before = u._path_from_identity(core.get("before_current"))
    if (after is None or before is None or after == before or after.parent != root / "releases"
            or (root / "releases").is_symlink() or after.is_symlink() or not after.is_dir()
            or u._core_identity(after) != core["after"]
            or u._symlink_target(root / "current") != after
            or u._symlink_target(root / "previous") != before):
        raise u.UpdateError("recovery_child_core_mismatch")
    parent_packages, child_packages = original.get("packages"), child.get("packages")
    if type(parent_packages) is not dict or type(child_packages) is not dict:
        raise u.UpdateError("recovery_child_package_evidence_invalid")
    for key, row in parent_packages.items():
        if (type(row) is not dict or type(row.get("before")) is not dict
                or type(child_packages.get(key)) is not dict
                or child_packages[key].get("before") != row["before"]):
            raise u.UpdateError("recovery_child_package_evidence_mismatch")
    for key, row in child_packages.items():
        if type(row) is not dict or type(row.get("after")) is not dict or u._package_identity(key) != row["after"]:
            raise u.UpdateError("recovery_child_package_state_mismatch")
    return after


def finish_child(root: Path, child_id: str) -> dict:
    """Receive an applied child under canonical locks; never restore parent.

    The caller must already have independently qualified the native staging
    and post-activation plugin smoke and saved their evidence in the child.
    No public recovery command is exposed by this primitive. Replaying after
    a crash before parent commit is safe; replay after parent commit verifies
    the exact receipt without rewriting it.
    """
    _require_updater_lease()
    with u._trusted_package_lease():
        folder, child_raw, child = _read_bound_journal(root, child_id)
        binding = child.get("runtime_reconstruction")
        raw, original = _original_parent(folder, binding)
        if child_id == binding["parent_id"] or child.get("state") != "applied":
            raise u.UpdateError("recovery_child_not_applied")
        # Never accept a generic `ok` or a structural-only proof as native.
        if child.get("recovery_qualification") != {"core": "passed", "desktop": "passed", "plugins": "passed", "preactivation": "passed"}:
            raise u.UpdateError("recovery_child_qualification_missing")
        parent_folder, parent_raw, parent = _read_bound_journal(root, binding["parent_id"])
        receipt = {"schema": 1, "child_id": child_id, "child_sha256": hashlib.sha256(child_raw).hexdigest(),
                   "parent_sha256": binding["parent_sha256"], "original_parent_preserved": True,
                   "old_runtime_restored": False}
        # New terminal state is deliberately NOT added to retention admission
        # until all history planners have been qualified. Unknown state defers GC.
        if parent.get("state") == "runtime_reconstructed":
            if parent.get("runtime_reconstruction_receipt") != receipt:
                raise u.UpdateError("recovery_parent_receipt_mismatch")
            if validate_terminal_parent(root, binding["parent_id"]) != child_id:
                raise u.UpdateError("recovery_parent_receipt_mismatch")
            if _journal_bytes(folder / "reconstruction-child-applied.json") != child_raw:
                raise u.UpdateError("recovery_child_commit_mismatch")
            expected = dict(original, state="runtime_reconstructed", runtime_reconstruction_receipt=receipt)
            if {k: v for k, v in parent.items() if k != "updated_at"} != {k: v for k, v in expected.items() if k != "updated_at"}:
                raise u.UpdateError("recovery_parent_receipt_mismatch")
            return receipt
        if parent_raw != raw:
            raise u.UpdateError("recovery_parent_evidence_changed")
        after = _verify_child_structure(root, child, original)
        if "recovery_stage" in child:
            from .updater_reconstruction_install import _verify_staged_generation
            _verify_staged_generation(root, child, fresh_smoke=True)
        else:
            smoke = u._smoke(after)
            if type(smoke) is not dict or smoke.get("core_ready") is not True or smoke.get("desktop_ready") is not True:
                raise u.UpdateError("recovery_child_runtime_unavailable")
            # Legacy experimental receipt path; new preserving-mode children
            # always use isolated native and plugin smoke above.
            applied = {"packages": {key: {"before": row["after"]}
                                    for key, row in child["packages"].items()}}
            u._smoke_restored_plugins(after, applied)
        # Package state must still match after read-only Core/plugin smoke.
        _verify_child_structure(root, child, original)
        if (_journal_bytes(folder / "transaction.json") != child_raw
                or _journal_bytes(parent_folder / "transaction.json") != raw):
            raise u.UpdateError("recovery_transaction_evidence_changed")
        # The child has been durably saved first; ensure its directory entry
        # and the transaction-store entry survive before finalizing parent.
        child_commit = folder / "reconstruction-child-applied.json"
        if child_commit.exists() or child_commit.is_symlink():
            if _journal_bytes(child_commit) != child_raw:
                raise u.UpdateError("recovery_child_commit_mismatch")
        else:
            _write_once(folder, child_commit.name, child_raw)
        _sync_directory(folder)
        _sync_directory(folder.parent)
        parent["runtime_reconstruction_receipt"] = receipt
        u._save_transaction(parent_folder, parent, "runtime_reconstructed")
        _sync_directory(parent_folder)
        return receipt


def validate_terminal_parent(root: Path, parent_id: str) -> str:
    """Validate BOTH directions of the durable receipt, without running code.

    Never trust a terminal label alone. The parent must still reference the
    immutable child commit and the child must still bind the original parent.
    Later legitimate child state transitions do not modify that commit.
    """
    _, _, parent = _read_bound_journal(root, parent_id)
    receipt = parent.get("runtime_reconstruction_receipt")
    if (parent.get("state") != "runtime_reconstructed" or type(receipt) is not dict
            or type(receipt.get("child_id")) is not str
            or receipt["child_id"] == parent_id):
        raise u.UpdateError("recovery_parent_receipt_invalid")
    child_id = receipt["child_id"]
    folder, _, child = _read_bound_journal(root, child_id)
    binding = child.get("runtime_reconstruction")
    _, original = _original_parent(folder, binding)
    if binding["parent_id"] != parent_id:
        raise u.UpdateError("recovery_parent_receipt_mismatch")
    committed_raw = _journal_bytes(folder / "reconstruction-child-applied.json")
    try:
        committed = json.loads(committed_raw)
    except (ValueError, UnicodeError, RecursionError):
        raise u.UpdateError("recovery_child_commit_invalid") from None
    if (type(committed) is not dict or committed.get("schema") != u.TRANSACTION_SCHEMA
            or committed.get("id") != child_id or committed.get("state") != "applied"
            or committed.get("runtime_reconstruction") != binding
            or committed.get("recovery_qualification") != {
                "core": "passed", "desktop": "passed", "plugins": "passed", "preactivation": "passed"}
            or child.get("state") not in {"applied", "rolled_back"}
            or child.get("core") != committed.get("core")
            or child.get("packages") != committed.get("packages")
            or child.get("recovery_stage") != committed.get("recovery_stage")):
        raise u.UpdateError("recovery_child_commit_invalid")
    from .updater_direct_recovery import verify_child
    verify_child(original, committed)
    expected_receipt = {"schema": 1, "child_id": child_id,
                        "child_sha256": hashlib.sha256(committed_raw).hexdigest(),
                        "parent_sha256": binding["parent_sha256"],
                        "original_parent_preserved": True, "old_runtime_restored": False}
    expected = dict(original, state="runtime_reconstructed", runtime_reconstruction_receipt=expected_receipt)
    if {k: v for k, v in parent.items() if k != "updated_at"} != {k: v for k, v in expected.items() if k != "updated_at"}:
        raise u.UpdateError("recovery_parent_receipt_mismatch")
    return child_id


def reconstruction_history_peer(root: Path, identifier: str, transaction: dict) -> str | None:
    """Return the other journal to pin, only after complete receipt validation.

    Callers must defer maintenance on failure. Both ends of a successful
    reconstruction remain permanently pinned, including their original
    snapshots and Core references. Ordinary transactions are unaffected.
    """
    if transaction.get("state") == "runtime_reconstructed":
        _, _, observed = _read_bound_journal(root, identifier)
        if observed != transaction:
            raise u.UpdateError("recovery_transaction_evidence_changed")
        return validate_terminal_parent(root, identifier)
    if "runtime_reconstruction" not in transaction:
        return None
    folder, _, observed = _read_bound_journal(root, identifier)
    if observed != transaction:
        raise u.UpdateError("recovery_transaction_evidence_changed")
    binding = observed["runtime_reconstruction"]
    _original_parent(folder, binding)
    parent_id = binding["parent_id"]
    if validate_terminal_parent(root, parent_id) != identifier:
        raise u.UpdateError("recovery_parent_multiple_children")
    return parent_id


def guard_pending_reconstruction(root: Path) -> None:
    """Fence generic restore until each bound pair has a valid receipt.

    Check terminal parents even when the child directory is absent. Also
    refuse multiple children claiming the same parent; a valid receipt for
    one child is not authorization for another. Ordinary journals retain
    their existing canonical preflight checks.
    """
    store = root / "transactions"
    if not store.is_dir() or store.is_symlink():
        return
    for folder in sorted(store.iterdir()):
        if folder.is_symlink() or not folder.is_dir():
            continue
        tx = u._read_transaction(folder)
        if tx.get('state') == 'recovery_intent':
            raise u.UpdateError('recovery_direct_intent_requires_explicit_resume')
        if tx.get("state") == "runtime_reconstructed":
            validate_terminal_parent(root, folder.name)
        if "runtime_reconstruction" not in tx:
            continue
        _, _, child = _read_bound_journal(root, folder.name)
        binding = child["runtime_reconstruction"]
        _original_parent(folder, binding)
        _, _, parent = _read_bound_journal(root, binding["parent_id"])
        if parent.get("state") != "runtime_reconstructed":
            raise u.UpdateError("recovery_child_requires_explicit_resume")
        if validate_terminal_parent(root, binding["parent_id"]) != folder.name:
            raise u.UpdateError("recovery_parent_multiple_children")


def resume_applied_child(root: Path, child_id: str) -> dict:
    """Explicit, idempotent reception only, not a second installer.

    The updater lease must be held by the canonical public entry point.
    Never auto-replay a prepared/applying child: the plugin writer may have
    been interrupted, and its partial effects need their own proof.
    """
    _require_updater_lease()
    with u._trusted_package_lease():
        folder, _, child = _read_bound_journal(root, child_id)
        binding = child.get("runtime_reconstruction")
        _original_parent(folder, binding)
        if child.get("state") != "applied":
            raise u.UpdateError("recovery_child_not_applied")
        parent_id = binding["parent_id"]
        _, _, parent = _read_bound_journal(root, parent_id)
        if parent.get("state") == "runtime_reconstructed":
            if validate_terminal_parent(root, parent_id) != child_id:
                raise u.UpdateError("recovery_parent_multiple_children")
            return dict(parent["runtime_reconstruction_receipt"])
        # The exact parent and child are the only unfinished operation allowed.
        for entry in sorted((root / "transactions").iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                raise u.UpdateError("recovery_transaction_store_unsafe")
            if entry.name in {parent_id, child_id}:
                continue
            tx = u._read_transaction(entry)
            if tx.get("id") != entry.name:
                raise u.UpdateError("recovery_transaction_identity_invalid")
            other_binding = tx.get("runtime_reconstruction")
            if type(other_binding) is dict and other_binding.get("parent_id") == parent_id:
                raise u.UpdateError("recovery_parent_multiple_children")
            if tx.get("state") == "runtime_reconstructed":
                validate_terminal_parent(root, entry.name)
            elif tx.get("state") not in {"applied", "rolled_back", "update_failed_restored",
                                          "reconciled_degraded", "abandoned_unrecoverable_previous"}:
                raise u.UpdateError("recovery_other_transaction_pending")
        return finish_child(root, child_id)


def delegated_recovery_retention_deferred(root: Path) -> bool:
    """Suppress DevUpdater postcommit GC only for a journal-bound recovery.

    This is not an environment-variable switch. The child already holds the
    validated inherited updater lease; the canonical current-release journal
    must attest an applying reconstruction and its exact original parent.
    Normal independent or delegated updates retain their existing policy.
    """
    if not getattr(u._UPDATER_LOCK_DEPTH, "borrowed", False):
        return False
    current = u._symlink_target(root / "current")
    if current is None:
        return False
    linked = u._transaction_for_release(root, current)
    if linked is None:
        return False
    folder, tx = linked
    if "runtime_reconstruction" not in tx:
        return False
    binding = tx["runtime_reconstruction"]
    raw, _ = _original_parent(folder, binding)
    _, parent_raw, _ = _read_bound_journal(root, binding["parent_id"])
    if (tx.get("state") != "applying" or parent_raw != raw
            or u._path_from_identity(tx.get("core", {}).get("after")) != current):
        raise u.UpdateError("recovery_retention_context_invalid")
    return True
