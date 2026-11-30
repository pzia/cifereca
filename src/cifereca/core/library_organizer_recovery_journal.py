"""Private write-ahead receipts for the disposable native relocation route.

Never authorize relocation from a journal. An incomplete/ambiguous record
blocks further writes; inspection is read-only. Link cleanup is separately
admitted only under a live disposable authority and exact inode witness.
"""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from secrets import token_hex
import stat

from .library_inventory import _open_root
from .derived_variant_publication import _verified_variant_file
from .library_organizer_review import _MAX_HASH_BYTES
from .library_sqlite_freshness import sqlite_source_stamp
from .library_organizer_disposable import (
    _disposable_authority, _disposable_cleanup_authority, _inode, _isolated_paths,
)

_MAX_RECORDS = 128
_MAX_RECORD_BYTES = 32768


def _encode(record):
    return json.dumps(record, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":")).encode("ascii")


def _name_token(name):
    token, sep, suffix = name.partition(".")
    if (sep != "." or suffix not in ("intent", "complete", "aborted")
            or len(token) != 64 or any(c not in "0123456789abcdef" for c in token)):
        raise ValueError("organizer_journal_unknown_member")
    return token, suffix


def _read(fd, name):
    member = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
                     os.O_CLOEXEC, dir_fd=fd)
    with os.fdopen(member, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or not 0 < info.st_size <= _MAX_RECORD_BYTES):
            raise ValueError("organizer_journal_member_invalid")
        body = stream.read(_MAX_RECORD_BYTES + 1)
        if len(body) != info.st_size:
            raise ValueError("organizer_journal_member_changed")
        return body


def _write(fd, name, body):
    if not 0 < len(body) <= _MAX_RECORD_BYTES:
        raise ValueError("organizer_journal_budget")
    member = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                     os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
    with os.fdopen(member, "wb") as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)


def _records(fd):
    names = os.listdir(fd)
    if len(names) > 2 * _MAX_RECORDS:
        raise ValueError("organizer_journal_budget")
    intents, complete = {}, set()
    for name in names:
        token, suffix = _name_token(name)
        body = _read(fd, name)
        if suffix == "intent":
            if sha256(body).hexdigest() != token:
                raise ValueError("organizer_journal_digest")
            record = json.loads(body)
            if type(record) is not dict or _encode(record) != body:
                raise ValueError("organizer_journal_record")
            intents[token] = record
        else:
            if body != token.encode("ascii"):
                raise ValueError("organizer_journal_receipt")
            if token in complete:
                raise ValueError("organizer_journal_multiple_receipts")
            complete.add(token)
    if not complete.issubset(intents) or len(intents) > _MAX_RECORDS:
        raise ValueError("organizer_journal_orphan")
    return intents, complete


def _directory(authority, *, create):
    path = authority.base / "organizer-recovery"
    if create:
        try:
            path.mkdir(mode=0o700)
            base_fd = _open_root(authority.base)
            try:
                os.fsync(base_fd)
            finally:
                os.close(base_fd)
        except FileExistsError:
            pass
    fd = _open_root(path)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError("organizer_journal_directory")
    return fd


def _record(scope, entry, row, size):
    return {
        "schema": 1, "identity": scope.identity, "directory": scope.directory,
        "placement": entry.placement_id, "operation": entry.operation,
        "source": entry.current, "destination": entry.proposed,
        "artifact": row["artifact_id"], "provider": row["provider_id"],
        "source_item": row["source_item_id"], "size": size,
    }


def begin_relocation(scope, lock, entry, row, size):
    authority = _disposable_authority(scope, lock)
    if authority is None or not scope.bound():
        raise ValueError("organizer_journal_authority")
    fd = _directory(authority, create=True)
    try:
        intents, complete = _records(fd)
        if set(intents) != complete or len(intents) >= _MAX_RECORDS:
            raise ValueError("organizer_recovery_required")
        record = _record(scope, entry, row, size)
        if _inspect(scope, record) != "unstarted":
            raise ValueError("organizer_journal_initial_state")
        owner = scope.root / scope.directory
        old = owner / record["source"]
        digest = record["artifact"][7:]
        with _verified_variant_file(old, digest, expected_size=size) as check:
            signature = check()
            info = old.lstat()
            if (info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or signature != check()):
                raise ValueError("organizer_journal_initial_inode")
            # Link/unlink legitimately changes ctime; all other fields stay.
            record["schema"] = 2
            record["attempt"] = token_hex(16)
            record["source_signature"] = list(signature[:-1])
            body = _encode(record)
        token = sha256(body).hexdigest()
        if not authority.current(scope, lock):
            raise ValueError("organizer_journal_revoked")
        _write(fd, token + ".intent", body)
        if not authority.current(scope, lock):
            raise ValueError("organizer_journal_revoked")
        return token
    finally:
        os.close(fd)


def _seal_clean_receipt(scope, lock, fd, token, *, current):
    """Only acknowledge a completed relocation; never move or unlink books."""
    intents, complete = _records(fd)
    if (set(intents) - complete != {token} or not current()
            or not scope.bound()):
        raise ValueError("organizer_journal_receipt_unbound")
    record = intents[token]
    stamp = sqlite_source_stamp(scope.database)
    if stamp is None or _inspect(scope, record) != "committed_clean":
        raise ValueError("organizer_journal_postcheck")
    # Keep durable ordering even when acknowledging after a process exit.
    owner = scope.root / scope.directory
    parents = {(owner / record[key]).parent for key in ("source", "destination")}
    for parent in sorted(parents):
        parent_fd = _open_root(parent)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    if (_inspect(scope, record) != "committed_clean"
            or sqlite_source_stamp(scope.database) != stamp
            or not current() or not lock.strict_current()):
        raise ValueError("organizer_journal_postcheck")
    _write(fd, token + ".complete", token.encode("ascii"))
    if not current():
        raise ValueError("organizer_journal_revoked")


def complete_relocation(scope, lock, token):
    authority = _disposable_authority(scope, lock)
    if authority is None:
        raise ValueError("organizer_journal_authority")
    fd = _directory(authority, create=False)
    try:
        _seal_clean_receipt(scope, lock, fd, token,
                            current=lambda: authority.current(scope, lock))
    finally:
        os.close(fd)


def _physical(path, digest, size):
    try:
        path.lstat()
    except FileNotFoundError:
        # A dangling symlink or an unresolved/foreign ancestor is not absence.
        if path.resolve(strict=False) != path:
            raise ValueError("organizer_recovery_path_changed")
        return None
    with _verified_variant_file(path, digest, expected_size=size) as recheck:
        return recheck()


def _inspect(scope, record):
    from pathlib import Path
    keys = {"schema", "identity", "directory", "placement", "operation",
                       "source", "destination", "artifact", "provider", "source_item", "size"}
    schema = record.get("schema")
    if schema == 2:
        keys.update(("source_signature", "attempt"))
    if (set(record) != keys or type(schema) is not int or schema not in (1, 2)
            or (schema == 2 and (type(record["attempt"]) is not str
                or len(record["attempt"]) != 32
                or any(c not in "0123456789abcdef" for c in record["attempt"])
                or type(record["source_signature"]) is not list
                or len(record["source_signature"]) != 5
                or any(type(v) is not int for v in record["source_signature"])))
            or record["identity"] != scope.identity
            or record["directory"] != scope.directory
            or record["operation"] not in ("rename", "classify")
            or any(type(record[k]) is not str or not record[k]
                   for k in ("placement", "source", "destination", "artifact",
                             "provider", "source_item"))
            or not record["artifact"].startswith("sha256:")
            or len(record["artifact"]) != 71
            or any(c not in "0123456789abcdef" for c in record["artifact"][7:])
            or type(record["size"]) is not int
            or not 0 < record["size"] <= _MAX_HASH_BYTES):
        return "ambiguous"
    owner = scope.root / scope.directory
    old, new = (owner / Path(record[key]) for key in ("source", "destination"))
    if (old == new or any(p == owner or not p.is_relative_to(owner)
                          or ".." in p.parts for p in (old, new))
            or any(Path(record[key]).is_absolute() for key in ("source", "destination"))):
        return "ambiguous"
    stamp = sqlite_source_stamp(scope.database)
    row = scope.storage.placement_get(record["placement"])
    if (stamp is None or not row
            or (row.get("identity_id"), row.get("artifact_id"), row.get("provider_id"),
                row.get("source_item_id"), row.get("state")) != (
                    scope.identity, record["artifact"], record["provider"],
                    record["source_item"], "present")
            or row.get("path") not in (str(old), str(new))):
        return "ambiguous"
    named = old if row["path"] == str(old) else new
    other = new if named == old else old
    if (scope.storage.placement_for_path(named) != row
            or scope.storage.placement_for_path(other) is not None):
        return "ambiguous"
    catalogue = scope.storage.catalog_entries(placement_id=record["placement"])
    if (not 1 <= len(catalogue) <= 8
            or any(entry.get("identity_id") != scope.identity
                   or entry.get("artifact_id") != record["artifact"]
                   or entry.get("metadata", {}).get("path") != str(named)
                   for entry in catalogue)):
        return "ambiguous"
    digest, size = record["artifact"][7:], record["size"]
    old_sig, new_sig = _physical(old, digest, size), _physical(new, digest, size)
    if (schema == 2 and any(list(sig[:-1]) != record["source_signature"]
                            for sig in (old_sig, new_sig) if sig is not None)):
        return "ambiguous"
    if sqlite_source_stamp(scope.database) != stamp or not scope.bound():
        return "ambiguous"
    if old_sig is not None and new_sig is not None:
        if old_sig[:2] != new_sig[:2]:
            return "ambiguous"
        return "staged_before_commit" if named == old else "committed_cleanup_pending"
    if named == old and old_sig is not None:
        return "unstarted"
    if named == new and new_sig is not None:
        return "committed_clean"
    return "ambiguous"


def inspect_disposable_recovery(scope, lock):
    """Report durable pending states only; no recovery write is authorized."""
    authority = _disposable_authority(scope, lock)
    if authority is None or not scope.bound():
        return None
    try:
        fd = _directory(authority, create=False)
    except FileNotFoundError:
        return () if authority.current(scope, lock) else None
    except (OSError, ValueError, RuntimeError):
        return None
    try:
        intents, complete = _records(fd)
        states = []
        for token in sorted(set(intents) - complete):
            try:
                state = _inspect(scope, intents[token])
            except Exception:
                state = "ambiguous"
            states.append((token, state))
        return tuple(states) if authority.current(scope, lock) else None
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return None
    finally:
        os.close(fd)



class _CleanReceiptScope:
    """Recovery-only proof for an existing isolated layout, not writer enrollment.

    No registry insertion and no configuration option: the bound Core supplies
    the exact paths, and the strict lease plus pinned inodes are rechecked.
    """
    def __init__(self, scope, lock):
        from pathlib import Path
        from ..config import Config
        from ..services import LibraryService
        from ..storage import Storage
        from ..locking import InterProcessLock
        from ..paths import acquisition_lock_file
        from .library_organizer_review import OrganizerScope

        self.scope, self.lock = scope, lock
        self.base = scope.root.parent
        self.pid = os.getpid()
        if (type(scope) is not OrganizerScope
                or type(scope.service) is not LibraryService
                or type(scope.storage) is not Storage
                or type(scope.config) is not Config
                or type(lock) is not InterProcessLock
                or scope.root != self.base / "library"
                or scope.database != self.base / "state.sqlite"
                or Path(scope.config.path) != self.base / "config.json"
                or scope.config.get("providers.accounts", [])
                or not _isolated_paths(self.base)
                or lock.path != acquisition_lock_file(create=False)
                or not lock.path.is_relative_to(self.base / "state")
                or not lock.strict_current() or not scope.bound()):
            raise ValueError("organizer_recovery_scope")
        account, = scope.service.accounts
        if (account.provider_id, account.credential_id, account.unique_id) != (
                "local", "local", "local"):
            raise ValueError("organizer_recovery_account")
        self.paths = ((self.base, True), (scope.root, True),
                      (scope.database, False), (Path(scope.config.path), False),
                      (self.base / "organizer-recovery", True))
        self.stamps = tuple(_inode(p, directory=d) for p, d in self.paths)

    def current(self):
        from ..paths import acquisition_lock_file
        try:
            return (self.pid == os.getpid() and self.lock.strict_current()
                    and self.lock.path == acquisition_lock_file(create=False)
                    and self.scope.bound()
                    and not self.scope.config.get("providers.accounts", [])
                    and _isolated_paths(self.base)
                    and tuple(_inode(p, directory=d) for p, d in self.paths) == self.stamps)
        except Exception:
            return False



def inspect_recovery_receipts(scope, lock):
    """Observe pending records on a reopened isolated Core, without writes.

    A digest identifies the exact reviewed record. This receipt-only port
    does not expose a path argument, register a runtime, or lift a fence.
    """
    try:
        authority = _CleanReceiptScope(scope, lock)
        fd = _directory(authority, create=False)
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != authority.stamps[-1]:
                return None
            intents, complete = _records(fd)
            records = []
            for token in sorted(set(intents) - complete):
                try:
                    state = _inspect(scope, intents[token])
                except Exception:
                    state = "ambiguous"
                records.append((token, state))
            if not authority.current():
                return None
            return tuple(records)
        finally:
            os.close(fd)
    except Exception:
        return None


def acknowledge_clean_recovery(scope, lock, token, *, confirmed_token):
    """Acknowledge one already-clean relocation in the isolated layout.

    The exact journal digest is the consent coordinate. A reopened ordinary
    Core obtains only a receipt proof, never the disposable writer authority.
    Pending hardlinks and uncertain states are held.
    """
    if (type(token) is not str or type(confirmed_token) is not str
            or token != confirmed_token or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)):
        return False
    try:
        authority = _CleanReceiptScope(scope, lock)
        fd = _directory(authority, create=False)
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != authority.stamps[-1]:
                return False
            _seal_clean_receipt(scope, lock, fd, token, current=authority.current)
            return True
        finally:
            os.close(fd)
    except Exception:
        return False


def _unlink_recovery_alias(scope, lock, record, state, authority):
    """Retire only the unclaimed second name of the exact journaled inode.

    The dependency veto runs under SQLite's writer reservation; no SQL rows
    are changed. This is cleanup of the existing writer's interrupted
    hardlink protocol, not a second relocation or duplicate-deletion route.
    """
    from .duplicate_maintenance_guard import candidate_has_active_dependencies_in_db

    owner = scope.root / scope.directory
    old, new = (owner / record[key] for key in ("source", "destination"))
    keep, extra = (old, new) if state == "staged_before_commit" else (new, old)
    stamp = sqlite_source_stamp(scope.database)
    if (stamp is None or _inspect(scope, record) != state
            or not authority.current(scope, lock)):
        raise ValueError("organizer_recovery_changed")
    digest = record["artifact"][7:]
    with ExitStack() as stack:
        keeper_check = stack.enter_context(_verified_variant_file(
            keep, digest, expected_size=record["size"]))
        extra_check = stack.enter_context(_verified_variant_file(
            extra, digest, expected_size=record["size"]))
        keep_dir = _open_root(keep.parent)
        stack.callback(os.close, keep_dir)
        extra_dir = _open_root(extra.parent)
        stack.callback(os.close, extra_dir)

        def current_names():
            from .derived_variant_publication import _file_signature
            expected = tuple(record["source_signature"])
            for path, fd, check in ((keep, keep_dir, keeper_check),
                                    (extra, extra_dir, extra_check)):
                info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
                if (info.st_nlink != 2 or info.st_uid != os.geteuid()
                        or _file_signature(info) != check()
                        or _file_signature(info)[:-1] != expected):
                    return False
                fresh = _open_root(path.parent)
                try:
                    a, b = os.fstat(fd), os.fstat(fresh)
                    if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
                        return False
                finally:
                    os.close(fresh)
            return True

        # Exact owner binding was established before entering the SQLite
        # reservation; recheck it inside SQL without a nested Storage lock.
        with scope.storage._lock, scope.storage._connect() as db:
            if db.in_transaction:
                raise ValueError("organizer_recovery_nested_transaction")
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT placement_id,identity_id,artifact_id,provider_id,source_item_id,state,path "
                "FROM placements WHERE path IN (?,?)", (str(keep), str(extra)),
            ).fetchall()
            expected_row = (record["placement"], scope.identity, record["artifact"],
                            record["provider"], record["source_item"], "present", str(keep))
            if tuple(tuple(row) for row in rows) != (expected_row,):
                raise ValueError("organizer_recovery_placement_changed")
            # No placement is being removed. Use an unclaimed sentinel
            # so the existing dependency checker exempts no catalogue rows.
            sentinel = "organizer-recovery-no-placement:" + record["artifact"]
            if db.execute("SELECT 1 FROM placements WHERE placement_id=?", (sentinel,)).fetchone():
                raise ValueError("organizer_recovery_dependency")
            for coordinate in (str(extra), str(extra.relative_to(scope.root)),
                               str(extra.relative_to(owner))):
                if candidate_has_active_dependencies_in_db(
                        db, placement_id=sentinel, path=coordinate):
                    raise ValueError("organizer_recovery_dependency")
            if (not authority.current(scope, lock) or not scope.current()
                    or sqlite_source_stamp(scope.database) != stamp or not current_names()):
                raise ValueError("organizer_recovery_changed")
            # Final pathname proof and unlink are under the strict
            # cooperative lease. Non-cooperating external editors remain
            # outside this guarantee; only a disposable allocation qualifies.
            os.unlink(extra.name, dir_fd=extra_dir)
            os.fsync(extra_dir)
            os.fsync(keep_dir)
    clean = "unstarted" if state == "staged_before_commit" else "committed_clean"
    if _inspect(scope, record) != clean or not authority.current(scope, lock):
        raise ValueError("organizer_recovery_postcheck")
    return clean


def resolve_disposable_recovery(scope, lock, token, *, confirmed_token, confirmed_state):
    """Explicitly finish/abort one interrupted journal under disposable authority.

    The exact digest AND observed state are consent coordinates. Old schema-1
    journals and ordinary reopened Core instances cannot remove any name.
    An interrupted cleanup can be reviewed again in its resulting clean
    state; no implicit retry or restoration of write authority is performed.
    """
    if (type(token) is not str or type(confirmed_token) is not str
            or token != confirmed_token or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
            or type(confirmed_state) is not str
            or confirmed_state not in ("unstarted", "staged_before_commit",
                                       "committed_cleanup_pending", "committed_clean")):
        return False
    authority = _disposable_cleanup_authority(scope, lock)
    if authority is None or not scope.bound():
        return False
    try:
        fd = _directory(authority, create=False)
        try:
            intents, complete = _records(fd)
            if set(intents) - complete != {token}:
                return False
            record = intents[token]
            if record.get("schema") != 2 or _inspect(scope, record) != confirmed_state:
                return False
            state = confirmed_state
            if state in ("staged_before_commit", "committed_cleanup_pending"):
                state = _unlink_recovery_alias(scope, lock, record, state, authority)
            if state == "committed_clean":
                _seal_clean_receipt(scope, lock, fd, token,
                                    current=lambda: authority.current(scope, lock))
            else:
                owner = scope.root / scope.directory
                # A crash may have happened after unlink but before its
                # directory fsync. Persist both parent namespaces even
                # for a clean precommit abort; a never-created destination
                # is witnessed by its nearest existing nofollow ancestor.
                for key in ("source", "destination"):
                    parent_path = (owner / record[key]).parent
                    while True:
                        try:
                            parent = _open_root(parent_path)
                            break
                        except FileNotFoundError:
                            if parent_path == owner or not parent_path.is_relative_to(owner):
                                raise
                            parent_path = parent_path.parent
                    try:
                        os.fsync(parent)
                    finally:
                        os.close(parent)
                if (_inspect(scope, record) != "unstarted"
                        or not authority.current(scope, lock)):
                    return False
                _write(fd, token + ".aborted", token.encode("ascii"))
            return authority.current(scope, lock)
        finally:
            os.close(fd)
    except Exception:
        return False
