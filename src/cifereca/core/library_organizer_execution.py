"""#3176/#7407 isolated bounded relocation receipt using the existing Core writer.

No production activation: the ordinary consumer/maintenance fence remains
closed. A separate Core-owned disposable runtime may qualify the real writer.
"""
from dataclasses import replace
from pathlib import Path

from .library_organizer_plan import (
    OrganizerDryRunPlan, confirm_organizer_dry_run, prepare_organizer_dry_run,
    native_relocation_entries,
)
from .library_organizer_review import run_organizer_review
from .canonical_recovery import _lock_ok
from .library_sqlite_freshness import sqlite_source_stamp


def _execution_fence_current(scope, lock):
    return False


def _admitted_execution_current(scope, lock, still_current):
    # The ordinary production fence remains closed. The only additional
    # positive route is a live Core-owned disposable runtime plus the exact
    # native admission that consumed a manifest. No caller-supplied predicate
    # or confirmation flag constitutes that independent grant.
    from .library_external_reader_hold import external_reader_handoff_clear
    if not external_reader_handoff_clear(lock):
        return False
    if _execution_fence_current(scope, lock) is True:
        return True
    owner = getattr(still_current, "__self__", None)
    return (
        type(owner) is _NativeRelocationAdmission
        and getattr(still_current, "__func__", None) is _NativeRelocationAdmission.current
        and owner._scope is scope and owner._lock is lock
        and owner._disposable_authority is not None
        and owner._disposable_authority.current(scope, lock)
        and (owner._file_lease is None or owner._file_lease.current())
    )


def execute_reviewed_rename(scope, page, accepted, *, shared_lock, confirmed=False,
                            still_current=lambda: True, receipt_current=None, manifest=None):
    """Isolated recipe for exact independent relocations, never keeper.

    Delegate all writes to the existing maintenance broker. A postcheck
    failure reports recovery required; it never invokes a second writer or
    attempts speculative rollback after the commit boundary.
    """
    # The native handoff retains precommit freshness by default; a receipt
    # is evaluated against the writer's newly captured stamp instead.
    if receipt_current is None:
        receipt_current = lambda _stamp: still_current()

    try:
        permitted = (confirmed is True and callable(still_current)
                     and callable(receipt_current) and still_current() is True
                     and type(accepted) is OrganizerDryRunPlan
                     and accepted.scope is scope and accepted.confirmed is True
                     and accepted.executable is False
                     and native_relocation_entries(accepted.entries)
                     and _lock_ok(shared_lock))
    except Exception:
        # An exception from a revoked view/lock/fence never authorizes a write.
        return {"status": "blocked", "changed": 0}
    if not permitted:
        return {"status": "blocked", "changed": 0}

    # A batch never implicitly consents to newly discovered advice. The
    # initial exact confirmation is checked once, then each remaining entry
    # must still appear unchanged in a fresh review anchored to our receipt.
    try:
        fresh = confirm_organizer_dry_run(
            scope, page, replace(accepted, confirmed=False), confirmed=True)
        if (fresh != accepted or not scope.bound()
                or still_current() is not True or not _lock_ok(shared_lock)):
            return {"status": "blocked", "changed": 0}
        # Separate verified, current application admission from permission to
        # mutate. Only the actual strict native lease can produce this hold
        # receipt, and a changed scope/plan never produces it. This is NOT
        # consumer exclusivity or a production authorization.
        fence = _admitted_execution_current(scope, shared_lock, still_current)
        if fence is not True:
            if (fence is False and shared_lock.strict_current()
                    and still_current() is True and scope.bound()):
                return {"status": "blocked", "changed": 0,
                        "reason": "production_fence_held"}
            return {"status": "blocked", "changed": 0}
    except Exception:
        return {"status": "blocked", "changed": 0}
    entries = accepted.entries
    total = len(entries)
    stamp = accepted.anchor.stamp
    completed = 0

    def stopped(result):
        if total == 1 or (completed == 0 and result["status"] == "blocked"):
            return result
        return {"status": ("partial" if result["status"] == "blocked"
                           else "recovery_required"),
                "changed": completed if result["status"] == "blocked" else None,
                "completed": completed, "remaining": total - completed}

    def receipt(stamp_after):
        nonlocal stamp
        if receipt_current(stamp_after) is not True:
            return False
        stamp = stamp_after
        return True

    for index, entry in enumerate(entries):
        if index:
            try:
                if (still_current() is not True or not _lock_ok(shared_lock)
                        or not _admitted_execution_current(scope, shared_lock, still_current)
                        or sqlite_source_stamp(scope.database) != stamp):
                    return stopped({"status": "blocked", "changed": 0})
                anchor = replace(accepted.anchor, stamp=stamp)
                current_page = run_organizer_review(
                    scope.service, scope, cursor=anchor if anchor.offset else None)
                current_plan = prepare_organizer_dry_run(
                    scope, current_page, confirmed=True,
                    group_index=accepted.group_index, rename_only=accepted.rename_only)
                # Retain the reviewed per-file evidence, not just identical
                # path strings. Never substitute new or changed entries.
                pending_ids = {e.placement_id for e in entries[index:]}
                def pending_facts(report):
                    return {f["placement"]: f for g in report["groups"]
                            for f in g["files"] if f["placement"] in pending_ids}
                if (current_plan is None or current_plan.anchor.stamp != stamp
                        or any(e not in current_plan.entries for e in entries[index:])
                        or pending_facts(current_page) != pending_facts(page)):
                    return stopped({"status": "blocked", "changed": 0})
            except Exception:
                return stopped({"status": "blocked", "changed": 0})
        result = _execute_reviewed_entry(
            scope, entry, stamp, shared_lock=shared_lock,
            still_current=still_current, receipt_current=receipt,
            **({"manifest": manifest, "accepted": accepted} if manifest is not None else {}))
        if result["status"] not in ("renamed", "classified"):
            return stopped(result)
        completed += 1
    if total == 1:
        return result
    return {"status": "batch_completed", "changed": completed,
            "completed": completed, "remaining": 0}


class _ReviewedRelocationControl:
    """Private writer control, including its initial SQLite source witness."""
    def __init__(self, scope, lock, stamp, still_current):
        self._scope, self._lock = scope, lock
        self._stamp, self._still_current = stamp, still_current
        owner = getattr(still_current, "__self__", None)
        self._native_admission = (
            owner if type(owner) is _NativeRelocationAdmission
            and getattr(still_current, "__func__", None) is _NativeRelocationAdmission.current
            else None)

    def check_cancelled(self):
        if (self._still_current() is not True or not self._scope.bound()
                or not _lock_ok(self._lock)
                or not _admitted_execution_current(self._scope, self._lock, self._still_current)
                or sqlite_source_stamp(self._scope.database) != self._stamp):
            raise RuntimeError("organizer_review_revoked")


def _execute_reviewed_entry(scope, entry, stamp, *, shared_lock, still_current,
                            receipt_current, manifest=None, accepted=None):
    from ..artifact_runtime import LibraryMaintenanceBrokerImpl
    from ..plugin_api import LibraryMutationRequest

    invoked = False
    lease = None
    admission = getattr(still_current, "__self__", None)
    try:
        old = scope.root / scope.directory / entry.current
        new = scope.root / scope.directory / entry.proposed
        classification = entry.operation == "classify"
        owner = scope.root / scope.directory
        if (not old.is_relative_to(owner) or not new.is_relative_to(owner)
                or ".." in old.parts or ".." in new.parts
                or (not classification and old.parent != new.parent)
                or (classification and (old.parent == new.parent
                    or new.parent.resolve() != new.parent))
                or not old.is_file() or new.exists() or new.is_symlink()
                or scope.storage.placement_for_path(new) is not None):
            return {"status": "blocked", "changed": 0}
        broker = LibraryMaintenanceBrokerImpl(scope.service)
        plan = broker.plan(LibraryMutationRequest(
            "normalize_filename", placement_id=entry.placement_id))
        row = scope.storage.placement_get(entry.placement_id)
        if (not row or row.get("identity_id") != scope.identity
                or row.get("path") != str(old)
                or plan.operation != "normalize_filename"
                or plan.destructive is not False
                or (not classification and (plan.changes != (old.name, new.name)
                    or plan.facts.get("new_filename") != new.name))
                or (classification and (plan.changes != (old.name, plan.facts.get("new_filename"))
                    or (old.name != new.name and (
                        row.get("provider_id") is None
                        or new.name != plan.facts.get("new_filename")))))
                or not scope.bound()
                or sqlite_source_stamp(scope.database) != stamp
                or still_current() is not True
                or not _lock_ok(shared_lock)
                or not _admitted_execution_current(scope, shared_lock, still_current)):
            return {"status": "blocked", "changed": 0}
        # The reviewed placement identifies bytes, not merely a filename.
        # Bound the final physical check by the same review budget.
        from .derived_variant_publication import _verified_variant_file
        from .library_organizer_review import _MAX_HASH_BYTES
        artifact_id = row.get("artifact_id")
        size = old.stat().st_size
        if (type(artifact_id) is not str or not artifact_id.startswith("sha256:")
                or not 0 < size <= _MAX_HASH_BYTES):
            return {"status": "blocked", "changed": 0}
        digest = artifact_id.removeprefix("sha256:")
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            return {"status": "blocked", "changed": 0}
        # Write-ahead intent is outside SQLite freshness and library paths.
        # Only the independently admitted disposable route uses the journal;
        # historical isolated component recipes retain their old contract.
        journal_token = None
        if (type(admission) is _NativeRelocationAdmission
                and admission._disposable_authority is not None):
            from .library_organizer_file_lease import _RelocationFileLease
            from .library_organizer_recovery_journal import begin_relocation

            if admission._file_lease is not None:
                return {"status": "blocked", "changed": 0}
            lease = _RelocationFileLease(admission._disposable_authority.base, old, new)
            admission._file_lease = lease
        if manifest is not None:
            from .library_organizer_pilot_manifest import _PilotManifest
            if (type(manifest) is not _PilotManifest
                    or not shared_lock.strict_current()
                    or not manifest.entry_current(scope, accepted, entry, _leased_file=lease)
                    or still_current() is not True):
                return {"status": "blocked", "changed": 0}
        if lease is not None:
            if still_current() is not True:
                return {"status": "blocked", "changed": 0}
            journal_token = begin_relocation(scope, shared_lock, entry, row, size, _leased_file=lease)
            if still_current() is not True:
                return {"status": "blocked", "changed": 0}
        invoked = True
        control = _ReviewedRelocationControl(scope, shared_lock, stamp, still_current)
        result = (broker._run_filename_relocation(plan, control, classified_target=new)
                  if classification else broker.run(plan, control))
        post_stamp = sqlite_source_stamp(scope.database)
        if post_stamp is None:
            return {"status": "recovery_required", "changed": None}
        current = scope.storage.placement_get(entry.placement_id)
        if (not current or current.get("path") != str(new)
                or current.get("artifact_id") != row.get("artifact_id")
                or current.get("identity_id") != scope.identity
                or current.get("provider_id") != row.get("provider_id")
                or current.get("source_item_id") != row.get("source_item_id")
                or current.get("state") != row.get("state")
                or not new.is_file() or new.is_symlink()
                or old.exists() or old.is_symlink()
                or result.ok is not True or result.warnings or result.changed != 1):
            return {"status": "recovery_required", "changed": None}
        # A successful writer return is not a substitute for the named
        # physical proof. Reuse the no-follow Core verifier; never attempt
        # an additional write or rollback on a failed postcheck.
        with _verified_variant_file(
                new, digest, expected_size=size,
                **({"_leased_file": lease} if lease is not None else {})) as recheck:
            recheck()
            if (sqlite_source_stamp(scope.database) != post_stamp
                    or scope.storage.placement_get(entry.placement_id) != current
                    or scope.storage.placement_for_path(old) is not None
                    or old.exists() or old.is_symlink()):
                return {"status": "recovery_required", "changed": None}
            recheck()
        if (sqlite_source_stamp(scope.database) != post_stamp
                or receipt_current(post_stamp) is not True or not scope.bound()
                or not _lock_ok(shared_lock)
                or not _admitted_execution_current(scope, shared_lock, still_current)):
            return {"status": "recovery_required", "changed": None}
        if journal_token is not None:
            from .library_organizer_recovery_journal import complete_relocation
            complete_relocation(scope, shared_lock, journal_token, _leased_file=lease)
        return {"status": "classified" if classification else "renamed", "changed": 1}
    except Exception:
        return {"status": "recovery_required" if invoked else "blocked",
                "changed": None if invoked else 0}
    finally:
        if lease is not None:
            if not lease.current():
                admission._revoked = True
            lease.close()
            admission._file_lease = None


class _NativeRelocationAdmission:
    """Positive technical admission, NOT production permission.

    The native worker owns this private witness; it is never a plugin DTO,
    public mutation request, preference, or a grant to open the policy hold.
    """
    def __init__(self, scope, plan, lock, *, view_current, handoff_current):
        self._scope = scope
        self._plan = plan
        self._lock = lock
        self._view_current = view_current
        self._handoff_current = handoff_current
        self._stamp = plan.anchor.stamp
        self._revoked = False
        self._disposable_authority = None
        self._file_lease = None

    def _check(self, stamp, *, db=None, initial=True):
        from ..locking import InterProcessLock
        from .canonical_recovery import acquisition_lock_file

        if self._revoked:
            return False
        try:
            valid = (type(self._lock) is InterProcessLock
                     and self._lock.path == acquisition_lock_file(create=False)
                     and self._lock.strict_current()
                     and (self._disposable_authority is None
                          or self._disposable_authority.current(self._scope, self._lock))
                     and (self._file_lease is None or self._file_lease.current())
                     and type(self._plan) is OrganizerDryRunPlan
                     and self._plan.scope is self._scope
                     and self._plan.anchor.scope is self._scope
                     and self._plan.confirmed is True
                     and self._plan.executable is False
                     and native_relocation_entries(self._plan.entries)
                     and self._view_current() is True
                     and self._handoff_current(receipt_stamp=stamp, memory_only=db is not None) is True
                     and (self._scope.bound() if db is None else self._scope.current())
                     and (not initial or sqlite_source_stamp(self._scope.database) == stamp)
                     and self._lock.strict_current())
            if valid and db is not None:
                # The connection already holds BEGIN IMMEDIATE. No nested
                # Storage call or lock inversion is allowed at this boundary.
                valid = (
                    db.in_transaction
                    and db.execute("SELECT directory_name FROM identities WHERE identity_id=? LIMIT 2",
                                   (self._scope.identity,)).fetchall() == [(self._scope.directory,)]
                    and db.execute("SELECT identity_id FROM identities WHERE directory_name=? LIMIT 2",
                                   (self._scope.directory,)).fetchall() == [(self._scope.identity,)])
        except Exception:
            valid = False
        if not valid:
            self._revoked = True
        return valid

    def current(self):
        return self._check(self._stamp)

    def in_transaction(self, db, *, initial, storage, identity_id, old_path, new_path):
        try:
            if (storage is not self._scope.storage or identity_id != self._scope.identity
                    or type(initial) is not bool
                    or not self._check(self._stamp, db=db, initial=initial)):
                raise ValueError("review_scope_changed")
            owner = self._scope.root / self._scope.directory
            matches = [entry for entry in self._plan.entries
                       if owner / entry.current == old_path and owner / entry.proposed == new_path]
            if len(matches) != 1:
                raise ValueError("review_entry_changed")
            if self._disposable_authority is not None:
                if self._file_lease is None:
                    raise ValueError("review_file_lease_missing")
                self._file_lease.require_named(old_path)
                self._file_lease.require_named(new_path)
            expected = old_path if initial else new_path
            if db.execute(
                    "SELECT placement_id FROM placements WHERE path=? AND identity_id=? "
                    "AND state='present' LIMIT 2", (str(expected), identity_id)
            ).fetchall() != [(matches[0].placement_id,)]:
                raise ValueError("review_placement_changed")
            return True
        except Exception:
            self._revoked = True
            return False

    def accept_receipt(self, stamp):
        # The writer supplies the postcheck stamp, not the plugin or UI.
        # It must name the actual current SQLite source before rebinding.
        if stamp is None or not self._check(stamp):
            self._revoked = True
            return False
        self._stamp = stamp
        return True


def admit_native_reviewed_rename(manager, resolved, page, *, service, identity_id,
                                 confirmed=False, view_current):
    """Core-only one-shot worker; explicit consent and exact mounted review batch.

    No lock or database work on the UI thread: call the admission inside the
    admitted worker. A missing independent fence still refuses all writes.
    """
    from threading import Lock
    from ..locking import InterProcessLock
    from .canonical_recovery import acquisition_lock_file
    from .library_organizer_broker import take_native_organizer_rename

    if confirmed is not True or not callable(view_current):
        return None
    try:
        if view_current() is not True:
            return None
        pending = take_native_organizer_rename(
            manager, resolved, page, service=service, identity_id=identity_id)
        if pending is None:
            return None
        scope, report, plan, current = pending
    except Exception:
        return None

    guard = Lock()
    used = False

    def live():
        try:
            return view_current() is True and current() is True
        except Exception:
            return False

    def work():
        nonlocal used
        with guard:
            if used:
                return {"status": "blocked", "changed": 0}
            used = True
        if not live():
            return {"status": "blocked", "changed": 0}
        try:
            # Do not create/truncate an acquisition lock during maintenance.
            with InterProcessLock(acquisition_lock_file(create=False), existing_nofollow=True) as lock:
                return _run_native_reviewed_rename(
                    scope, report, plan, lock, view_current=view_current,
                    handoff_current=current)
        except Exception:
            return {"status": "blocked", "changed": 0}
    return work if live() else None


def _run_native_reviewed_rename(scope, report, plan, lock, *, view_current,
                                handoff_current, manifest=None, challenge=None):
    """Single native entry point, with optional exact pilot consent.

    Consent is additional evidence, not the independent execution fence.
    Both paths retain the existing writer and transaction admission.
    """
    admission = _NativeRelocationAdmission(
        scope, plan, lock, view_current=view_current, handoff_current=handoff_current)
    if not admission.current():
        return {"status": "blocked", "changed": 0}
    if manifest is not None:
        from .library_organizer_pilot_manifest import _PilotManifest
        if (type(manifest) is not _PilotManifest
                or manifest._scope is not scope or manifest._report is not report
                or manifest._plan is not plan
                or not manifest.confirm(challenge)
                or not admission.current()):
            return {"status": "blocked", "changed": 0}
        from .library_organizer_disposable import _disposable_authority
        admission._disposable_authority = _disposable_authority(
            scope, lock, _manifest=manifest)
    return execute_reviewed_rename(
        scope, report, plan, shared_lock=lock, confirmed=True,
        still_current=admission.current, receipt_current=admission.accept_receipt,
        manifest=manifest)


class _NativePilotConsent:
    """Private Core handoff; one attempt, including a refused attempt."""

    def __init__(self, pending, manifest, view_current):
        from threading import Lock
        self._pending = pending
        self._manifest = manifest
        self._view_current = view_current
        self._guard = Lock()
        self._used = False

    @property
    def entries(self):
        return self._manifest.entries

    @property
    def challenge(self):
        return self._manifest.challenge

    def execute(self, challenge):
        from ..locking import InterProcessLock
        from .canonical_recovery import acquisition_lock_file

        with self._guard:
            if self._used:
                return {"status": "blocked", "changed": 0}
            self._used = True
        scope, report, plan, current = self._pending
        try:
            with InterProcessLock(acquisition_lock_file(create=False),
                                  existing_nofollow=True) as lock:
                return _run_native_reviewed_rename(
                    scope, report, plan, lock, view_current=self._view_current,
                    handoff_current=current, manifest=self._manifest,
                    challenge=challenge)
        except Exception:
            return {"status": "blocked", "changed": 0}


def _prepare_native_pilot_rename(manager, resolved, page, *, service, identity_id,
                                 view_current):
    """Prepare exact consent from the installed activation on a Core worker.

    No lock is retained while waiting for consent. Execution reacquires the
    strict lease and rechecks the same manifest, plan and activation.
    Neither this handoff nor its challenge opens the production fence.
    """
    from ..locking import InterProcessLock
    from .canonical_recovery import acquisition_lock_file
    from .library_organizer_broker import take_native_organizer_rename
    from .library_organizer_pilot_manifest import prepare_pilot_manifest

    try:
        if not callable(view_current) or view_current() is not True:
            return None
        with InterProcessLock(acquisition_lock_file(create=False),
                              existing_nofollow=True) as lock:
            pending = take_native_organizer_rename(
                manager, resolved, page, service=service, identity_id=identity_id)
            if pending is None:
                return None
            scope, report, plan, current = pending
            admission = _NativeRelocationAdmission(
                scope, plan, lock, view_current=view_current, handoff_current=current)
            if not admission.current():
                return None
            manifest = prepare_pilot_manifest(scope, report, plan)
            if manifest is None or not admission.current():
                return None
            return _NativePilotConsent(pending, manifest, view_current)
    except Exception:
        return None
