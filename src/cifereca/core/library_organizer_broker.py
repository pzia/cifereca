"""Core implementation of the #7087 read-only port; not yet registered.

One active page; no persistent plan, mutation or provider call. Host must
later bind the broker lifetime to the enabled contribution and revoke it
on deactivation. The native UI retains its existing path until migration.
"""
from dataclasses import replace
import secrets
import threading

from ..plugin_api.library_organizer import (
    OrganizerFileAdvice, OrganizerGroupAdvice, OrganizerPageAdvice, OrganizerDryRunAdvice,
)
from .library_organizer_review import (
    admit_organizer_review, run_organizer_review, select_organizer_keeper_advice,
)
from .library_sqlite_freshness import sqlite_source_stamp
from .library_organizer_plan import native_relocation_entries
from .library_organizer_plan import prepare_organizer_dry_run, confirm_organizer_dry_run
from .canonical_keeper_review import review_canonical_keeper


def _native_review_witness(page):
    """Core's immutable consent facts; object identity alone is insufficient."""
    if (type(page) is not OrganizerPageAdvice
            or type(page.token) is not str or len(page.token) != 64
            or any(ch not in "0123456789abcdef" for ch in page.token)
            or page.mutation_authorized is not False
            or type(page.dry_run_state) is not str or page.dry_run_state != "confirmed"
            or type(page.dry_run_group) not in (int, type(None))
            or type(page.dry_run_rename_only) is not bool
            or type(page.dry_run_excluded) is not int or page.dry_run_excluded < 0
            or type(page.dry_run_entries) is not tuple
            or not 1 <= len(page.dry_run_entries) <= 4):
        return None
    facts = []
    for entry in page.dry_run_entries:
        if type(entry) is not OrganizerDryRunAdvice:
            return None
        values = (entry.operation, entry.current, entry.proposed, entry.state)
        if any(type(value) is not str for value in values):
            return None
        facts.append(values)
    return (page.token, page.dry_run_group, page.dry_run_rename_only,
            page.dry_run_excluded, tuple(facts))


class LibraryOrganizerReadBrokerImpl:
    def __init__(self, service):
        self._service = service
        self._lock = threading.Lock()
        self._active = None
        self._dry_run = None
        # A tiny independent gate signals exact-token revocation without
        # waiting for a worker holding the review/Storage lock.
        self._cancel_gate = threading.Lock()
        self._review_cancel = threading.Event()
        self._cancel_target = None

    def _new_review(self):
        with self._cancel_gate:
            self._review_cancel.set()
            self._review_cancel = threading.Event()
            self._cancel_target = None

    def _publish_token(self, token):
        with self._cancel_gate:
            if self._review_cancel.is_set():
                return False
            self._cancel_target = token
            return True

    def _project(self, scope, result, stamp):
        if (type(result) is not dict or result.get("mutation_authorized") is not False
                or self._review_cancel.is_set()
                or not scope.bound() or sqlite_source_stamp(scope.database) != stamp):
            return None
        page = OrganizerPageAdvice(
            token=secrets.token_hex(32), page=result["page"],
            placement_count=result["placement_count"], group_count=result["group_count"],
            groups=tuple(OrganizerGroupAdvice(
                reason=g["reason"], copies=g["copies"], category=g["category_advice"],
                category_evidence=g["category_evidence"], keeper=g["keeper"],
                files=tuple(OrganizerFileAdvice(
                    f["current"], f["proposed_name"], f["reason"],
                    f.get("classified_path_advice"), f.get("classified_path_reason"),
                ) for f in g["files"]),
            ) for g in result["groups"]),
            eligible=len(result["keeper_advice"].eligible), selected=0,
            has_more=result["next_cursor"] is not None,
            inventory_status=result["inventory_status"],
            summary=result["summary"],
        )
        if not self._publish_token(page.token):
            return None
        self._dry_run = None
        self._active = (scope, result, stamp, page)
        return page

    def _current(self, token):
        if (type(token) is not str or len(token) != 64
                or any(ch not in "0123456789abcdef" for ch in token)
                or self._active is None or self._review_cancel.is_set()):
            return None
        scope, result, stamp, page = self._active
        if token != page.token:
            return None
        if not scope.bound() or sqlite_source_stamp(scope.database) != stamp:
            self._dry_run = None
            self._active = None
            return None
        return None if self._review_cancel.is_set() else self._active

    def preview(self, *, identity_id, confirmed=False, view="all", cancelled=None):
        if confirmed is not True or type(identity_id) is not str:
            return None
        with self._lock:
            self._active = None
            self._dry_run = None
            self._new_review()
            def stopped():
                return self._review_cancel.is_set() or (
                    cancelled is not None and cancelled() is not False)
            try:
                if stopped():
                    return None
                scope = admit_organizer_review(self._service)
                if scope is None or scope.identity != identity_id or not scope.bound():
                    return None
                stamp = sqlite_source_stamp(scope.database)
                if stamp is None:
                    return None
                result = run_organizer_review(self._service, scope, view=view, cancelled=stopped)
                return None if stopped() else self._project(scope, result, stamp)
            except Exception:
                return None

    def next_page(self, *, token, confirmed=False, cancelled=None):
        if confirmed is not True:
            return None
        with self._lock:
            try:
                active = self._current(token)
                if active is None:
                    return None
                scope, result, stamp, page = active
                if not page.has_more or page.selected or page.dry_run_state:
                    return None
                self._active = None
                def stopped():
                    return self._review_cancel.is_set() or (
                        cancelled is not None and cancelled() is not False)
                fresh = run_organizer_review(
                    self._service, scope, cursor=result["next_cursor"], cancelled=stopped)
                return None if stopped() else self._project(scope, fresh, stamp)
            except Exception:
                self._active = None
                return None

    def select_all_advice(self, *, token, confirmed=False):
        if confirmed is not True:
            return None
        with self._lock:
            try:
                active = self._current(token)
                if active is None:
                    return None
                scope, result, stamp, page = active
                if not page.eligible or page.selected or page.dry_run_state:
                    return None
                # SQLite's stamp cannot detect a replaced or missing file.
                # Refresh each previously eligible group's physical/dependency
                # evidence on this worker, without widening the reviewed page.
                eligible = {choice.artifact_id for choice in result["keeper_advice"].eligible}
                for review in result["keeper_reviews"]:
                    if review.artifact_id not in eligible:
                        continue
                    if (self._current(token) is None
                            or review_canonical_keeper(
                                scope.storage, library_root=scope.root,
                                identity_id=scope.identity, artifact_id=review.artifact_id,
                            ) != review):
                        self._active = None
                        return None
                selected = select_organizer_keeper_advice(
                    scope, result, confirmed=True, cancelled=self._review_cancel.is_set)
                if (selected is None or selected.executable is not False
                        or self._current(token) is None):
                    self._active = None
                    return None
                updated = replace(page, selected=len(selected.preselected))
                self._active = (scope, result, stamp, updated)
                return updated
            except Exception:
                self._active = None
                return None

    def _review_dry_run(self, token, confirmed, *, confirm, group_index=None,
                        rename_only=False):
        if confirmed is not True:
            return None
        with self._lock:
            try:
                active = self._current(token)
                if active is None:
                    return None
                scope, report, stamp, page = active
                if confirm:
                    if page.dry_run_state != "prepared" or self._dry_run is None:
                        return None
                    plan = confirm_organizer_dry_run(
                        scope, report, self._dry_run, confirmed=True,
                        cancelled=self._review_cancel.is_set)
                else:
                    if page.dry_run_state not in ("", "empty"):
                        return None
                    plan = prepare_organizer_dry_run(
                        scope, report, confirmed=True, group_index=group_index,
                        rename_only=rename_only, cancelled=self._review_cancel.is_set)
                if (plan is None or (not plan.entries and not plan.rename_only)
                        or plan.executable is not False
                        or plan.confirmed is not confirm or self._current(token) is None):
                    self._active = self._dry_run = None
                    return None
                updated = replace(page, token=secrets.token_hex(32),
                    dry_run_state=("confirmed" if confirm else "prepared" if plan.entries else "empty"),
                    dry_run_group=plan.group_index,
                    dry_run_rename_only=plan.rename_only,
                    dry_run_excluded=plan.excluded_count,
                    dry_run_entries=tuple(OrganizerDryRunAdvice(
                        e.operation, e.current, e.proposed, e.state) for e in plan.entries))
                if not self._publish_token(updated.token):
                    self._active = self._dry_run = None
                    return None
                self._dry_run = plan if plan.entries else None
                self._active = (scope, report, stamp, updated)
                return updated
            except Exception:
                self._active = self._dry_run = None
                return None

    def prepare_dry_run(self, *, token, confirmed=False, group_index=None, rename_only=False):
        return self._review_dry_run(token, confirmed, confirm=False, group_index=group_index,
                                    rename_only=rename_only)

    def confirm_dry_run(self, *, token, confirmed=False):
        return self._review_dry_run(token, confirmed, confirm=True)

    def _take_native_rename(self, page, *, service, identity_id):
        """One exact confirmed review, private host handoff, NOT permission."""
        with self._lock:
            if type(page) is not OrganizerPageAdvice or self._active is None:
                return None
            scope, report, stamp, active_page = self._active
            plan = self._dry_run
            witness = _native_review_witness(page)
            if (witness is None or active_page is not page or self._service is not service
                    or scope.identity != identity_id
                    or page.dry_run_state != "confirmed"
                    or page.mutation_authorized is not False
                    or plan is None or plan.confirmed is not True
                    or plan.executable is not False
                    or not native_relocation_entries(plan.entries)
                    or page.dry_run_group != plan.group_index
                    or page.dry_run_rename_only is not plan.rename_only
                    or page.dry_run_excluded != plan.excluded_count
                    or type(page.dry_run_entries) is not tuple
                    or page.dry_run_entries != tuple(OrganizerDryRunAdvice(
                        e.operation, e.current, e.proposed, e.state) for e in plan.entries)
                    or self._current(page.token) is None):
                return None
            # Consume only the private handoff; the visible simulation stays
            # read-only and may still be cancelled or revised.
            self._dry_run = None
            cancellation = self._review_cancel

        revoked = False

        def current(*, receipt_stamp=None, memory_only=False):
            nonlocal revoked
            # In SQLite's write transaction never wait for the review lock:
            # another preview may hold it while waiting for Storage. The
            # transaction separately verifies the profile binding and stamp.
            if not self._lock.acquire(blocking=not memory_only):
                revoked = True
                return False
            try:
                if revoked or cancellation.is_set():
                    return False
                expected = stamp if receipt_stamp is None else receipt_stamp
                active = self._active
                try:
                    valid = (active is not None and active[0] is scope
                             and active[1] is report and active[2] == stamp
                             and active[3] is page
                             and _native_review_witness(page) == witness
                             and (scope.current() if memory_only else
                                  scope.bound() and sqlite_source_stamp(scope.database) == expected))
                except Exception:
                    valid = False
                if not valid:
                    revoked = True
                return valid and not revoked and not cancellation.is_set()
            finally:
                self._lock.release()

        return scope, report, plan, current

    def revise_dry_run(self, *, token, confirmed=False):
        """Discard advice and return to the exact reviewed page, never execute."""
        if confirmed is not True:
            return None
        with self._lock:
            try:
                active = self._current(token)
                if active is None:
                    return None
                scope, report, stamp, page = active
                if not page.dry_run_state and not page.selected:
                    return None
                anchor = report["review_anchor"]
                fresh = run_organizer_review(
                    scope.service, scope, cursor=anchor,
                    cancelled=self._review_cancel.is_set)
                if fresh != report or self._current(token) is None:
                    self._active = self._dry_run = None
                    return None
                # _project rotates the token and drops both the keeper
                # selection and the previous dry-run, including confirmation.
                return self._project(scope, fresh, stamp)
            except Exception:
                self._active = self._dry_run = None
                return None

    def cancel(self, *, token):
        # The target remains registered even while next_page temporarily
        # clears _active. A stale token cannot cancel a later page.
        with self._cancel_gate:
            if type(token) is not str or token != self._cancel_target:
                return
            cancellation = self._review_cancel
            cancellation.set()
        if self._lock.acquire(blocking=False):
            try:
                if self._review_cancel is cancellation:
                    self._active = self._dry_run = None
            finally:
                self._lock.release()

    def revoke(self):
        """Host-only lifetime boundary; not part of the public protocol."""
        with self._cancel_gate:
            self._review_cancel.set()
        with self._lock:
            self._new_review()
            self._active = self._dry_run = None


def take_native_organizer_rename(manager, resolved, page, *, service, identity_id):
    """Resolve only the existing activation's private plan; no plugin writer.

    The future native consent/worker must separately revalidate the returned
    lease and use the existing Core execution fence. This handoff never
    executes or authorizes a rename.
    """
    from .activation_scoped_broker import ActivationBrokerResolver, _ActivationReadLease

    try:
        plugin_id, plugin_service = resolved.plugin_id, resolved.service
        generation = resolved.registry_generation
        record = manager._records.get(plugin_id)
        if (type(plugin_id) is not str or record is None
                or record.service is not plugin_service):
            return None
        resolver = record.activation_brokers

        def live():
            return (manager._registry_generation == generation
                    and resolved.registry_generation == generation
                    and resolved.plugin_id == plugin_id
                    and resolved.service is plugin_service
                    and manager.service(plugin_id) is plugin_service
                    and manager._records.get(plugin_id) is record
                    and record.service is plugin_service
                    and record.activation_brokers is resolver)

        if not live():
            return None
        if type(resolver) is not ActivationBrokerResolver or resolver.current() is not True:
            return None
        with resolver._lock:
            lease = resolver._scoped.get("library.organizer.read")
        if (type(lease) is not _ActivationReadLease
                or type(lease._reader) is not LibraryOrganizerReadBrokerImpl
                or not live() or resolver.current() is not True):
            return None
        reader = lease._reader
        result = reader._take_native_rename(
            page, service=service, identity_id=identity_id)
        if result is None:
            return None
        scope, report, plan, current = result

        revoked = threading.Event()

        def still_current(*, receipt_stamp=None, memory_only=False):
            if revoked.is_set():
                return False
            try:
                if not resolver._lock.acquire(blocking=not memory_only):
                    revoked.set()
                    return False
                try:
                    registered = resolver._scoped.get("library.organizer.read") is lease
                finally:
                    resolver._lock.release()
                valid = (registered and live() and resolver.current() is True
                         and lease._reader is reader and lease._current() is True
                         and current(receipt_stamp=receipt_stamp, memory_only=memory_only) is True)
            except Exception:
                valid = False
            if not valid:
                revoked.set()
            return valid and not revoked.is_set()

        return (scope, report, plan, still_current) if still_current() else None
    except Exception:
        return None
