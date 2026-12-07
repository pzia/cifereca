"""Trusted CoreUI preparation of the common agents export, without GTK widgets.

One assistant is bound to an existing rendered page lease. The shell dialog
supplies explicit scope choices and exact reviewed confirmation. State changes
are owner-thread only; frozen work may use the existing task broker with a
bounded owner-thread guard. No Core startup, active check or capture.
"""
from __future__ import annotations

from pathlib import Path
from threading import get_ident

from ..core.agent_dossier import _RUNTIME_MAX_BYTES, prepare_runtime_agent_dossier, select_agent_dossier_sections
from ..core.capture_vault import VaultError
from ..core.source_context import source_context_epoch
from ..plugin_api.capture_vault import CaptureScope, CaptureSummary
from .page_lifecycle_controller import _coordinates
from .passive_diagnostic_statistics import passive_statistics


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
        return plan.revoke() if plan is not None else True

    def close(self):
        cancelled = self.invalidate()
        self._closed = True
        return cancelled

    def _manual_http_port(self):
        if self._route != "diagnostics":
            raise VaultError("agent_dossier_invalid_scope")
        factory = getattr(self._manager.broker("capture.vault"), "for_plugin", None)
        port = factory("ui.page.diagnostics") if callable(factory) else None
        if port is None:
            raise VaultError("agent_dossier_stale")
        return port

    def begin_manual_http_list(self, *, owner_guard):
        self.invalidate()
        if not self._current():
            raise VaultError("agent_dossier_stale")
        vault = self._manual_http_port()
        serial = self._serial

        def current():
            return self._serial == serial and self._current()

        def work():
            if owner_guard(current) is not True:
                raise VaultError("agent_dossier_stale")
            scope = CaptureScope()
            choices = tuple(row for row in vault.sessions(scope)
                            if type(row) is CaptureSummary and row.scope == scope
                            and row.state == "completed" and 0 < row.payload_bytes <= _RUNTIME_MAX_BYTES)
            if owner_guard(current) is not True:
                raise VaultError("agent_dossier_stale")
            return choices

        return work

    def begin_prepare(self, *, destination: Path, selected=None, preset=None,
                      identity_wide_confirmed=False, global_journal_confirmed=False,
                      manual_http_capture_id=None, configuration_confirmed=False, reproduction_notes=None,
                      performance_confirmed=False, source_confirmed=False,
                      owner_guard=lambda check: check()):
        """Read only admitted producers after the shell obtains scope choices.

        Scope confirmation is distinct from the final ZIP confirmation. The
        global journal checkbox must be a separate explicit choice, never a
        side effect of selecting a preset. No account-wide scope is inferred.
        """
        self.invalidate()
        if not self._current():
            raise VaultError("agent_dossier_stale")
        if any(type(confirmation) is not bool for confirmation in (
                identity_wide_confirmed, global_journal_confirmed, configuration_confirmed,
                performance_confirmed, source_confirmed)):
            raise VaultError("agent_dossier_invalid_scope")
        authorized = ["versions", "contracts"]
        if identity_wide_confirmed and self._view.identity_id:
            authorized.append("context")
        if global_journal_confirmed:
            authorized.append("journal")
        if manual_http_capture_id is not None:
            authorized.append("captures")
        if configuration_confirmed:
            authorized.append("configuration")
        if reproduction_notes is not None:
            authorized.append("reproduction")
        if performance_confirmed:
            authorized.append("data")
        if source_confirmed:
            authorized.append("source")
        chosen = select_agent_dossier_sections(tuple(authorized), selected=selected, preset=preset)
        serial = self._serial
        monitor = getattr(self._window, "ui_perf", None) if "data" in chosen else None
        read_performance = getattr(monitor, "performance_report", None)
        covers = getattr(self._window, "covers", None) if "data" in chosen else None
        history = getattr(self._window, "history_cover_resolver", None) if "data" in chosen else None

        def read_passive():
            return passive_statistics(covers, history, monitor)

        def owner_current():
            return (self._serial == serial and self._current()
                    and ("data" not in chosen or (
                        getattr(self._window, "ui_perf", None) is monitor
                        and getattr(self._window, "covers", None) is covers
                        and getattr(self._window, "history_cover_resolver", None) is history)))

        def current():
            return owner_guard(owner_current)

        def commit_guard(admit):
            # Admission is ordered on the same thread as close/invalidate.
            # The worker waits without holding a plan lock; owner only checks
            # epochs and flips a flag, never writes the ZIP or waits for I/O.
            return owner_guard(lambda: owner_current() and admit())

        status = self._manager.broker("status") if "context" in chosen else None
        diagnostics = self._manager.broker("diagnostics") if "journal" in chosen else None
        capture_vault = self._manual_http_port() if "captures" in chosen else None
        configuration = getattr(self._service, "config", None) if "configuration" in chosen else None
        identity_id = self._view.identity_id
        allowed = tuple(authorized)

        def work():
            plan = prepare_runtime_agent_dossier(
                authorized=allowed, selected=chosen, destination=destination,
                is_current=current, identity_id=identity_id,
                identity_wide_authorized=identity_wide_confirmed,
                global_journal_authorized=global_journal_confirmed,
                status=status, diagnostics=diagnostics, commit_guard=commit_guard,
                manual_http_capture_id=manual_http_capture_id, capture_vault=capture_vault,
                configuration=configuration, reproduction_notes=reproduction_notes,
                performance_authorized=performance_confirmed, read_performance=read_performance,
                read_passive_statistics=read_passive,
                source_authorized=source_confirmed,
            )
            try:
                review = plan.review()
                if not current():
                    raise VaultError("agent_dossier_stale")
                return plan, review
            except BaseException:
                plan.revoke()
                raise

        return serial, work

    def accept_prepared(self, serial, result):
        plan, review = result
        if self._serial != serial or not self._current():
            plan.revoke()
            raise VaultError("agent_dossier_stale")
        self._plan, self._review_id = plan, review["review_id"]
        return review

    def prepare(self, **kwargs):
        serial, work = self.begin_prepare(**kwargs)
        return self.accept_prepared(serial, work())

    def begin_publish(self, *, review_id: str, destination: str, sha256_hex: str, confirmed=False):
        if not self._current():
            if get_ident() == self._owner_thread:
                self.invalidate()
            raise VaultError("agent_dossier_stale")
        if self._plan is None or type(review_id) is not str or review_id != self._review_id:
            raise VaultError("agent_dossier_stale")
        plan = self._plan
        # Reserve this review now, before scheduling. Keep the plan attached
        # so cancellation can still revoke it while the task is running.
        self._review_id = None

        def work():
            return plan.publish(review_id=review_id, destination=destination,
                                sha256_hex=sha256_hex, confirmed=confirmed)

        return work

    def publish(self, *, review_id: str, destination: str, sha256_hex: str, confirmed=False):
        """Only a response to this exact currently presented review may write."""
        work = self.begin_publish(review_id=review_id, destination=destination,
                                  sha256_hex=sha256_hex, confirmed=confirmed)
        plan = self._plan
        try:
            return work()
        finally:
            if self._plan is plan:
                self.invalidate()
