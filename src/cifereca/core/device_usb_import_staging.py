"""#8188: explicit, resumable preparation of a local reader import.

Private Core composition, not a public broker or final import writer. An
existing acquisition-ledger entry records a completed private byte stage,
never a completed acquisition, placement, entitlement or provider receipt.
The final library publication/registration is intentionally not exposed yet.
"""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import stat
import sys
from secrets import token_hex
from threading import Lock
import time
from typing import Any, Callable

from ..artifact_publication import publish_artifact_file
from ..locking import InterProcessLock, LockBusyError
from ..paths import acquisition_lock_file, data_dir
from .device_usb_managed_scan import (
    UsbReaderInventory, UsbInventoryEntry, _file_stamp, snapshot_reader_entry,
)
from .device_usb_inventory_review import ReaderDocumentReview, _review_bytes


_LOG = logging.getLogger("cifereca")
# Exact existing invariant codes, not arbitrary exception messages.
_IMPORT_ERROR_CODES = frozenset({
    "reader_final_bytes_unverified",
    "reader_final_candidate_changed",
    "reader_final_candidate_missing",
    "reader_final_context_changed",
    "reader_final_directory_changed",
    "reader_final_file_unverified",
    "reader_final_independent_copy_required",
    "reader_final_journal_changed",
    "reader_final_journal_unverified",
    "reader_final_name_conflict",
    "reader_final_not_admitted",
    "reader_final_profile_unverified",
    "reader_final_review_changed",
    "reader_final_scope_changed",
    "reader_final_source_changed",
    "reader_final_stage_changed",
    "reader_final_stream_changed",
    "reader_final_temporary_unexpected",
    "reader_stage_bytes_unverified",
    "reader_stage_directory_changed",
    "reader_stage_directory_unverified",
    "reader_stage_inode_changed",
    "reader_stage_path_invalid",
    "reader_stage_root_overlap",
    "reader_stage_scope_changed",
    "reader_stream_bindings_unbounded",
    "reader_stream_bytes_unverified",
    "reader_stream_capture_interrupted",
    "reader_stream_copy_changed",
    "reader_stream_copy_incomplete",
    "reader_stream_copy_interrupted",
    "reader_stream_destination_changed",
    "reader_stream_disk_changed",
    "reader_stream_disk_unverified",
    "reader_stream_grew",
    "reader_stream_lease_unverified",
    "reader_stream_mount_unverified",
    "reader_stream_nested_mount",
    "reader_stream_residue_budget",
    "reader_stream_residue_scan_unbounded",
    "reader_stream_residue_unknown",
    "reader_stream_roots_overlap",
    "reader_stream_roots_unverified",
    "reader_stream_scope_changed",
    "reader_stream_short",
    "reader_stream_size_unavailable",
    "reader_stream_source_changed",
    "reader_stream_space_unavailable",
    "reader_stream_spool_unverified",
})


def _import_error_reason(exc: Exception) -> str:
    if (type(exc) in (ValueError, OSError) and len(exc.args) == 1
            and type(exc.args[0]) is str and exc.args[0] in _IMPORT_ERROR_CODES):
        return exc.args[0]
    if isinstance(exc, OSError):
        return "os_error"
    if isinstance(exc, ValueError):
        return "value_error"
    if isinstance(exc, RuntimeError):
        return "runtime_error"
    return "unexpected_error"


_TTL = 300
_STATUS = "reader_import_staged"
_SCHEMA = "reader-import-stage.v1"
_SUFFIX = {"epub": ".epub", "kepub": ".kepub.epub", "pdf": ".pdf"}
_DIR_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
              | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))


@dataclass(frozen=True, slots=True, repr=False)
class ReaderImportResult:
    status: str
    operation_id: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class _Plan:
    broker: Any
    service: Any
    storage: Any
    config: Any
    scope: Any
    binding: dict
    mountpoint: Path
    inventory: UsbReaderInventory
    entry: UsbInventoryEntry
    review: ReaderDocumentReview
    comparison: str
    comparison_witness: tuple[tuple, ...]
    expires_at: float
    operation_id: str
    _lock: Lock = field(default_factory=Lock, compare=False)
    _claimed: list[bool] = field(default_factory=lambda: [False], compare=False)


def _comparison(storage, identity_id, entry, review):
    """Owner-scoped hints only: even 'present' is not a fresh byte proof.

    Return a bounded, exact advisory row set so a changed candidate cannot
    inherit consent merely because its classification remains unchanged.
    """
    with storage._lock, storage._connect() as db:
        return _comparison_in_db(db, identity_id, entry, review)


def _comparison_in_db(db, identity_id, entry, review, *, excluded=""):
    rows = tuple(tuple(row) for row in db.execute(
        "SELECT p.placement_id,a.artifact_id,a.sha256,a.size,a.media_format,p.state "
        "FROM placements p JOIN artifacts a ON a.artifact_id=p.artifact_id "
        "WHERE p.identity_id=? AND a.sha256=? AND p.placement_id<>? "
        "ORDER BY p.placement_id LIMIT 33",
        (identity_id, entry.sha256, excluded),
    ).fetchall())
    if len(rows) > 32:
        return "comparison_unbounded", ()
    if rows:
        if any(row[3] != entry.size or row[4] != entry.format_hint or row[5] != "present" for row in rows):
            return "same_sha_conflict", rows
        return "same_sha_review", rows
    if review.title:
        similar = tuple(tuple(row) for row in db.execute(
            "SELECT p.placement_id,a.artifact_id,a.sha256,a.size,a.media_format,"
            "c.catalog_entry_id,c.title FROM catalog_entries c JOIN placements p "
            "ON p.placement_id=c.placement_id AND p.artifact_id=c.artifact_id "
            "JOIN artifacts a ON a.artifact_id=p.artifact_id "
            "WHERE p.identity_id=? AND c.identity_id=? AND p.state='present' "
            "AND c.title=? COLLATE NOCASE AND a.sha256<>? "
            "ORDER BY p.placement_id,c.catalog_entry_id LIMIT 33",
            (identity_id, identity_id, review.title, entry.sha256),
        ).fetchall())
        if len(similar) > 32:
            return "comparison_unbounded", ()
        if similar:
            return "same_title_review", similar
    return "no_match_observed", ()


def _source(plan):
    return dict(identity_id=plan.inventory.identity_id,
                device_id=plan.inventory.device_id,
                fingerprint=plan.inventory.fingerprint,
                relative_path=plan.entry.relative_path,
                sha256=plan.entry.sha256, size=plan.entry.size,
                format_hint=plan.entry.format_hint,
                observed_format=plan.review.observed_format,
                protection=plan.review.protection)


def _stable(inventory, entry):
    # Stable across a freshly attested reconnect, not across changed bytes,
    # path, owner, binding or declared format. No pathname built from IDs.
    coordinates = (inventory.identity_id, inventory.device_id,
                   inventory.fingerprint, entry.relative_path, entry.sha256,
                   entry.size, entry.format_hint)
    return "manual-reader:" + sha256(json.dumps(coordinates, ensure_ascii=True,
                                                separators=(",", ":")).encode()).hexdigest()


def _current(plan):
    try:
        return (time.monotonic() < plan.expires_at
                and plan.broker.service is plan.service
                and plan.service.storage is plan.storage
                and plan.service.config is plan.config
                and plan.scope.binding == plan.binding
                and plan.broker._current(plan.scope) is True
                and plan.broker._mount_attested(
                    plan.scope, plan.mountpoint, mount_key=plan.inventory.mount_key[2:]) is True)
    except Exception:
        return False


def prepare_reader_import(broker, *, identity_id: str, device_id: str,
                          mountpoint: Path, inventory: UsbReaderInventory,
                          entry: UsbInventoryEntry, _allow_stream=False) -> _Plan | None:
    """Worker-only, read-only. Retain this exact plan for separate UI consent."""
    if (not sys.platform.startswith("linux") or not hasattr(os, "O_NOFOLLOW")
            or type(inventory) is not UsbReaderInventory or type(entry) is not UsbInventoryEntry
            or inventory.identity_id != identity_id or inventory.device_id != device_id):
        return None
    try:
        service = broker.service
        scope = broker._scope(identity_id, device_id)
        if scope is None or not broker._mount_attested(scope, mountpoint,
                                                        mount_key=inventory.mount_key[2:]):
            return None
        binding = deepcopy(scope.binding)
        from .device_usb_import_stream import _open_reader_stream, _reader_stream_size
        from .device_usb_inventory_review import _review_epub_stream
        if _allow_stream and _reader_stream_size(entry.size, entry.format_hint):
            with _open_reader_stream(broker, scope, mountpoint, inventory, entry) as content:
                review = _review_epub_stream(content.stream, entry.format_hint)
                if not content.current():
                    return None
        else:
            content = snapshot_reader_entry(identity_id=identity_id, binding=binding,
                mountpoint=mountpoint, inventory=inventory, entry=entry)
            if content is None:
                return None
            review = _review_bytes(content, entry.format_hint)
        # Raw protected bytes / tokens are not admitted. PDF protection and
        # KEPUB semantics remain explicitly uncertain; stage is not import.
        if (entry.format_hint not in _SUFFIX or review.status != "review"
                or review.protection == "reported"):
            return None
        comparison, witness = _comparison(service.storage, identity_id, entry, review)
        plan = _Plan(broker, service, service.storage, service.config, scope,
                     binding, mountpoint, inventory, entry, review,
                     comparison, witness, time.monotonic() + _TTL,
                     _stable(inventory, entry))
        return plan if _current(plan) else None
    except Exception:
        return None


def _private_dir(path: Path, *, private: bool = True):
    """Open every component without following links; check owned endpoint."""
    if not path.is_absolute() or path == Path("/") or ".." in path.parts:
        raise ValueError("reader_stage_path_invalid")
    fd = os.open("/", _DIR_FLAGS)
    try:
        for name in path.parts[1:]:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or info.st_mode & (0o077 if private else 0o022)):
            raise ValueError("reader_stage_directory_unverified")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _same_directory(path, fd):
    try:
        other = _private_dir(path)
        try:
            left, right = os.fstat(fd), os.fstat(other)
            return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)
        finally:
            os.close(other)
    except (OSError, ValueError):
        return False


def _overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def _stage_root(plan, *, stream=None):
    # Reuse the existing acquisition-work area, outside both source and
    # canonical library. The app-owned data directory must already exist.
    base = data_dir(create=False)
    # Do not call LibraryService.library_dir(): it may materialize a library
    # directory. Reuse the read-only configured-roots guard used by the broker.
    from .library_audit_roots import configured_identity_roots
    roots = []
    for owner in plan.config.identities():
        owner_id = owner["id"]
        roots.extend(configured_identity_roots(plan.config, owner_id)[owner_id])
    if (not base.is_absolute() or base.resolve(strict=True) != base
            or _overlaps(base, plan.mountpoint)
            or _overlaps(base, plan.scope.identity_root)
            or any(not isinstance(root, Path) or not root.is_absolute()
                   or _overlaps(base, root) or _overlaps(base, root.resolve())
                   for root in roots)):
        raise ValueError("reader_stage_root_overlap")
    fd = _private_dir(base, private=False)
    try:
        for name in ("acquisition-work", "reader-import"):
            if stream is not None:
                stream.check_destination(fd, library=False)
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
                os.fsync(fd)
            except FileExistsError:
                pass
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            try:
                st = os.fstat(child)
                # Legacy acquisition-work may be 0755. Only the new private
                # reader-import subtree must have no group/other access.
                if (st.st_uid != os.geteuid() or st.st_mode & (0o077 if name == "reader-import" else 0o022)):
                    raise ValueError("reader_stage_directory_unverified")
            except BaseException:
                os.close(child)
                raise
            os.close(fd)
            fd = child
        root = base / "acquisition-work" / "reader-import"
        if not _same_directory(root, fd):
            raise ValueError("reader_stage_directory_changed")
        return root
    finally:
        os.close(fd)


def _verified_stage(directory, name, entry):
    """No adoption of an existing name; callers compare the journaled pin."""
    from .device_usb_import_stream import _hash_exact
    fd = _private_dir(directory)
    try:
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                          dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                    or before.st_mode & 0o077 or before.st_nlink != 1
                    or before.st_size != entry.size):
                raise ValueError("reader_stage_bytes_unverified")
            digest = _hash_exact(stream, entry.size)
            after = os.fstat(stream.fileno())
            named = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (digest != entry.sha256
                    or _file_stamp(before) != _file_stamp(after)
                    or _file_stamp(after) != _file_stamp(named)
                    or named.st_nlink != 1 or not _same_directory(directory, fd)):
                raise ValueError("reader_stage_bytes_unverified")
            return list(_file_stamp(named))
    finally:
        os.close(fd)


def _stage_metadata(plan, stage_root, path, pin):
    return dict(schema=_SCHEMA, source=_source(plan),
                stage_directory=path.parent.name, stage_name=path.name,
                stage_root=str(stage_root), pin=pin)


def _receipt_matches(plan, row, stage_root):
    if (type(row) is not dict or row.get("acquisition_id") != plan.operation_id
            or row.get("identity_id") != plan.inventory.identity_id
            or row.get("provider_id") != "manual" or row.get("credential_id") != "manual"
            or row.get("item_id") != plan.entry.sha256 or row.get("account_id") is not None
            or row.get("entitlement_id") is not None or row.get("artifact_id") is not None
            or row.get("strategy") != "manual_reader_stage" or row.get("executor") != "core"
            or row.get("status") != _STATUS):
        return False
    metadata = row.get("metadata")
    if type(metadata) is not dict or metadata.get("schema") != _SCHEMA:
        return False
    directory = metadata.get("stage_directory")
    name = "source" + _SUFFIX[plan.entry.format_hint]
    if (type(directory) is not str or not directory.startswith("stage-")
            or len(directory) != 38
            or any(c not in "0123456789abcdef" for c in directory[6:])
            or metadata.get("stage_name") != name):
        return False
    path = stage_root / directory / name
    try:
        pin = _verified_stage(path.parent, name, plan.entry)
        return metadata == _stage_metadata(plan, stage_root, path, pin)
    except (OSError, ValueError):
        return False


def _new_stage(plan, stage_root, content, current):
    from .device_usb_import_stream import _ReaderStream
    root_fd = _private_dir(stage_root)
    fd = None
    try:
        if type(content) is _ReaderStream:
            content.check_destination(root_fd, library=False)
            content.check_space(1, 1)
        if not current() or not _same_directory(stage_root, root_fd):
            raise ValueError("reader_stage_scope_changed")
        directory_name = "stage-" + token_hex(16)
        # Exclusive name creation under the pinned parent; never reuse an
        # unjournaled staging directory (even one with identical content).
        os.mkdir(directory_name, 0o700, dir_fd=root_fd)
        os.fsync(root_fd)
        directory = stage_root / directory_name
        fd = os.open(directory_name, _DIR_FLAGS, dir_fd=root_fd)
        name = "source" + _SUFFIX[plan.entry.format_hint]
        if not current() or not _same_directory(directory, fd):
            raise ValueError("reader_stage_scope_changed")
        if type(content) is _ReaderStream:
            content.check_destination(fd, library=False)
            content.check_space(1, 1)
        file_fd = os.open("source.part", os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                          os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
        with os.fdopen(file_fd, "wb") as stream:
            if type(content) is _ReaderStream:
                content.copy(stream, current)
            else:
                stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            written = os.fstat(stream.fileno())
        if not current() or not _same_directory(directory, fd):
            raise ValueError("reader_stage_scope_changed")
        # Existing no-overwrite writer, pinned to the private directory FD.
        # Never pass accept_identical=True: equal bytes alone are not a receipt.
        pinned = Path(f"/proc/self/fd/{fd}")
        publish_artifact_file(pinned / "source.part", pinned / name,
                              overwrite=False, accept_identical=False)
        part = os.stat("source.part", dir_fd=fd, follow_symlinks=False)
        target = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if ((part.st_dev, part.st_ino) != (written.st_dev, written.st_ino)
                or (target.st_dev, target.st_ino) != (written.st_dev, written.st_ino)):
            raise ValueError("reader_stage_inode_changed")
        # Only the temporary name created by this invocation, not USB bytes.
        os.unlink("source.part", dir_fd=fd)
        os.fsync(fd)
        if not _same_directory(directory, fd) or not _same_directory(stage_root, root_fd):
            raise ValueError("reader_stage_directory_changed")
        os.fsync(root_fd)
        path = directory / name
        pin = _verified_stage(directory, name, plan.entry)
        if (pin[:2] != [written.st_dev, written.st_ino]
                or not _same_directory(directory, fd)):
            raise ValueError("reader_stage_inode_changed")
        return path, pin
    finally:
        if fd is not None:
            os.close(fd)
        os.close(root_fd)


def admit_reader_import(plan: _Plan, *, confirmed: bool,
                        keep_distinct: bool = False,
                        cancelled: Callable[[], bool] | None = None,
                        _final_context=None):
    """Capture one exact second click; final mode needs trusted admission guards.

    The default only stages bytes. The trusted broker composes final publication
    under the same lease and supplies separate memory/physical and SQL guards.
    """
    if (type(plan) is not _Plan or confirmed is not True or type(keep_distinct) is not bool
            or (cancelled is not None and not callable(cancelled))
            or plan.comparison in ("same_sha_review", "same_sha_conflict", "comparison_unbounded")
            or (plan.comparison == "same_title_review" and not keep_distinct)
            or (_final_context is None and not _current(plan))
            or (_final_context is not None and not _final_context[0]())):
        return None
    with plan._lock:
        if plan._claimed[0]:
            return None
        plan._claimed[0] = True
    once = Lock()
    used = False

    def execute(outcome, mark_phase):
        nonlocal used
        publication_committed = False
        with once:
            if used:
                return outcome("consent_consumed")
            used = True
        try:
            mark_phase("initial_scope")
            if _final_context is not None:
                with plan.storage._lock, plan.storage._connect() as db:
                    if not _final_context[0]() or _final_context[1](db) is not True:
                        return outcome("scope_changed")
            mark_phase("lease")
            with (InterProcessLock(acquisition_lock_file(), reentrant=True, consumer=True) as lease,
                  ExitStack() as resources):
                def current():
                    return (lease.consumer_current() and _current(plan)
                            and (cancelled is None or cancelled() is False)
                            and (_final_context is None or _final_context[0]()))
                mark_phase("scope")
                if not current():
                    return outcome("scope_changed")
                # Same SHA/title classification must still match the exact
                # diff the user confirmed, under the canonical lease.
                mark_phase("comparison")
                if _comparison(plan.storage, plan.inventory.identity_id,
                               plan.entry, plan.review) != (plan.comparison, plan.comparison_witness):
                    return outcome("comparison_changed")
                from .device_usb_import_stream import _ReaderStream, _open_reader_stream, _reader_stream_size
                from .device_usb_inventory_review import _review_epub_stream
                mark_phase("source")
                if _final_context is not None and _reader_stream_size(plan.entry.size, plan.entry.format_hint):
                    if not _final_context[2]():
                        return outcome("scope_changed")
                    mark_phase("stream")
                    content = resources.enter_context(_open_reader_stream(
                        plan.broker, plan.scope, plan.mountpoint, plan.inventory, plan.entry,
                        lease=lease, current=current,
                    ))
                    mark_phase("source_review")
                    review = _review_epub_stream(content.stream, plan.entry.format_hint)
                    if not content.current():
                        return outcome("source_changed")
                else:
                    content = snapshot_reader_entry(identity_id=plan.inventory.identity_id,
                        binding=plan.binding, mountpoint=plan.mountpoint,
                        inventory=plan.inventory, entry=plan.entry)
                    if content is None:
                        return outcome("source_changed")
                    mark_phase("source_review")
                    review = _review_bytes(content, plan.entry.format_hint)
                if review != plan.review or not current():
                    return outcome("source_changed")
                def finish(root, staged_status):
                    nonlocal publication_committed
                    if _final_context is None:
                        mark_phase("stage_complete")
                        return outcome(staged_status, plan.operation_id)
                    mark_phase("finalization")
                    from .device_usb_import_finalization import finalize_staged_reader_import
                    memory, sql, physical = _final_context
                    result = finalize_staged_reader_import(plan, stage_root=root, content=content,
                        shared_lock=lease, context_current=physical, transaction_guard=sql)
                    publication_committed = True
                    mark_phase("projection")
                    # The atomic B commit is now durable. Catalogue projection is
                    # separate and may be repaired by the existing local scan;
                    # never report a failed import or retry B on projection error.
                    from .device_usb_import_finalization import reader_import_visible
                    suffix = _SUFFIX[plan.entry.format_hint]
                    target = plan.scope.identity_root / "manual" / (
                        "reader-import-v1-" + plan.operation_id.split(":", 1)[1] + suffix)
                    try:
                        if (not current() or not physical()
                                or not reader_import_visible(plan.storage, target, plan.operation_id)):
                            return outcome("published_projection_pending", plan.operation_id)
                        indexed = plan.service.catalog_index_path(target, identity_id=plan.inventory.identity_id)
                        if type(indexed) is not dict or indexed.get("status") != "indexed" or indexed.get("artifact_id") != result.artifact_id:
                            return outcome("published_projection_pending", plan.operation_id)
                    except Exception as exc:
                        return outcome("published_projection_pending", plan.operation_id,
                                       reason=_import_error_reason(exc))
                    return outcome("published" if result.changed else "already_published", plan.operation_id)
                mark_phase("prestage_scope")
                if _final_context is not None:
                    with plan.storage._lock, plan.storage._connect() as db:
                        if not _final_context[0]() or _final_context[1](db) is not True:
                            return outcome("scope_changed")
                if not current() or (_final_context is not None and not _final_context[2]()):
                    return outcome("scope_changed")
                mark_phase("stage_root")
                root = _stage_root(plan, stream=content) if type(content) is _ReaderStream else _stage_root(plan)
                mark_phase("receipt_read")
                row = plan.storage.acquisition_get(plan.operation_id)
                if row is not None:
                    mark_phase("receipt_verify")
                    if (_final_context is not None and row.get("status") in ("reader_import_prepared", "reader_import_ready")
                            and current()):
                        return finish(root, "stage_reused")
                    if not _receipt_matches(plan, row, root) or not current():
                        return outcome("reconciliation_required", reason="receipt_or_context_changed")
                    return finish(root, "stage_reused")
                mark_phase("stage_write")
                path, pin = _new_stage(plan, root, content, current)
                if not current():
                    # No receipt/adoption for interrupted pre-journal bytes.
                    # Leave private residue for explicit reconciliation.
                    return outcome("reconciliation_required", reason="context_changed")
                metadata = _stage_metadata(plan, root, path, pin)
                mark_phase("receipt_write")
                plan.storage.acquisition_put(dict(acquisition_id=plan.operation_id,
                    provider_id="manual", credential_id="manual", account_id=None,
                    entitlement_id=None, identity_id=plan.inventory.identity_id,
                    item_id=plan.entry.sha256, status=_STATUS,
                    strategy="manual_reader_stage", executor="core", metadata=metadata),
                    insert_only=True)
                mark_phase("receipt_readback")
                row = plan.storage.acquisition_get(plan.operation_id)
                if (not _receipt_matches(plan, row, root) or row.get("metadata") != metadata
                        or not current()):
                    return outcome("reconciliation_required", reason="receipt_or_context_changed")
                return finish(root, "staged")
        except LockBusyError:
            return outcome("busy", reason="lock_busy")
        except Exception as exc:
            # Storage failure must never fall back to another writer.
            reason = _import_error_reason(exc)
            if publication_committed:
                return outcome("published_projection_pending", plan.operation_id, reason=reason)
            return outcome("reconciliation_required", reason=reason)

    def work():
        # Invocation-local diagnostics (including concurrent/repeated calls).
        # Emit once after the lease/resources have exited, independently of GTK.
        phase = "consent"
        detail = "status"

        def mark_phase(value):
            nonlocal phase
            phase = value

        def outcome(status, operation_id=None, *, reason="status"):
            nonlocal detail
            detail = reason
            return ReaderImportResult(status, operation_id)

        result = execute(outcome, mark_phase)
        _LOG.info("reader-import phase=%s verdict=%s reason=%s", phase, result.status, detail)
        return result
    return work
