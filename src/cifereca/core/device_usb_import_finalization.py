"""Private #8188 final handoff; no independent admission or provider rights.

This worker is composed only within an explicitly admitted operation. A
journaled independent temporary inode precedes exclusive final-name creation.
The catalogue fence must be installed before exposing this worker to GTK.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import time

from ..artifact_publication import publish_artifact_file
from .canonical_publication import _canonical_write_transaction, _commit_reader_manual_placement
from .device_usb_import_staging import (
    _private_dir, _receipt_matches,
)
from .device_usb_managed_scan import _file_stamp
from .device_usb_import_paths import reader_import_operation_for_path

_PREPARED = "reader_import_prepared"
_READY = "reader_import_ready"
_PUBLISHED = "reader_import_published"
_STAGED = "reader_import_staged"
_SCHEMA = "reader-import-ready.v1"


def _named_pin(path, expected_size, expected_digest):
    """Pin a stable named regular file via no-follow parent descriptors."""
    from .device_usb_import_stream import _hash_exact
    fd = _private_dir(path.parent, private=False)
    try:
        leaf = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        with os.fdopen(leaf, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                    or before.st_mode & 0o077 or before.st_size != expected_size
                    or before.st_nlink not in (1, 2)):
                raise ValueError("reader_final_file_unverified")
            digest = _hash_exact(stream, expected_size)
            after = os.fstat(stream.fileno())
            named = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if (digest != expected_digest or _file_stamp(before) != _file_stamp(after)
                    or _file_stamp(after) != _file_stamp(named)
                    or named.st_nlink != before.st_nlink):
                raise ValueError("reader_final_file_unverified")
            live = _private_dir(path.parent, private=False)
            try:
                if (os.fstat(live).st_dev, os.fstat(live).st_ino) != (os.fstat(fd).st_dev, os.fstat(fd).st_ino):
                    raise ValueError("reader_final_directory_changed")
            finally:
                os.close(live)
            return list(_file_stamp(named)), named.st_nlink
    finally:
        os.close(fd)


def _row(db, operation_id):
    row = db.execute(
        "SELECT provider_id,credential_id,account_id,entitlement_id,identity_id,item_id,"
        "status,strategy,executor,artifact_id,metadata_json FROM acquisition_ledger WHERE acquisition_id=?",
        (operation_id,),).fetchone()
    return tuple(row) if row is not None else None


def _profile_current(db, owner, directory):
    return (tuple(db.execute("SELECT directory_name FROM identities WHERE identity_id=?", (owner,)).fetchone() or ()) == (directory,)
            and db.execute("SELECT 1 FROM identities WHERE directory_name=? AND identity_id<>? LIMIT 1", (directory, owner)).fetchone() is None)


def _transition(storage, op, witness, status, data, *, context_current, transaction_guard):
    """Full synchronous exact CAS; guard must not re-enter Storage's lock."""
    with _canonical_write_transaction(storage) as db:
        if (context_current() is not True or transaction_guard(db) is not True
                or _row(db, op) != witness):
            raise ValueError("reader_final_journal_changed")
        result = db.execute("UPDATE acquisition_ledger SET status=?,metadata_json=?,updated_at=? "
                            "WHERE acquisition_id=? AND status=? AND metadata_json=?",
                            (status, json.dumps(data, sort_keys=True), int(time.time()), op, witness[6], witness[10]))
        if result.rowcount != 1 or context_current() is not True or transaction_guard(db) is not True:
            raise ValueError("reader_final_journal_changed")
    return (*witness[:6], status, *witness[7:10], json.dumps(data, sort_keys=True))


def _write_candidate(directory, temporary, content, current):
    from .device_usb_import_stream import _ReaderStream
    streamed = type(content) is _ReaderStream
    if streamed:
        size, digest = content.entry.size, content.entry.sha256
    else:
        size, digest = len(content), sha256(content).hexdigest()
    fd = _private_dir(directory, private=False)
    try:
        if not current():
            raise ValueError("reader_final_context_changed")
        if streamed:
            content.check_destination(fd, library=True)
            content.check_space(0, 1)
        out = os.open(temporary.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                      0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            if streamed:
                content.copy(stream, current)
            else:
                stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            written = os.fstat(stream.fileno())
        os.fsync(fd)
        pin, links = _named_pin(temporary, size, digest)
        if links != 1 or pin != list(_file_stamp(written)) or not current():
            raise ValueError("reader_final_candidate_changed")
        return pin
    finally:
        os.close(fd)


def _expose(temporary, target, recorded_pin, size, digest, current):
    """Recover only the exact independently prepared inode, never same bytes.

    Link changes ctime; the pre-link journal pins dev/ino/size/mtime and
    expects either one temporary name or exactly the two journaled names.
    Rehash both and record a new full pin after unlink/fsync. Unknown names
    or hardlinks fail closed; an interrupted pre-journal file is not adopted.
    """
    fd = _private_dir(target.parent, private=False)
    try:
        def directory_current():
            live = _private_dir(target.parent, private=False)
            try:
                left, right = os.fstat(fd), os.fstat(live)
                return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)
            finally:
                os.close(live)
        def check(path, links):
            pin, count = _named_pin(path, size, digest)
            if pin[:4] != recorded_pin[:4] or count != links or not directory_current():
                raise ValueError("reader_final_candidate_changed")
            return pin
        if not current():
            raise ValueError("reader_final_context_changed")
        target_exists = os.path.lexists(target)
        temp_exists = os.path.lexists(temporary)
        if not target_exists:
            if not temp_exists or check(temporary, 1) != recorded_pin:
                raise ValueError("reader_final_candidate_missing")
            pinned = Path(f"/proc/self/fd/{fd}")
            publish_artifact_file(pinned / temporary.name, pinned / target.name,
                                  overwrite=False, accept_identical=False)
            os.fsync(fd)
            target_exists = True
        if not current():
            raise ValueError("reader_final_context_changed")
        if temp_exists:
            target_pin = check(target, 2)
            if check(temporary, 2) != target_pin:
                raise ValueError("reader_final_candidate_changed")
            live = os.stat(temporary.name, dir_fd=fd, follow_symlinks=False)
            if list(_file_stamp(live)) != target_pin or live.st_nlink != 2 or not directory_current():
                raise ValueError("reader_final_candidate_changed")
            os.unlink(temporary.name, dir_fd=fd)
        os.fsync(fd)
        pin = check(target, 1)
        if not current():
            raise ValueError("reader_final_context_changed")
        return pin
    finally:
        os.close(fd)


def finalize_staged_reader_import(plan, *, stage_root, content, shared_lock,
                                 context_current, transaction_guard):
    """Private composition candidate, requiring a fresh consumed consent.

    context_current is memory/physical-only and transaction_guard uses the
    given SQLite connection. The admitted broker must supply both guards;
    this function is deliberately not yet exposed to callers of reader.usb.
    """
    from ..locking import InterProcessLock
    from ..paths import acquisition_lock_file
    from .device_usb_import_staging import _Plan, _source, _stable
    from .device_usb_import_stream import _ReaderStream
    from .device_usb_inventory_review import _review_bytes, _review_epub_stream
    from .device_usb_managed_scan import MAX_SELECTED_BYTES
    if (type(plan) is not _Plan or not plan._claimed[0]
            or type(shared_lock) is not InterProcessLock
            or shared_lock.path != acquisition_lock_file(create=False)
            or not shared_lock.consumer_current() or not callable(context_current)
            or not callable(transaction_guard) or context_current() is not True
            or plan.entry.format_hint not in ("epub", "kepub")
            or plan.review.protection != "not_detected"
            or _stable(plan.inventory, plan.entry) != plan.operation_id):
        raise ValueError("reader_final_not_admitted")
    large_content = None
    if type(content) is _ReaderStream and content.entry is plan.entry and content.lease is shared_lock:
        content.verify()
        review = _review_epub_stream(content.stream, plan.entry.format_hint)
        if not content.current():
            raise ValueError("reader_final_stream_changed")
        large_content = content
    elif (type(content) is bytes and len(content) == plan.entry.size <= MAX_SELECTED_BYTES
          and sha256(content).hexdigest() == plan.entry.sha256):
        review = _review_bytes(content, plan.entry.format_hint)
    else:
        raise ValueError("reader_final_bytes_unverified")
    if review != plan.review:
        raise ValueError("reader_final_review_changed")
    storage = plan.storage
    owner, digest = plan.inventory.identity_id, plan.entry.sha256
    profile = plan.scope.identity_root
    library = profile.parent
    directory = profile.name
    if (not profile.is_absolute() or profile.resolve(strict=True) != profile
            or profile == Path("/") or profile.is_relative_to(plan.mountpoint)
            or plan.mountpoint.is_relative_to(profile)):
        raise ValueError("reader_final_profile_unverified")
    def current():
        return (shared_lock.consumer_current() and context_current() is True
                and (large_content is None or large_content.current()))
    def guard(db):
        # Same durable migration fence as LibraryService's acquisition path.
        migration = db.execute("SELECT value FROM metadata WHERE key=?",
                               ("identity-directory-migration-v1",)).fetchone()
        return (_profile_current(db, owner, directory)
                and (migration is None or migration[0] == "")
                and transaction_guard(db) is True)
    op = plan.operation_id
    suffix = ".kepub.epub" if plan.entry.format_hint == "kepub" else ".epub"
    target_dir = profile / "manual"
    target = target_dir / ("reader-import-v1-" + op.split(":", 1)[1] + suffix)
    temporary = target_dir / ("." + target.name + ".part")
    with storage._lock, storage._connect() as db:
        witness = _row(db, op)
        if not current() or not guard(db):
            raise ValueError("reader_final_scope_changed")
    if (witness is None or witness[:6] != ("manual", "manual", None, None, owner, digest)
            or witness[7:9] != ("manual_reader_stage", "core")
            or witness[6] not in (_STAGED, _PREPARED, _READY, _PUBLISHED)
            or (witness[6] != _PUBLISHED and witness[9] is not None)):
        raise ValueError("reader_final_journal_unverified")
    data = json.loads(witness[10])
    if data.get("source") != _source(plan):
        raise ValueError("reader_final_source_changed")
    if witness[6] == _STAGED:
        if not _receipt_matches(plan, storage.acquisition_get(op), stage_root):
            raise ValueError("reader_final_stage_changed")
        if not current():
            raise ValueError("reader_final_context_changed")
        # Only the selected profile, never an arbitrary caller-supplied path.
        fd = _private_dir(profile, private=False)
        try:
            if large_content is not None:
                large_content.check_destination(fd, library=True)
            try:
                os.mkdir("manual", 0o700, dir_fd=fd)
                os.fsync(fd)
            except FileExistsError:
                pass
        finally:
            os.close(fd)
        if os.path.lexists(target) or os.path.lexists(temporary):
            raise ValueError("reader_final_name_conflict")
        pin = _write_candidate(target_dir, temporary, content, current)
        if pin[:2] == data["pin"][:2]:
            raise ValueError("reader_final_independent_copy_required")
        data = dict(data, schema=_SCHEMA, final={"path": str(target),
                    "temporary": str(temporary), "prepared_pin": pin})
        witness = _transition(storage, op, witness, _PREPARED, data,
                              context_current=current, transaction_guard=guard)
    final = data.get("final")
    if (data.get("schema") != _SCHEMA or type(final) is not dict
            or final.get("path") != str(target) or final.get("temporary") != str(temporary)
            or type(final.get("prepared_pin")) is not list or len(final["prepared_pin"]) != 5
            or any(type(n) is not int or n < 0 for n in final["prepared_pin"])):
        raise ValueError("reader_final_journal_unverified")
    if large_content is not None:
        fd = _private_dir(target_dir, private=False)
        try:
            large_content.check_destination(fd, library=True)
            large_content.check_space(0, 0)
        finally:
            os.close(fd)
    if witness[6] == _PREPARED:
        pin = _expose(temporary, target, final["prepared_pin"], plan.entry.size, digest, current)
        data = dict(data, final=dict(final, pin=pin))
        witness = _transition(storage, op, witness, _READY, data,
                              context_current=current, transaction_guard=guard)
    if os.path.lexists(temporary):
        raise ValueError("reader_final_temporary_unexpected")
    # The canonical writer performs exact file/scope checks and commits the
    # Artifact/Placement/manual OriginLink + journal status atomically.
    return _commit_reader_manual_placement(storage, library_root=library, path=target,
        operation_id=op, shared_lock=shared_lock, context_current=current,
        transaction_guard=guard, _reader_stream=large_content)


def reader_import_visible(storage, path: Path, operation_id: str) -> bool:
    """Catalogue visibility only, never permission to copy or import.

    Require exact published receipt, same placement, manual origin and pinned
    physical target. Any malformed/changed receipt fails closed; ordinary
    catalogue indexing may not adopt an uncommitted final name.
    """
    try:
        if reader_import_operation_for_path(Path(path.parent.parent.name) / path.parent.name / path.name) != operation_id:
            return False
        with storage._lock, storage._connect() as db:
            row = _row(db, operation_id)
            if (row is None or row[:4] != ("manual", "manual", None, None)
                    or row[6] != _PUBLISHED or row[7:9] != ("manual_reader_stage", "core")):
                return False
            data = json.loads(row[10]); source = data["source"]; final = data["final"]
            if (data.get("schema") != _SCHEMA or final["path"] != str(path)
                    or row[4] != source["identity_id"] or row[5] != source["sha256"]
                    or row[9] != "sha256:" + row[5]
                    or not _profile_current(db, row[4], path.parent.parent.name)):
                return False
            placement = db.execute("SELECT artifact_id,identity_id,state FROM placements WHERE placement_id=? AND path=?",
                                   (data["placement_id"], str(path))).fetchone()
            origin = db.execute("SELECT origin_kind,identity_id,artifact_id,source_reference_id,evidence_ref,metadata_json FROM origin_links WHERE origin_link_id=?",
                                (data["origin_link_id"],)).fetchone()
            artifact = db.execute("SELECT sha256,size,media_format FROM artifacts WHERE artifact_id=?", (row[9],)).fetchone()
            if (tuple(placement or ()) != (row[9], row[4], "present")
                    or tuple(origin or ()) != ("manual", row[4], row[9], None, operation_id,
                       json.dumps({"kind": "reader_import", "source": source}, sort_keys=True))
                    or tuple(artifact or ()) != (row[5], source["size"], source["format_hint"])):
                return False
        # No unbounded hashing during ordinary catalogue traversal. Exact
        # stat pin only; LocalCatalog already validates and hashes bytes.
        st = path.lstat()
        return (path.resolve(strict=True) == path and stat.S_ISREG(st.st_mode)
                and st.st_nlink == 1 and list(_file_stamp(st)) == final["pin"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def reader_import_pending(storage, path: Path, operation_id: str) -> bool:
    """Recognize a journaled hidden name, not permission to adopt its bytes.

    An unregistered reserved file is an explicit catalogue conflict rather
    than a silently discarded ordinary user book. A malformed receipt is
    likewise not evidence of an ordinary pending publication.
    """
    try:
        if reader_import_operation_for_path(Path(path.parent.parent.name) / path.parent.name / path.name) != operation_id:
            return False
        with storage._lock, storage._connect() as db:
            row = _row(db, operation_id)
            if (row is None or row[:4] != ("manual", "manual", None, None)
                    or row[6] not in (_PREPARED, _READY)
                    or row[7:10] != ("manual_reader_stage", "core", None)
                    or not _profile_current(db, row[4], path.parent.parent.name)):
                return False
            data = json.loads(row[10]); source = data["source"]; final = data["final"]
            return (data.get("schema") == _SCHEMA and final["path"] == str(path)
                    and final["temporary"] == str(path.with_name("." + path.name + ".part"))
                    and source["identity_id"] == row[4] and source["sha256"] == row[5]
                    and type(final["prepared_pin"]) is list and len(final["prepared_pin"]) == 5)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False
