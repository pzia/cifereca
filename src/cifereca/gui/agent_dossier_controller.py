"""Trusted CoreUI preparation of the common agents export, without GTK widgets.

One assistant is bound to an existing rendered page lease. The shell's
future dialog supplies explicit scope choices and exact reviewed confirmation;
this module is not a plugin port. All calls are on the owner thread. The
caller must cancel on dialog closure or selection/destination edits. No
background task, Core startup, active check or capture is admitted here.
"""
from __future__ import annotations

from pathlib import Path
from threading import get_ident

from ..core.agent_dossier import prepare_runtime_agent_dossier, select_agent_dossier_sections
from ..core.capture_vault import VaultError
from ..core.source_context import source_context_epoch
from .page_lifecycle_controller import _coordinates


class AgentDossierController:
    def __init__(self, window, route: str):
        if route not in ("status", "diagnostics"):
            raise VaultError("agent_dossier_invalid_scope")
        self._window = window
        self._owner_thread = get_ident()
        self._route = route
        self._dispatcher = getattr(window, "_page_lifecycle_dispatcher", None)
        self._manager = getattr(window, "plugin_manager", None)
        self._service = getattr(window, "service", None)
        self._shell = getattr(window, "_shell_page_rebuild_token", None)
        self._view = self._dispatcher.current_view(route) if self._dispatcher is not None else None
        self._coordinates = _coordinates(window)
        self._plan = None
        self._review_id = None
        self._serial = 0
        self._closed = False
        self._epochs = self._read_epochs()
        if not self._current():
            raise VaultError("agent_dossier_stale")

    def _read_epochs(self):
        if self._service is None or self._manager is None:
            return None
        try:
            values = (source_context_epoch(self._service), self._service._account_context_epoch,
                      self._manager.registry_generation)
        except Exception:
            return None
        return values if all(type(value) is int and value >= 0 for value in values) else None

    def _current(self):
        window = self._window
        if (get_ident() != self._owner_thread or self._closed
                or getattr(window, "_closed", True) or self._view is None
                or self._epochs is None or self._shell is None
                or getattr(window, "_shell_page_rebuild_token", None) is not self._shell
                or getattr(window, "_page_lifecycle_dispatcher", None) is not self._dispatcher
                or getattr(window, "plugin_manager", None) is not self._manager
                or getattr(window, "service", None) is not self._service):
            return False
        try:
            mounted = self._dispatcher.current_view(self._route)
            return (mounted is not None and mounted.generation == self._view.generation
                    and mounted.identity_id == self._view.identity_id == self._coordinates[0]
                    and self._view.is_current() is True
                    and _coordinates(window) == self._coordinates
                    and self._read_epochs() == self._epochs)
        except Exception:
            return False

    def invalidate(self):
        """Every edit/cancel advances the assistant generation, even A-B-A."""
        if get_ident() != self._owner_thread:
            raise VaultError("agent_dossier_stale")
        self._serial += 1
        plan, self._plan = self._plan, None
        self._review_id = None
        if plan is not None:
            plan.revoke()

    def close(self):
        self.invalidate()
        self._closed = True

    def prepare(self, *, destination: Path, selected=None, preset=None,
                identity_wide_confirmed=False, global_journal_confirmed=False):
        """Read only admitted producers after the shell obtains scope choices.

        Scope confirmation is distinct from the final ZIP confirmation. The
        global journal checkbox must be a separate explicit choice, never a
        side effect of selecting a preset. No account-wide scope is inferred.
        """
        self.invalidate()
        if not self._current():
            raise VaultError("agent_dossier_stale")
        if type(identity_wide_confirmed) is not bool or type(global_journal_confirmed) is not bool:
            raise VaultError("agent_dossier_invalid_scope")
        authorized = ["versions", "contracts"]
        if identity_wide_confirmed and self._view.identity_id:
            authorized.append("context")
        if global_journal_confirmed:
            authorized.append("journal")
        chosen = select_agent_dossier_sections(tuple(authorized), selected=selected, preset=preset)
        serial = self._serial

        def current():
            return self._serial == serial and self._current()

        status = self._manager.broker("status") if "context" in chosen else None
        diagnostics = self._manager.broker("diagnostics") if "journal" in chosen else None
        plan = prepare_runtime_agent_dossier(
            authorized=tuple(authorized), selected=chosen, destination=destination,
            is_current=current, identity_id=self._view.identity_id,
            identity_wide_authorized=identity_wide_confirmed,
            global_journal_authorized=global_journal_confirmed,
            status=status, diagnostics=diagnostics,
        )
        try:
            review = plan.review()
            if not current():
                raise VaultError("agent_dossier_stale")
        except BaseException:
            plan.revoke()
            raise
        self._plan, self._review_id = plan, review["review_id"]
        return review

    def publish(self, *, review_id: str, destination: str, sha256_hex: str, confirmed=False):
        """Only a response to this exact currently presented review may write."""
        if not self._current():
            if get_ident() == self._owner_thread:
                self.invalidate()
            raise VaultError("agent_dossier_stale")
        if self._plan is None or type(review_id) is not str or review_id != self._review_id:
            raise VaultError("agent_dossier_stale")
        plan = self._plan
        try:
            return plan.publish(review_id=review_id, destination=destination,
                                sha256_hex=sha256_hex, confirmed=confirmed)
        finally:
            # A late callback for an old review must not consume a newer one.
            if self._plan is plan:
                self.invalidate()
