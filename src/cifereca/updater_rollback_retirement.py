"""#8762: retire expired Core rollback links, not release or journal bytes.

The original pointer is atomically replaced by a terminal receipt. Keeping
the id prevents a missing pointer from being mistaken for a legacy install.
Only the strict inventory and existing updater/package leases admit a write.
Not wired to production maintenance until the executor cutover is received.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import stat
from uuid import uuid4

from . import updater
from .updater_retention import WINDOW_SECONDS
from .updater_retention_plugins import (
    MAX_METADATA_BYTES, _identity as plugin_identity, _read_json_nofollow, _installed_at,
    _overlay_attested_transaction_pins, inspect_plugin_version_history,
)
from .updater_retention_cross_store import inspect_transaction_plugin_references, _version_refs
from .updater_retention_inventory import (
    _FINAL, _name_id, _read_transaction_for_inspection, _rollback_expiration,
    _release_receipt_proof, _release_transaction_record,
    _transaction_retention_timestamp, inspect_core_transaction_history,
)

_ALLOWED = {"partial_store_coverage", "inventory_only_no_gc_implementation",
            "release_ownership_unqualified"}


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _replace_pointer(release, expected, receipt, *, name=updater.TRANSACTION_FILE, limit=4096):
    # Anchor the destination directory; refuse a foreign file or a changed
    # pointer. Exclusive temp creation prevents preexisting symlink writes.
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    parent = os.open(release.parent, flags)
    try:
        folder = os.open(release.name, flags, dir_fd=parent)
        try:
            tmp = "." + name + "." + uuid4().hex + ".tmp"
            source = os.open(name, os.O_RDONLY | os.O_NONBLOCK |
                             getattr(os, "O_NOFOLLOW", 0), dir_fd=folder)
            try:
                info = os.fstat(source)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or not 0 < info.st_size <= limit):
                    raise ValueError("rollback_retirement_unsafe_pointer")
                with os.fdopen(source, "rb", closefd=False) as stream:
                    raw = stream.read(limit + 1)
                if len(raw) != info.st_size or json.loads(raw) != expected:
                    raise ValueError("rollback_retirement_pointer_changed")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=folder)
                try:
                    try:
                        with os.fdopen(fd, "wb", closefd=False) as stream:
                            stream.write((json.dumps(receipt, sort_keys=True) + "\n").encode())
                            stream.flush()
                            os.fsync(stream.fileno())
                    finally:
                        os.close(fd)
                    latest = os.stat(name, dir_fd=folder, follow_symlinks=False)
                    directory = os.stat(release.name, dir_fd=parent, follow_symlinks=False)
                    anchored = os.fstat(folder)
                    if (_identity(latest) != _identity(info)
                            or (directory.st_dev, directory.st_ino) !=
                               (anchored.st_dev, anchored.st_ino)):
                        raise ValueError("rollback_retirement_pointer_changed")
                    os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
                    os.fsync(folder)
                finally:
                    try:
                        os.unlink(tmp, dir_fd=folder)
                    except FileNotFoundError:
                        pass
            finally:
                os.close(source)
        finally:
            os.close(folder)
    finally:
        os.close(parent)


def retire_expired_core_rollback_links(root: Path, *, now: float) -> dict:
    """Retire only qualified links under both cooperative mutation leases.

    No tree is removed. Atomic pointer replacement precedes previous unlink:
    after interruption a valid receipt already fences both rollback modes.
    Re-entry re-plans against the receipt and can finish the previous unlink.
    """
    root = Path(root)
    if not root.is_dir() or any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("rollback_retirement_unsafe_root")
    with updater._exclusive_updater_lock(root):
        with updater._trusted_package_lease():
            report = inspect_core_transaction_history(root, now=now, strict_24h=True)
            plan = report.get("plan")
            if type(plan) is not dict or set(report["blockers"]) - _ALLOWED:
                raise ValueError("rollback_retirement_inventory_unqualified")
            candidates = {r["object_id"] for r in plan["objects"] if r["decision"] == "candidate"}
            releases = root / "releases"
            transactions = root / "transactions"
            if transactions.is_dir():
                for folder in transactions.iterdir():
                    tx = _read_transaction_for_inspection(folder)
                    if tx.get("state") not in _FINAL | {"runtime_reconstructed"}:
                        raise ValueError("rollback_retirement_transaction_in_progress")
            retired = 0
            if releases.is_dir():
                for release in sorted(releases.iterdir()):
                    if _name_id("release", release.name) in candidates:
                        continue  # This whole tree is an eventual GC candidate.
                    record = _release_transaction_record(releases, release.name)
                    if (record is None or record["schema"] != 1
                            or _name_id("transaction", record["id"]) not in candidates):
                        continue
                    owned, installed = _release_receipt_proof(
                        releases, release.name, require_installed_at=True)
                    tx = _read_transaction_for_inspection(transactions / record["id"])
                    finalized = _transaction_retention_timestamp(tx)
                    core = tx.get("core")
                    after = updater._path_from_identity(core.get("after")) if type(core) is dict else None
                    if (not owned or installed is None or now - installed < WINDOW_SECONDS
                            or tx.get("id") != record["id"] or tx.get("state") not in _FINAL
                            or finalized is None or now - finalized < WINDOW_SECONDS
                            or after != release
                            or "runtime_reconstruction" in tx):
                        raise ValueError("rollback_retirement_evidence_changed")
                    _replace_pointer(release, record, {
                        "schema": 2, "id": record["id"], "release": release.name,
                        "finalized_at": finalized, "expired_at": now,
                    })
                    retired += 1
            previous_removed = False
            current = updater._symlink_target(root / "current")
            previous = updater._symlink_target(root / "previous")
            # A legacy current without a journal uses the dated fallback
            # guard in rollback(). Other current releases must have a valid
            # terminal expiration receipt before removing previous.
            if (report.get("previous_requires_retirement") is True
                    and current is not None and previous is not None
                    and _name_id("release", previous.name) in candidates):
                record = _release_transaction_record(releases, current.name)
                if record is None or updater._release_rollback_expired(root, current):
                    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY |
                                 getattr(os, "O_NOFOLLOW", 0))
                    try:
                        link = os.readlink("previous", dir_fd=fd)
                        if (root / link).resolve() != previous:
                            raise ValueError("rollback_retirement_previous_changed")
                        os.unlink("previous", dir_fd=fd)
                        os.fsync(fd)
                        previous_removed = True
                    finally:
                        os.close(fd)
            return {"retired_links": retired, "previous_removed": previous_removed}


def retained_transaction_packages(root: Path, plan: dict) -> set[str]:
    """Protect whole package trees referenced by retained transactions."""
    decisions = {r["object_id"]: r["decision"] for r in plan["objects"]}
    protected_packages = set()
    transactions = root / "transactions"
    if transactions.is_dir():
        for folder in transactions.iterdir():
            tx = _read_transaction_for_inspection(folder)
            decision = decisions.get(_name_id("transaction", folder.name))
            if (tx.get("id") != folder.name or type(tx.get("packages")) is not dict
                    or decision not in ("retain", "candidate")
                    or tx.get("state") not in _FINAL | {"runtime_reconstructed"}):
                raise ValueError("plugin_rollback_retirement_transaction_unqualified")
            if decision == "retain" and not _rollback_expiration(tx):
                protected_packages.update(tx["packages"])
    return protected_packages


def retire_expired_plugin_rollback_links(root: Path, packages: Path, *, now: float) -> dict:
    """Retire only previous pointers of packages outside live transactions.

    No version tree is removed. Even a retained transaction referring to a
    different version of this package protects its complete package identity
    (including current.json). Never infer ownership from a directory name.
    """
    from .core.plugin_package_mutation_lock import package_mutation_lease
    root, packages = Path(root), Path(packages)
    if (not root.is_dir() or not packages.is_dir()
            or any(p.is_symlink() for path in (root, packages)
                   for p in (path, *path.parents))):
        raise ValueError("plugin_rollback_retirement_unsafe_root")
    with updater._exclusive_updater_lock(root):
        with package_mutation_lease(packages):
            core = inspect_core_transaction_history(root, now=now, strict_24h=True)
            plan = core.get("plan")
            if (type(plan) is not dict or set(core["blockers"]) - _ALLOWED
                    or core.get("rollback_links_requiring_retirement") != 0
                    or core.get("previous_requires_retirement") is not False):
                raise ValueError("plugin_rollback_retirement_core_unqualified")
            protected_packages = retained_transaction_packages(root, plan)
            plugin = inspect_plugin_version_history(packages, now=now, strict_24h=True)
            if set(plugin["blockers"]) - {
                "cross_store_references_unqualified", "inventory_only_no_gc_implementation",
                "plugin_version_ownership_unqualified",
            }:
                raise ValueError("plugin_rollback_retirement_inventory_unqualified")
            cross = inspect_transaction_plugin_references(
                root, plugin["plan"], core_transaction_plan=plan,
                strict_24h=True, _include_internal_resolved_refs=True,
            )
            if (set(cross["blockers"]) - {"cross_store_other_edges_unqualified",
                                         "plugin_reference_ownership_unqualified"}
                    or cross.get("retention_edges_qualified") is not True
                    or cross.get("unresolved_retained_edges") != 0
                    or type(cross.get("_resolved_retained_plugin_ids")) is not list):
                raise ValueError("plugin_rollback_retirement_references_unqualified")
            planned = _overlay_attested_transaction_pins(
                plugin["plan"], cross["_resolved_retained_plugin_ids"])
            if type(planned) is not dict:
                raise ValueError("plugin_rollback_retirement_plan_unqualified")
            candidates = {r["object_id"] for r in planned["objects"]
                          if r["decision"] == "candidate" and not r["reasons"]}
            retired = 0
            for package in sorted(packages.iterdir()):
                if package.name in protected_packages:
                    continue
                pointer = _read_json_nofollow(package / "current.json")
                previous, active = pointer.get("previous"), pointer.get("active")
                if (type(previous) is not str or previous == active
                        or plugin_identity("plugin_version", package.name + "\0" + previous)
                        not in candidates):
                    continue
                if (set(pointer) != {"active", "previous"} or
                        (active is not None and type(active) is not str)):
                    raise ValueError("plugin_rollback_retirement_pointer_unqualified")
                # The inventory has classified the exact version and retained
                # transaction edges. Revalidate the pointer at the atomic write.
                _replace_pointer(package, pointer, {
                    "active": active, "previous": None, "rollback_expired": True,
                }, name="current.json", limit=MAX_METADATA_BYTES)
                retired += 1
            return {"retired_links": retired}


def expire_terminal_rollback_dependencies(root: Path, packages: Path, *, now: float,
                                          apply: bool = True, acknowledge: str | None = None) -> dict:
    """Expire a recent *terminal* rollback if an inactive dependency has aged.

    A new update must not renew old deployment trees for another 24 hours.
    Preserve the recent journal/snapshot and all original evidence. Reuse
    the existing atomic receipt writer and the exact updater/package leases.
    No tree is deleted here; the normal executors re-plan after this receipt.
    """
    from contextlib import nullcontext
    from .core.plugin_package_mutation_lock import package_mutation_lease
    root, packages = Path(root), Path(packages)
    if (type(now) not in (int, float) or not math.isfinite(now)
            or not root.is_dir()
            or any(p.is_symlink() for path in (root, packages)
                   for p in (path, *path.parents))):
        raise ValueError("rollback_dependency_expiry_unsafe_root")
    with (updater._exclusive_updater_lock(root) if apply else nullcontext()):
        with (package_mutation_lease(packages) if apply else nullcontext()):
            core = inspect_core_transaction_history(root, now=now, strict_24h=True)
            plan = core.get("plan")
            # A receipt can break a circular historical-reference blockage.
            # Only known missing edges are tolerated here, never structural
            # inventory failures. Physical GC still requires its full gate.
            edge_blockers = {"incomplete_reference_graph",
                             "unresolved_transaction_reference",
                             "missing_transaction_snapshot"}
            if type(plan) is not dict or set(core["blockers"]) - (_ALLOWED | edge_blockers):
                raise ValueError("rollback_dependency_expiry_core_unqualified")
            protected = updater._symlink_target(root / "current")
            releases = root / "releases"
            old_core = {}
            if releases.is_dir():
                for release in releases.iterdir():
                    if release == protected:
                        continue
                    try:
                        owned, stamp = _release_receipt_proof(
                            releases, release.name, require_installed_at=True)
                    except (OSError, ValueError, UnicodeError, OverflowError):
                        continue
                    if owned and stamp is not None and now - stamp >= WINDOW_SECONDS:
                        old_core[release] = stamp
            old_plugins = {}
            # With unresolved Core edges, use only independently attested
            # inactive Core dependencies; do not infer plugin eligibility.
            if not (set(core["blockers"]) & edge_blockers):
                plugin = inspect_plugin_version_history(packages, now=now, strict_24h=True)
                if set(plugin["blockers"]) - {
                    "cross_store_references_unqualified", "inventory_only_no_gc_implementation",
                    "plugin_version_ownership_unqualified",
                }:
                    raise ValueError("rollback_dependency_expiry_plugin_unqualified")
                cross = inspect_transaction_plugin_references(
                    root, plugin["plan"], core_transaction_plan=plan, strict_24h=True)
                if cross.get("retention_edges_qualified") is not True:
                    raise ValueError("rollback_dependency_expiry_references_unqualified")
                candidates = {row["object_id"] for row in plugin["plan"]["objects"]
                              if row["decision"] == "candidate" and not row["reasons"]}
                if packages.is_dir():
                    for package in packages.iterdir():
                        for version in package.iterdir():
                            identity = plugin_identity("plugin_version", package.name + "\0" + version.name)
                            if identity not in candidates:
                                continue
                            stamp = _installed_at(_read_json_nofollow(
                                version / ".cifereca-install.json").get("installed_at"))
                            if stamp is None or now - stamp < WINDOW_SECONDS:
                                raise ValueError("rollback_dependency_expiry_evidence_changed")
                            old_plugins[identity] = stamp
            # Validate the complete set of ordinary terminal journals before
            # writing any receipt. Incomplete operations remain untouched.
            pending = []
            transactions = root / "transactions"
            for folder in sorted(transactions.iterdir()) if transactions.is_dir() else ():
                tx = _read_transaction_for_inspection(folder)
                if (tx.get("id") != folder.name
                        or tx.get("state") not in _FINAL | {"runtime_reconstructed"}):
                    raise ValueError("rollback_dependency_expiry_transaction_in_progress")
                if (_rollback_expiration(tx) or tx.get("state") not in _FINAL
                        or "runtime_reconstruction" in tx or "runtime_reconstruction_receipt" in tx
                        or "reconciliation" in tx):
                    continue
                stamp = _transaction_retention_timestamp(tx)
                if stamp is None or not 0 <= now - stamp < WINDOW_SECONDS:
                    continue
                after = updater._path_from_identity(tx["core"].get("after"))
                if after is None or after.parent != releases or not after.is_dir():
                    continue
                owned, installed = _release_receipt_proof(releases, after.name, require_installed_at=True)
                pointer = _release_transaction_record(releases, after.name)
                if (not owned or installed is None or pointer is None
                        or pointer["schema"] != 1 or pointer["id"] != folder.name):
                    continue
                _version_refs(tx)  # validate witness shape even on Core-only bootstrap
                dates = [old_core[path] for key in ("before_current", "before_previous", "after")
                         if (path := updater._path_from_identity(tx["core"].get(key))) in old_core]
                dates.extend(old_plugins[identity] for identity in _version_refs(tx) & old_plugins.keys())
                if not dates:
                    continue
                marker = {
                    "schema": 1, "reason": "dependency_age", "expired_at": now,
                    "dependency_installed_at": min(dates),
                    "original_sha256": sha256(json.dumps(
                        tx, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
                }
                updated = {**tx, "rollback_expired": marker}
                _rollback_expiration(updated)
                if len((json.dumps(updated, sort_keys=True) + "\n").encode()) > 32 * 1024 * 1024:
                    raise ValueError("rollback_dependency_expiry_receipt_too_large")
                pending.append((folder, marker))
            evidence = [(folder.name, marker["original_sha256"], marker["dependency_installed_at"])
                        for folder, marker in pending]
            digest = sha256(json.dumps([str(root), str(packages), evidence],
                                       separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            if not apply:
                return {"mode": "plan", "candidate_rollbacks": len(pending),
                        "acknowledgement_sha256": digest, "safe_to_apply": False}
            if acknowledge is not None and digest != acknowledge:
                raise ValueError("rollback_dependency_expiry_plan_changed")
            for folder, marker in pending:
                tx = _read_transaction_for_inspection(folder)
                updated = {**tx, "rollback_expired": marker}
                _rollback_expiration(updated)
                _replace_pointer(folder, tx, updated, name="transaction.json", limit=32 * 1024 * 1024)
            return {"retired_rollbacks": len(pending)}


def rollback_dependency_maintenance(root: Path, packages: Path, *,
                                    now: float | None = None, apply: bool = False,
                                    acknowledge: str | None = None) -> dict:
    """Explicit plan/apply phase before physical collection, no new GC writer."""
    import re
    import time
    root, packages = Path(root), Path(packages)
    instant = time.time() if now is None else now
    if apply and (type(acknowledge) is not str or re.fullmatch(r"[a-f0-9]{64}", acknowledge) is None):
        raise ValueError("rollback_dependency_expiry_acknowledgement_required")
    if not root.exists() and not root.is_symlink():
        digest = sha256(json.dumps([str(root), str(packages), []],
                                   separators=(",", ":")).encode()).hexdigest()
        if not apply:
            return {"mode": "plan", "candidate_rollbacks": 0,
                    "acknowledgement_sha256": digest, "safe_to_apply": False}
        if digest != acknowledge:
            raise ValueError("rollback_dependency_expiry_plan_changed")
        return {"mode": "apply", "removed": 0, "retired_rollbacks": 0}
    result = expire_terminal_rollback_dependencies(root, packages, now=instant,
                                                    apply=apply, acknowledge=acknowledge)
    if apply:
        return {"mode": "apply", "removed": 0, **result}
    return result
