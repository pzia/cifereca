"""#8762: retire expired Core rollback links, not release or journal bytes.

The original pointer is atomically replaced by a terminal receipt. Keeping
the id prevents a missing pointer from being mistaken for a legacy install.
Only the strict inventory and existing updater/package leases admit a write.
Not wired to production maintenance until the executor cutover is received.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from . import updater
from .updater_retention import WINDOW_SECONDS
from .updater_retention_inventory import (
    _FINAL, _name_id, _read_transaction_for_inspection,
    _release_receipt_proof, _release_transaction_record,
    _transaction_retention_timestamp, inspect_core_transaction_history,
)

_ALLOWED = {"partial_store_coverage", "inventory_only_no_gc_implementation"}


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _replace_pointer(release, expected, receipt):
    # Anchor the destination directory; refuse a foreign file or a changed
    # pointer. Exclusive temp creation prevents preexisting symlink writes.
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    parent = os.open(release.parent, flags)
    try:
        folder = os.open(release.name, flags, dir_fd=parent)
        try:
            name = updater.TRANSACTION_FILE
            tmp = "." + name + "." + uuid4().hex + ".tmp"
            source = os.open(name, os.O_RDONLY | os.O_NONBLOCK |
                             getattr(os, "O_NOFOLLOW", 0), dir_fd=folder)
            try:
                info = os.fstat(source)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or not 0 < info.st_size <= 4096):
                    raise ValueError("rollback_retirement_unsafe_pointer")
                with os.fdopen(source, "rb", closefd=False) as stream:
                    raw = stream.read(4097)
                if len(raw) != info.st_size or json.loads(raw) != expected:
                    raise ValueError("rollback_retirement_pointer_changed")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=folder)
                try:
                    with os.fdopen(fd, "wb", closefd=False) as stream:
                        stream.write((json.dumps(receipt, sort_keys=True) + "\n").encode())
                        stream.flush()
                        os.fsync(stream.fileno())
                finally:
                    os.close(fd)
                try:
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
            # Legacy releases with no marker retain the old previous link
            # until a dated rollback-target guard is part of the cutover.
            if (report.get("previous_requires_retirement") is True
                    and current is not None and previous is not None
                    and _name_id("release", previous.name) in candidates):
                record = _release_transaction_record(releases, current.name)
                if record is not None and record["schema"] == 2:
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
