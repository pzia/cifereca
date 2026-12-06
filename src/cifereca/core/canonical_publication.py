"""#3171: post-acquisition canonical publication; NO provider/network I/O.

A transaction writes the final content-addressed Artifact, per-profile
Placement, exact SourceReference and independent provider/ADEPT OriginLinks.
Only a Core executor with an already-admitted download may call this.
The receipt is an input from *completed* acquisition, never inferred from
right inventory, filename, ISBN, matching SHA or a different profile.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
from dataclasses import dataclass
from typing import Callable
import hashlib
import json
import os
from pathlib import Path
import stat
import sqlite3
import time

from .source_convergence import SourceKey
from ..catalog import LocalCatalog
from ..plugin_api.provider_rights_observation import (
    ProviderRightObservation, ProviderRightsSnapshot,
)


def _stable(prefix: str, *values: str) -> str:
    return prefix + ":" + hashlib.sha256(
        json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _same_file(path: Path, before: os.stat_result) -> bool:
    try:
        after = os.stat(path, follow_symlinks=False)
        return stat.S_ISREG(after.st_mode) and all(
            getattr(before, key) == getattr(after, key)
            for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        )
    except OSError:
        return False


def _physical_target(path: Path, root: Path, directory: str) -> Path:
    # Core passes the configured library root. Symlinks within a profile
    # cannot borrow a physical copy from another profile or outside the root.
    if not directory or directory in {".", ".."} or "/" in directory or "\\" in directory:
        raise ValueError("invalid_canonical_profile_directory")
    root_alias = Path(os.path.abspath(root.expanduser()))
    physical = Path(os.path.abspath(path.expanduser()))
    root_resolved = root_alias.resolve()
    for anchor in (root_alias, root_resolved):
        try:
            relative = physical.relative_to(anchor)
            break
        except ValueError:
            continue
    else:
        raise ValueError("canonical_path_outside_library")
    if len(relative.parts) < 2 or relative.parts[0] != directory:
        raise ValueError("canonical_profile_path_mismatch")
    current = anchor
    for component in relative.parts:
        current = current / component
        if current.is_symlink():
            raise ValueError("canonical_profile_symlink")
    resolved_path = physical.resolve(strict=True)
    if not resolved_path.is_relative_to(root_resolved / directory):
        raise ValueError("canonical_profile_path_mismatch")
    return resolved_path


@dataclass(frozen=True, slots=True)
class PublicationResult:
    artifact_id: str
    placement_id: str
    source_reference_id: str
    origin_link_ids: tuple[str, ...]
    changed: bool


@contextmanager
def _canonical_write_transaction(storage):
    """Durable handoff/B commit; preserve the caller's WAL configuration."""
    with storage._lock:
        db = storage._connect()
        if db.in_transaction:
            raise ValueError("canonical_write_nested_transaction")
        previous = db.execute("PRAGMA synchronous").fetchone()[0]
        try:
            # A completed receipt may release a one-use fence, and the B
            # commit permits staging cleanup. Neither may rely on NORMAL
            # WAL durability against power loss.
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.execute(f"PRAGMA synchronous={int(previous)}")


def _publication_consumer(publish):
    """Acquire the ordinary library lease even for direct Core B calls."""
    @wraps(publish)
    def guarded(*args, **kwargs):
        from ..locking import InterProcessLock, LockBusyError
        from ..paths import acquisition_lock_file

        lease = InterProcessLock(acquisition_lock_file(), reentrant=True, consumer=True)
        try:
            lease.acquire()
        except LockBusyError:
            raise ValueError("canonical_publication_busy") from None
        try:
            previous = kwargs.get("context_current")
            if previous is not None and not callable(previous):
                raise ValueError("canonical_invalid_epoch_guard")

            def current():
                return lease.consumer_current() and (previous is None or previous() is True)

            kwargs["context_current"] = current
            return publish(*args, **kwargs)
        finally:
            lease.release()
    return guarded


@_publication_consumer
def publish_completed_acquisition(
    storage,
    *,
    library_root: Path,
    path: Path,
    source: SourceKey,
    snapshot: ProviderRightsSnapshot,
    final_sha256: str,
    delivery_receipt_ref: str,
    adept_receipt_ref: str = "",
    context_current: Callable[[], bool] | None = None,
    transaction_guard: Callable[[sqlite3.Connection], bool] | None = None,
    expected_source_policy_revision: str | None = None,
    explicitly_confirmed_once: bool = False,
    explicit_entitlement_id: str | None = None,
    explicit_offer_id: str | None = None,
    explicit_staged_path: Path | None = None,
) -> PublicationResult:
    """Publish an *already completed* authorized acquisition into schema v14.

    The caller must retain the exclusive Sync/acquisition lock and independently
    revalidate account/session/epoch, offer, consent, final ADEPT result and
    proof that delivery_receipt_ref belongs to this exact source. This writer
    never dispatches acquisition or invents those authorizations. Its own
    guards check exact positive provider scope, connected owner, physical
    profile bytes, and SQLite atomicity; no legacy backup_items writes.
    """
    if (type(source) is not SourceKey or type(snapshot) is not ProviderRightsSnapshot
            or snapshot.scope != source.scope or snapshot.branch != source.branch):
        raise ValueError("canonical_source_scope_mismatch")
    row: ProviderRightObservation | None = snapshot.exact(
        source.edition_id, source.right_id, source.kind,
    )
    if (row is None or not row.provider_attested
            or (row.state != "active" and row.delivery != "available")
            or snapshot.status not in ("success", "partial")):
        raise ValueError("canonical_active_provider_right_required")
    # The v2 source-wide ON grant authorizes considering deliverable resources,
    # not every descriptive right marked "active". A canonical receipt cannot
    # turn an unknown/refused/archived delivery into a positive offer. Legacy
    # callers with no v2 policy revision retain their bounded compatibility
    # route until their admission contract is migrated.
    if expected_source_policy_revision is not None and not row.delivery_attested:
        raise ValueError("canonical_source_delivery_offer_required")
    if (type(delivery_receipt_ref) is not str
            or not delivery_receipt_ref or delivery_receipt_ref == row.evidence_ref
            or len(delivery_receipt_ref) > 1024
            or any(c in delivery_receipt_ref for c in "\x00\r\n")
            or type(adept_receipt_ref) is not str
            or len(adept_receipt_ref) > 1024
            or any(c in adept_receipt_ref for c in "\x00\r\n")):
        raise ValueError("canonical_completed_delivery_receipt_required")
    if (type(final_sha256) is not str or len(final_sha256) != 64
            or any(c not in "0123456789abcdef" for c in final_sha256)):
        raise ValueError("canonical_final_sha_invalid")
    if not isinstance(library_root, Path) or not isinstance(path, Path):
        raise ValueError("canonical_path_invalid")
    if context_current is not None and not callable(context_current):
        raise ValueError("canonical_invalid_epoch_guard")
    if transaction_guard is not None and not callable(transaction_guard):
        raise ValueError("canonical_invalid_transaction_guard")
    # Only the explicitly selected offer and its Core-owned completed
    # stage can admit one-shot B. The retired entitlement keyword is a
    # fail-closed compatibility input, not a second admission mode.
    if (type(explicitly_confirmed_once) is not bool
            or explicit_entitlement_id is not None
            or (not explicitly_confirmed_once and (
                explicit_offer_id is not None or explicit_staged_path is not None))
            or (explicitly_confirmed_once and (
                transaction_guard is None
                or expected_source_policy_revision is not None
                or type(explicit_offer_id) is not str
                or not explicit_offer_id
                or len(explicit_offer_id) > 256
                or any(ord(ch) < 32 for ch in explicit_offer_id)
                or not isinstance(explicit_staged_path, Path)
                or not explicit_staged_path.is_absolute()))):
        raise ValueError("canonical_explicit_transaction_guard_required")
    if explicitly_confirmed_once and (
            source.kind != "purchase" or not row.delivery_attested
            or row.delivery_offer_id != explicit_offer_id):
        raise ValueError("canonical_explicit_selected_offer_unattested")

    if storage._connect().in_transaction:
        raise ValueError("canonical_write_nested_transaction")

    # This is non-authoritative preliminary I/O. The authoritative owner
    # binding and file identity are rechecked *inside* the SQL transaction.
    try:
        identities = storage.identities()
        known = [i for i in identities if i.get("identity_id") == source.scope.identity_id]
        if len(known) != 1:
            raise ValueError("canonical_profile_unknown")
        directory = known[0].get("directory_name")
        if type(directory) is not str:
            raise ValueError("canonical_profile_unknown")
        target = _physical_target(path, library_root, directory)
        fmt = LocalCatalog._media_format(target)
        if fmt not in ("epub", "kepub", "pdf"):
            raise ValueError("canonical_final_format_unsupported")
        before = os.stat(target, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("canonical_file_not_regular")
        valid, reason = LocalCatalog._validate(target, fmt)
        if not valid:
            raise ValueError("canonical_final_file_invalid:" + str(reason))
        if LocalCatalog.sha256(target) != final_sha256 or not _same_file(target, before):
            raise ValueError("canonical_final_sha_mismatch")
    except OSError as exc:
        raise ValueError("canonical_final_file_unavailable") from exc

    scope = source.scope
    artifact_id = "sha256:" + final_sha256
    source_id = _stable(
        "source", scope.identity_id, scope.provider_id, scope.credential_id,
        scope.account_id, source.branch, source.edition_id, source.right_id,
        source.kind,
    )
    placement_id = _stable("placement", str(target))
    origin_specs = [
        ("provider", delivery_receipt_ref),
        *([("adept", adept_receipt_ref)] if adept_receipt_ref else []),
    ]
    origin_ids = tuple(
        _stable("origin", kind, scope.identity_id, artifact_id, source_id, proof)
        for kind, proof in origin_specs
    )
    now = int(time.time())
    changed = False
    with _canonical_write_transaction(storage) as db:
        if context_current is not None and context_current() is not True:
            raise ValueError("canonical_publisher_context_rebound")
        # Revocation of the source's inventory switch is also a hard fence
        # for final B publication. Recheck the durable value in THIS SQLite
        # transaction, after the file hash and before any canonical writes.
        # A legacy per-right/auto consent may remain ON after the source was
        # disabled; neither it nor a stale in-memory service flag can bypass
        # this switch. A missing preference retains the legacy default.
        from .source_auto_consent_bridge import _source_id
        from .source_enablement import source_enabled
        enabled = db.execute(
            "SELECT value FROM metadata WHERE key=?",
            ("sync.source.enabled." + _source_id(scope),),
        ).fetchone()
        if not source_enabled(enabled[0] if enabled else None):
            raise ValueError("canonical_publisher_source_disabled")
        # The Core policy guard uses THIS connection, never Storage methods
        # that would re-enter its non-recursive lock. Recheck after hashing.
        from .source_sync_consent import policy_in_transaction
        # A caller cannot silently downgrade a configured source-wide policy
        # to the legacy, revision-less publication path. Check the exact
        # persisted policy in the same write transaction on *every* B commit.
        # Only an entirely unset policy may use the historical route.
        policy = policy_in_transaction(db, scope)
        if policy.configured and expected_source_policy_revision is None:
            if (not explicitly_confirmed_once or policy.mode == "invalid"):
                raise ValueError("canonical_source_policy_revision_required")
        if expected_source_policy_revision is not None:
            if (type(expected_source_policy_revision) is not str
                    or len(expected_source_policy_revision) != 32
                    or any(ch not in "0123456789abcdef"
                           for ch in expected_source_policy_revision)):
                raise ValueError("canonical_source_policy_revision_invalid")
            if (policy.mode != "on"
                    or policy.revision != expected_source_policy_revision):
                raise ValueError("canonical_source_policy_revoked")
        if explicitly_confirmed_once:
            # The Core-completed delivery was staged only AFTER GET and
            # physical inspection. Check the exact offer, source, bytes and
            # receipts in this transaction; a historical entitlement has
            # no publication authority.
            from .explicit_selected_offer_stage import (
                selected_offer_stage_current_in_transaction,
            )
            if not selected_offer_stage_current_in_transaction(
                db, source, offer_id=explicit_offer_id,
                path=explicit_staged_path, final_sha256=final_sha256,
                delivery_receipt_ref=delivery_receipt_ref,
                adept_receipt_ref=adept_receipt_ref,
            ):
                raise ValueError("canonical_explicit_offer_stage_unproven")
        if transaction_guard is not None and transaction_guard(db) is not True:
            raise ValueError("canonical_publication_policy_changed")
        # Do not rely on a caller's old account-to-credential binding.
        connections = db.execute(
            "SELECT connection_id,identity_id,enabled FROM provider_connections "
            "WHERE provider_id=? AND credential_id=? LIMIT 2",
            (scope.provider_id, scope.credential_id),
        ).fetchall()
        registered_profile = db.execute(
            "SELECT directory_name FROM identities WHERE identity_id=?",
            (scope.identity_id,),
        ).fetchone()
        if (len(connections) != 1
                or connections[0][1:] != (scope.identity_id, 1)
                or registered_profile != (directory,)):
            raise ValueError("canonical_connection_or_profile_rebound")
        # A legacy/imported SQLite registry can contain two identities that
        # resolve to the very same physical library directory. The checked
        # file hash does not make that shared path safe for either profile.
        if db.execute(
            "SELECT 1 FROM identities WHERE directory_name=? "
            "AND identity_id<>? LIMIT 1",
            (directory, scope.identity_id),
        ).fetchone() is not None:
            raise ValueError("canonical_profile_directory_ambiguous")
        # An authenticated credential may serve several borrower IDs.
        # Require one exact registered account, not a credential-only match
        # or an opportunistic first item. Upstream primary '' is legal.
        # A credential may expose a large borrower roster. The publisher
        # must admit only the exact account and never materialize every other
        # borrower's identifier inside its write transaction.
        account_rows = db.execute(
            "SELECT 1 FROM provider_accounts "
            "WHERE connection_id=? AND identity_id=? AND provider_id=? "
            "AND credential_id=? AND account_id=? LIMIT 2",
            (connections[0][0], scope.identity_id, scope.provider_id,
             scope.credential_id, scope.account_id),
        ).fetchall()
        if len(account_rows) != 1:
            raise ValueError("canonical_account_not_registered")
        if not _same_file(target, before):
            raise ValueError("canonical_final_file_changed")

        artifact = db.execute(
            "SELECT sha256,size,media_format,metadata_json FROM artifacts WHERE artifact_id=?",
            (artifact_id,),
        ).fetchone()
        if artifact is None:
            db.execute(
                "INSERT INTO artifacts(artifact_id,sha256,size,media_format,"
                "mime_type,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (artifact_id, final_sha256, before.st_size, fmt,
                 "application/pdf" if fmt == "pdf" else "application/epub+zip",
                 "{}", now, now),
            )
            changed = True
        elif not (
            artifact[0] == final_sha256 and artifact[1] == before.st_size
            and (artifact[2] == fmt or {artifact[2], fmt} <= {"epub", "kepub"})
        ):
            # The legacy 0.7 mirror may have pre-created a SHA row with an
            # unverified size/format. A validated final delivery is stronger
            # evidence, but ONLY an untouched, explicitly legacy placeholder
            # may be corrected. Never rewrite an Artifact linked to present
            # bytes, an OriginLink or an independent variant.
            try:
                legacy_only = json.loads(artifact[3]) == {"imported_from": "backup_items"}
            except (TypeError, ValueError):
                legacy_only = False
            if (artifact[0] != final_sha256 or not legacy_only
                    or db.execute(
                        "SELECT 1 FROM placements WHERE artifact_id=? "
                        "AND state!='unverified' LIMIT 1", (artifact_id,),
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM origin_links WHERE artifact_id=? "
                        "OR parent_artifact_id=? LIMIT 1",
                        (artifact_id, artifact_id),
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM artifact_variants WHERE artifact_id=? "
                        "OR source_artifact_id=? LIMIT 1",
                        (artifact_id, artifact_id),
                    ).fetchone()):
                raise ValueError("canonical_artifact_collision")
            updated = db.execute(
                "UPDATE artifacts SET size=?,media_format=?,mime_type=?,"
                "metadata_json='{}',updated_at=? "
                "WHERE artifact_id=? AND metadata_json=?",
                (before.st_size, fmt,
                 "application/pdf" if fmt == "pdf" else "application/epub+zip",
                 now, artifact_id, artifact[3]),
            )
            if updated.rowcount != 1:
                raise ValueError("canonical_artifact_collision")
            changed = True

        coordinates = (
            scope.identity_id, scope.provider_id, scope.credential_id,
            scope.account_id, source.branch, source.edition_id,
            source.right_id, source.kind,
        )
        existing_source = db.execute(
            "SELECT identity_id,provider_id,credential_id,account_id,"
            "branch_id,edition_id,right_id,reference_kind,"
            "state,evidence_kind,evidence_ref,observed_at "
            "FROM source_references WHERE source_reference_id=?", (source_id,),
        ).fetchone()
        if existing_source is None:
            db.execute(
                "INSERT INTO source_references(source_reference_id,identity_id,"
                "provider_id,credential_id,account_id,branch_id,edition_id,"
                "right_id,reference_kind,state,synchronizable,evidence_kind,"
                "evidence_ref,observed_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (source_id, *coordinates, "active", 1, row.evidence_kind,
                 row.evidence_ref, row.observed_at, now, now),
            )
            changed = True
        elif existing_source[:8] != coordinates:
            raise ValueError("canonical_source_reference_collision")
        elif existing_source[8:] != (
            "active", row.evidence_kind, row.evidence_ref, row.observed_at,
        ):
            # A newly attested positive observation can update only mutable
            # right evidence, never the historical exact source coordinates.
            db.execute(
                "UPDATE source_references SET state='active',"
                "evidence_kind=?,evidence_ref=?,observed_at=?,updated_at=? "
                "WHERE source_reference_id=?",
                (row.evidence_kind, row.evidence_ref, row.observed_at, now, source_id),
            )
            changed = True

        existing_placement = db.execute(
            "SELECT placement_id,identity_id,artifact_id,state FROM placements "
            "WHERE path=?", (str(target),),
        ).fetchone()
        if existing_placement is None:
            placement_id = storage._available_placement_id_in_db(db, str(target), placement_id)
            db.execute(
                "INSERT INTO placements(placement_id,artifact_id,path,identity_id,"
                "provider_id,source_item_id,state,last_seen_at,metadata_json,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (placement_id, artifact_id, str(target), scope.identity_id,
                 None, None, "present", now, "{}", now, now),
            )
            changed = True
        else:
            # An unfinished physical dedup owns this exact pathname until
            # its verified recovery completes. Even the same account/SHA
            # cannot silently convert a tombstone back into a live Placement.
            if existing_placement[3] == "dedup_cleanup_pending":
                raise ValueError("canonical_pending_duplicate_cleanup")
            placement_id = existing_placement[0]
            if existing_placement[1] not in (None, scope.identity_id) or (
                existing_placement[2] not in (None, artifact_id)
            ):
                raise ValueError("canonical_placement_scope_or_bytes_conflict")
            if existing_placement[1] is None or existing_placement[2] is None or existing_placement[3] != "present":
                db.execute(
                    "UPDATE placements SET artifact_id=?,identity_id=?,"
                    "state='present',last_seen_at=?,updated_at=? WHERE placement_id=?",
                    (artifact_id, scope.identity_id, now, now, placement_id),
                )
                changed = True

        for (kind, proof), link_id in zip(origin_specs, origin_ids):
            original = db.execute(
                "SELECT origin_kind,identity_id,artifact_id,source_reference_id,"
                "evidence_ref FROM origin_links WHERE origin_link_id=?",
                (link_id,),
            ).fetchone()
            expected = (kind, scope.identity_id, artifact_id, source_id, proof)
            if original is None:
                db.execute(
                    "INSERT INTO origin_links(origin_link_id,origin_kind,"
                    "identity_id,artifact_id,source_reference_id,evidence_ref,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (link_id, *expected, now, now),
                )
                changed = True
            elif original != expected:
                raise ValueError("canonical_origin_collision")
        if not _same_file(target, before):
            raise ValueError("canonical_final_file_changed")
        # A rebind during artifact/source/placement/origin SQL writes cannot
        # turn a previously valid offer into a commit for the old session.
        # Only a pure in-memory epoch/registry guard may run here: Storage's
        # lock is non-recursive, so no storage method can be called by it.
        if context_current is not None and context_current() is not True:
            raise ValueError("canonical_publisher_context_rebound")
        if transaction_guard is not None and transaction_guard(db) is not True:
            raise ValueError("canonical_publication_policy_changed")
    return PublicationResult(artifact_id, placement_id, source_id, origin_ids, changed)

@dataclass(frozen=True, slots=True)
class ManualReaderPublication:
    artifact_id: str
    placement_id: str
    origin_link_id: str
    changed: bool


def _commit_reader_manual_placement(
    storage, *, library_root, path, operation_id, shared_lock,
    context_current, transaction_guard, _reader_stream=None,
):
    """Private B-commit for an already journaled independent reader copy.

    This is not a copy or an admission API. The caller must own the ordinary
    acquisition lease, a freshly consumed consent, the ready journal and the
    final-file visibility fence. Never synthesize a provider SourceReference.
    Context guard is memory/physical-only; transaction guard uses this db.
    """
    from ..locking import InterProcessLock
    from ..paths import acquisition_lock_file
    from .device_usb_import_stream import _ReaderStream, _reader_stream_size
    from .device_usb_managed_scan import MAX_SELECTED_BYTES

    def current():
        return (type(shared_lock) is InterProcessLock
                and shared_lock.path == acquisition_lock_file(create=False)
                and shared_lock.consumer_current()
                and callable(context_current) and context_current() is True)

    prefix = "manual-reader:"
    if (not current() or not callable(transaction_guard)
            or type(operation_id) is not str or not operation_id.startswith(prefix)
            or len(operation_id) != len(prefix) + 64
            or any(c not in "0123456789abcdef" for c in operation_id[len(prefix):])
            or not isinstance(library_root, Path) or not isinstance(path, Path)):
        raise ValueError("reader_publication_not_admitted")
    def ledger(db):
        row = db.execute(
            "SELECT provider_id,credential_id,account_id,entitlement_id,identity_id,"
            "item_id,status,strategy,executor,artifact_id,metadata_json "
            "FROM acquisition_ledger WHERE acquisition_id=?", (operation_id,),
        ).fetchone()
        return tuple(row) if row is not None else None

    with storage._lock, storage._connect() as db:
        witness = ledger(db)
    if (witness is None or witness[:4] != ("manual", "manual", None, None)
            or witness[6] not in ("reader_import_ready", "reader_import_published")
            or witness[7:9] != ("manual_reader_stage", "core")
            or (witness[6] == "reader_import_ready" and witness[9] is not None)):
        raise ValueError("reader_publication_ready_required")
    owner, digest = witness[4:6]
    try:
        data = json.loads(witness[10])
        source, final = data["source"], data["final"]
        fmt, size = source["format_hint"], source["size"]
        if (data.get("schema") != "reader-import-ready.v1"
                or source["identity_id"] != owner or source["sha256"] != digest
                or type(size) is not int or size <= 0
                or fmt not in ("epub", "kepub") or source["observed_format"] != "epub"
                or source["protection"] != "not_detected"
                or type(digest) is not str or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)):
            raise ValueError("reader_publication_source_unverified")
        if size > MAX_SELECTED_BYTES and (
            not _reader_stream_size(size, fmt)
            or type(_reader_stream) is not _ReaderStream or _reader_stream.lease is not shared_lock
            or _reader_stream.operation_id != operation_id
            or _reader_stream.entry.size != size or _reader_stream.entry.sha256 != digest
            or _reader_stream.entry.relative_path != source["relative_path"]
            or _reader_stream.entry.format_hint != fmt or not _reader_stream.current()
        ):
            raise ValueError("reader_publication_source_unverified")
        coordinates = (owner, source["device_id"], source["fingerprint"],
                       source["relative_path"], digest, size, fmt)
        expected_id = prefix + hashlib.sha256(json.dumps(
            coordinates, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
        if expected_id != operation_id:
            raise ValueError("reader_publication_scope_changed")
        profiles = [p for p in storage.identities() if p.get("identity_id") == owner]
        if len(profiles) != 1:
            raise ValueError("reader_publication_profile_unknown")
        directory = profiles[0]["directory_name"]
        target = _physical_target(path, library_root, directory)
        # The final file must be at the exact journaled location. No other
        # existing path, even identical bytes, can supply this receipt.
        if final["path"] != str(target) or target != path:
            raise ValueError("reader_publication_target_changed")
        before = os.stat(target, follow_symlinks=False)
        pin = [getattr(before, k) for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")]
        if (pin != final["pin"] or before.st_size != size or before.st_nlink != 1
                or not stat.S_ISREG(before.st_mode)
                or not isinstance(data.get("pin"), list) or len(data["pin"]) != 5
                or pin[:2] == data["pin"][:2]
                or LocalCatalog._media_format(target) != fmt
                or LocalCatalog.sha256(target) != digest or not _same_file(target, before)):
            raise ValueError("reader_publication_bytes_changed")
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("reader_publication_unverified") from exc

    artifact_id = "sha256:" + digest
    placement_id = _stable("placement", str(target))
    origin_id = _stable("origin", "manual", owner, artifact_id, operation_id)
    now = int(time.time())
    def target_current():
        return (_physical_target(target, library_root, directory) == target
                and _same_file(target, before)
                and target.stat(follow_symlinks=False).st_nlink == 1)

    with _canonical_write_transaction(storage) as db:
        if (not current() or transaction_guard(db) is not True or ledger(db) != witness
                or tuple(db.execute("SELECT directory_name FROM identities WHERE identity_id=?",
                                    (owner,)).fetchone() or ()) != (directory,)
                or db.execute("SELECT 1 FROM identities WHERE directory_name=? AND identity_id<>?",
                              (directory, owner)).fetchone() is not None
                or not target_current()):
            raise ValueError("reader_publication_scope_changed")
        if witness[6] == "reader_import_published":
            recorded_id = data.get("placement_id")
            placement = db.execute(
                "SELECT placement_id,artifact_id,identity_id,state FROM placements WHERE path=?",
                (str(target),)).fetchone()
            origin = db.execute(
                "SELECT origin_kind,identity_id,artifact_id,source_reference_id,evidence_ref,metadata_json "
                "FROM origin_links WHERE origin_link_id=?", (origin_id,)).fetchone()
            artifact = db.execute("SELECT sha256,size,media_format FROM artifacts WHERE artifact_id=?",
                                  (artifact_id,)).fetchone()
            if (not isinstance(recorded_id, str) or not recorded_id
                    or data.get("origin_link_id") != origin_id or witness[9] != artifact_id
                    or tuple(placement or ()) != (recorded_id, artifact_id, owner, "present")
                    or tuple(artifact or ()) != (digest, size, fmt)
                    or tuple(origin or ()) != ("manual", owner, artifact_id, None, operation_id,
                       json.dumps({"kind": "reader_import", "source": source}, sort_keys=True))
                    or not current() or transaction_guard(db) is not True or not target_current()):
                raise ValueError("reader_publication_receipt_changed")
            return ManualReaderPublication(artifact_id, recorded_id, origin_id, False)
        # No adoption, even if the existing path/owner/bytes agree. Duplicate
        # artifacts across profiles are acceptable; duplicate placements in
        # the selected profile require reconciliation rather than a new copy.
        if (db.execute("SELECT 1 FROM placements WHERE path=?", (str(target),)).fetchone()
                or db.execute("SELECT 1 FROM placements WHERE identity_id=? AND artifact_id=?",
                              (owner, artifact_id)).fetchone()
                or db.execute("SELECT 1 FROM origin_links WHERE origin_link_id=?",
                              (origin_id,)).fetchone()):
            raise ValueError("reader_publication_conflict")
        artifact = db.execute("SELECT artifact_id,sha256,size,media_format FROM artifacts WHERE sha256=?",
                              (digest,)).fetchone()
        if artifact is None:
            db.execute("INSERT INTO artifacts(artifact_id,sha256,size,media_format,mime_type,metadata_json,created_at,updated_at) "
                       "VALUES(?,?,?,?,?,?,?,?)",
                       (artifact_id, digest, size, fmt, "application/epub+zip", "{}", now, now))
        elif tuple(artifact) != (artifact_id, digest, size, fmt):
            raise ValueError("reader_publication_artifact_collision")
        placement_id = storage._available_placement_id_in_db(db, str(target), placement_id)
        db.execute("INSERT INTO placements(placement_id,artifact_id,path,identity_id,provider_id,source_item_id,state,last_seen_at,metadata_json,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (placement_id, artifact_id, str(target), owner, None, None, "present", now,
                    json.dumps({"relative_path": str(target.relative_to(library_root.resolve())),
                                "file_size": size, "mtime_ns": before.st_mtime_ns,
                                "artifact_kind": "file"}, sort_keys=True), now, now))
        # Manual evidence describes where the copy came from, not a right.
        db.execute("INSERT INTO origin_links(origin_link_id,origin_kind,identity_id,artifact_id,source_reference_id,evidence_ref,metadata_json,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (origin_id, "manual", owner, artifact_id, None, operation_id,
                    json.dumps({"kind": "reader_import", "source": source}, sort_keys=True), now, now))
        completed = dict(data, placement_id=placement_id, origin_link_id=origin_id)
        updated = db.execute("UPDATE acquisition_ledger SET status=?,artifact_id=?,metadata_json=?,updated_at=? "
                             "WHERE acquisition_id=? AND status=? AND metadata_json=?",
                             ("reader_import_published", artifact_id, json.dumps(completed, sort_keys=True),
                              now, operation_id, "reader_import_ready", witness[10]))
        if (updated.rowcount != 1 or not current() or transaction_guard(db) is not True
                or not target_current()):
            raise ValueError("reader_publication_revoked")
    # Catalog enrichment remains the existing targeted index operation. No
    # provider acquisition status='complete' is minted by this local commit.
    return ManualReaderPublication(artifact_id, placement_id, origin_id, True)
