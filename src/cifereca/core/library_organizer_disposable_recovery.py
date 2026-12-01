"""Recovery-only authority for a child-created disposable Organizer corpus.

The parent owns a fresh directory before the child starts. No existing path
can be enrolled. The resulting private capability can acknowledge or remove
only the redundant name of an exact journal intent; never a placement, never
a SQLite row, never the surviving name. Ordinary production remains held.
"""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from .duplicate_maintenance_guard import candidate_has_active_dependencies_in_db
from .derived_variant_publication import _verified_variant_file
from .library_inventory import _open_root
from .library_external_reader_hold import external_reader_handoff_clear
from .library_organizer_disposable import _inode, _isolated_paths
from .library_organizer_file_lease import _RelocationFileLease
from ..paths import acquisition_lock_file
from .library_organizer_recovery_journal import (
    _CleanReceiptScope, _directory, _inspect, _records, _seal_clean_receipt, _write,
)
from .library_sqlite_freshness import sqlite_source_stamp


@contextmanager
def disposable_recovery_sandbox():
    """Allocate the parent before launching the disposable child.

    The resolver is bound to this allocation and expires on exit. A reopened
    Core alone, an intent digest or the same directory layout is insufficient.
    """
    with TemporaryDirectory(prefix="cifereca-organizer-recovery-") as directory:
        base = Path(directory).resolve(strict=True)
        stamp = _inode(base, directory=True)
        pid = os.getpid()
        live = True

        def resolve(scope, lock, token, *, confirmed_token, confirmed_state):
            def owned():
                try:
                    child = scope.root.parent
                    return (live and pid == os.getpid()
                            and _inode(base, directory=True) == stamp
                            and child.parent == base
                            and child.name.startswith("cifereca-organizer-")
                            and tuple(base.iterdir()) == (child,))
                except Exception:
                    return False
            if not owned():
                return False
            return _resolve(scope, lock, token, confirmed_token=confirmed_token,
                            confirmed_state=confirmed_state, owned=owned)

        try:
            yield base, resolve
        finally:
            live = False


def _resolve(scope, lock, token, *, confirmed_token, confirmed_state, owned):
    if (type(token) is not str or type(confirmed_token) is not str
            or token != confirmed_token or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
            or confirmed_state not in ("staged_before_commit",
                                        "committed_cleanup_pending", "unstarted",
                                        "committed_clean")):
        return False
    try:
        authority = _CleanReceiptScope(scope, lock)
        def current():
            return owned() and authority.current()
        fd = _directory(authority, create=False)
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != authority.stamps[-1] or not current():
                return False
            intents, complete = _records(fd)
            if set(intents) - complete != {token}:
                return False
            record = intents[token]
            if (record.get("schema") != 2 or _inspect(scope, record) != confirmed_state
                    or not current() or not external_reader_handoff_clear(lock)):
                return False
            if confirmed_state in ("staged_before_commit", "committed_cleanup_pending"):
                _remove_redundant(scope, lock, authority, record, token,
                                  confirmed_state, owned)
            if confirmed_state in ("committed_cleanup_pending", "committed_clean"):
                _seal_clean_receipt(scope, lock, fd, token, current=current)
            else:
                # A crash after unlink but before receipt yields "unstarted".
                # A new exact confirmation can acknowledge that abort.
                if _inspect(scope, record) != "unstarted" or not current():
                    return False
                owner = scope.root / scope.directory
                for parent in sorted({(owner / record[k]).parent
                                      for k in ("source", "destination")}):
                    parent_fd = _open_root(parent)
                    try:
                        os.fsync(parent_fd)
                    finally:
                        os.close(parent_fd)
                if _inspect(scope, record) != "unstarted" or not current():
                    return False
                _write(fd, token + ".aborted", token.encode("ascii"))
            return current()
        finally:
            os.close(fd)
    except Exception:
        return False


def _remove_redundant(scope, lock, authority, record, token, state, owned):
    """Use the SQLite writer reservation to veto new path dependencies.

    This is filesystem cleanup only, not a second relocation writer. The
    original intent remains pending if any check or durability step fails.
    """
    owner = scope.root / scope.directory
    old, new = owner / record["source"], owner / record["destination"]
    keep, remove = (old, new) if state == "staged_before_commit" else (new, old)
    digest, size = record["artifact"][7:], record["size"]
    stamp = sqlite_source_stamp(scope.database)
    if (stamp is None or not owned() or not authority.current()
            or not external_reader_handoff_clear(lock)):
        raise ValueError("organizer_recovery_revoked")

    def pinned():
        # scope.bound() opens a connection and takes the storage lock;
        # use its memory guard and exact SQL binding inside BEGIN IMMEDIATE.
        return (owned() and scope.current() and lock.strict_current()
                and external_reader_handoff_clear(lock)
                and lock.path == acquisition_lock_file(create=False)
                and not scope.config.get("providers.accounts", [])
                and _isolated_paths(authority.base)
                and tuple(_inode(p, directory=d) for p, d in authority.paths)
                    == authority.stamps)

    with ExitStack() as stack:
        physical = _RelocationFileLease(authority.base, keep, remove,
                                        recovery_signature=record["source_signature"])
        stack.callback(physical.close)
        keep_fd = _open_root(keep.parent)
        stack.callback(os.close, keep_fd)
        remove_fd = _open_root(remove.parent)
        stack.callback(os.close, remove_fd)
        keep_check = stack.enter_context(_verified_variant_file(
            keep, digest, expected_size=size, _leased_file=physical))
        remove_check = stack.enter_context(_verified_variant_file(
            remove, digest, expected_size=size, _leased_file=physical))
        with scope.storage._lock:
            db = scope.storage._connect()
            if db.in_transaction:
                raise ValueError("organizer_recovery_nested_transaction")
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT placement_id,identity_id,artifact_id,provider_id,source_item_id,state "
                    "FROM placements WHERE path=?", (str(keep),)).fetchall()
                expected = [(record["placement"], scope.identity, record["artifact"],
                             record["provider"], record["source_item"], "present")]
                profiles = db.execute(
                    "SELECT identity_id FROM identities WHERE directory_name=?",
                    (scope.directory,)).fetchall()
                # No placement is being removed. Use an unclaimed synthetic
                # coordinate for the existing conservative path dependency guard.
                absent_id = "organizer-recovery:" + token
                if ([tuple(r) for r in row] != expected
                        or [tuple(r) for r in profiles] != [(scope.identity,)]
                        or db.execute("SELECT 1 FROM placements WHERE path=? OR placement_id=?",
                                      (str(remove), absent_id)).fetchone()
                        or any(candidate_has_active_dependencies_in_db(
                            db, placement_id=absent_id, path=value)
                            for value in (str(remove), str(remove.relative_to(scope.root)),
                                          str(remove.relative_to(owner))))
                        or sqlite_source_stamp(scope.database) != stamp or not pinned()):
                    raise ValueError("organizer_recovery_dependency")
                k, r = keep_check(), remove_check()
                ka = os.stat(keep.name, dir_fd=keep_fd, follow_symlinks=False)
                ra = os.stat(remove.name, dir_fd=remove_fd, follow_symlinks=False)
                if (k != r or list(k[:-1]) != record["source_signature"]
                        or not stat.S_ISREG(ka.st_mode) or not stat.S_ISREG(ra.st_mode)
                        or (ka.st_dev, ka.st_ino) != k[:2]
                        or (ra.st_dev, ra.st_ino) != k[:2]
                        or ka.st_nlink != 2 or ra.st_nlink != 2
                        or (os.fstat(keep_fd).st_dev, os.fstat(keep_fd).st_ino)
                            != _inode(keep.parent, directory=True)
                        or (os.fstat(remove_fd).st_dev, os.fstat(remove_fd).st_ino)
                            != _inode(remove.parent, directory=True)
                        or not pinned()):
                    raise ValueError("organizer_recovery_inode_changed")
                # The exact verified alias only, under pinned directories.
                # External non-cooperating mutation is outside this disposable
                # authority; the original production fence is not lifted.
                physical.require_named(keep)
                physical.require_named(remove)
                if not pinned() or not physical.current():
                    raise ValueError("organizer_recovery_revoked")
                os.unlink(remove.name, dir_fd=remove_fd)
                os.fsync(remove_fd)
                os.fsync(keep_fd)
                with _verified_variant_file(keep, digest, expected_size=size,
                                            _leased_file=physical) as check:
                    if (list(check()[:-1]) != record["source_signature"]
                            or not physical.current() or not pinned()):
                        raise ValueError("organizer_recovery_keeper_changed")
                try:
                    os.stat(remove.name, dir_fd=remove_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError("organizer_recovery_alias_reappeared")
