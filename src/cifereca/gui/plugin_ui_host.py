"""GTK adapter implementing the public plugin UI host contracts.

MainWindow owns identity, routes, listeners and widget lifetime. This adapter
only forwards public contributions to that owner; plugins consume plugin_api.
"""
from __future__ import annotations

from typing import Any, TYPE_CHECKING

from ..plugin_api import BookRef
from .action_widgets import AdaptiveActionBar, action_button
from .public_book_view import PublicBookMasterDetailView

if TYPE_CHECKING:
    from .main_window import MainWindow


class _UiHost:
    def __init__(self, window: "MainWindow", action_context=None) -> None:
        self.window = window
        self._action_context = action_context
        self._status_page = False
        self._agent_dossier_route = None
        self._performance_generation = getattr(window, "_shell_page_rebuild_token", None)
    def _window_alive(self) -> bool:
        return not getattr(self.window, "_closed", False)
    def toast(self, message: str, timeout: int = 3) -> None:
        # Toasts may be emitted by a plugin callback after MainWindow closes.
        if not self._window_alive():
            return
        self.window.toast(message, timeout)
    def _performance_monitor(self):
        from cifereca.plugin_api import UnsupportedOperation
        if (not self._window_alive()
                or getattr(self.window, "_shell_page_rebuild_token", None)
                is not self._performance_generation):
            raise UnsupportedOperation("Observation des performances indisponible.")
        monitor = getattr(self.window, "ui_perf", None)
        if (monitor is None
                or not callable(getattr(monitor, "performance_report", None))
                or not callable(getattr(monitor, "enable_detailed_capture", None))):
            raise UnsupportedOperation("Observation des performances indisponible.")
        return monitor

    def performance_report(self) -> dict[str, Any]:
        """Read the existing observer without enabling collection or I/O."""
        from cifereca.plugin_api import UnsupportedOperation
        monitor = self._performance_monitor()
        try:
            report = monitor.performance_report()
            if type(report) is not dict or report.get("schema") != "cifereca.performance.phases/1":
                raise ValueError("invalid_performance_report")
            return report
        except Exception:
            raise UnsupportedOperation("Rapport de performances indisponible.") from None

    def set_performance_capture(self, enabled: bool) -> dict[str, Any]:
        """An explicit, exact boolean; never a toggle on page construction."""
        from cifereca.plugin_api import UnsupportedOperation
        if type(enabled) is not bool:
            raise ValueError("invalid_performance_capture_option")
        monitor = self._performance_monitor()
        try:
            monitor.enable_detailed_capture(enabled)
        except Exception:
            raise UnsupportedOperation("Capture de performances indisponible.") from None
        return self.performance_report()

    def action_context(self):
        if self._action_context is None:
            from cifereca.plugin_api import UiActionContext
            route = self.window.view_stack.get_visible_child_name() if hasattr(self.window, "view_stack") else ""
            identity = getattr(getattr(self.window, "service", None), "current_identity", None)
            identity_id = getattr(identity, "identity_id", "")
            self._action_context = UiActionContext(
                target="page", route=route,
                identity_id=identity_id if isinstance(identity_id, str) else "",
            )
        return self._action_context
    def refresh_context(self) -> None:
        if not self._window_alive():
            return
        route = self.action_context().route
        if route in {"library", "recent"}:
            self.window.refresh_library(False)
            # The library refresh can synchronously close MainWindow.
            if self._window_alive():
                self.window.refresh_recent()
        elif route == "search":
            self.window.run_search(False)
    def current_book(self):
        return self.action_context().book
    def detail_sections(self):
        return ()
    def refresh_detail(self) -> None:
        self.refresh_context()
    def open_plugin_settings(self, plugin_id: str) -> None:
        if not self._window_alive():
            return
        self.window.navigate("plugins")
        if not self._window_alive():
            return
        # Reentrant navigation may have selected another page. Do not focus
        # controls belonging to an inactive (or detached) plugin manager.
        stack = getattr(self.window, "view_stack", None)
        if stack is not None and stack.get_visible_child_name() != "plugins":
            return
        page = getattr(self.window, "plugins_page", None)
        opener = getattr(page, "focus_plugin", None)
        if callable(opener):
            opener(plugin_id)
    def has_route(self, route: str) -> bool:
        return self._window_alive() and route in getattr(self.window, "_pages", {})

    def confirm_status_recipe(self, option, view, completed) -> bool:
        if not self._status_page or not self._window_alive():
            return False
        if getattr(self.window, "_shell_page_rebuild_token", None) is not self._performance_generation:
            return False
        from .status_page_actions import confirm_recipe
        return confirm_recipe(self, option, view, completed)

    def open_agent_dossier(self, view) -> bool:
        """Open the shell assistant for the route assigned to this host."""
        if (self._agent_dossier_route is None or not self._window_alive()
                or getattr(view, "route", None) != self._agent_dossier_route
                or getattr(self.window, "_shell_page_rebuild_token", None) is not self._performance_generation):
            return False
        from .agent_dossier_dialog import open_agent_dossier
        return open_agent_dossier(self.window, view)

    def dismiss_agent_dossier(self, view) -> None:
        if (self._agent_dossier_route is not None
                and getattr(view, "route", None) == self._agent_dossier_route):
            from .agent_dossier_dialog import dismiss_agent_dossier
            dismiss_agent_dossier(self.window, view)

    def navigate(self, route: str) -> None:
        if self._window_alive():
            self.window.navigate(route)
    def open_book_detail(self, book: BookRef, *, identity_id: str | None = None) -> bool:
        if not self._window_alive():
            return False
        return self.window.open_book_detail(book, identity_id=identity_id)
    def search_books(
        self, query: str, *, field: str = "title",
        online: bool = False, identity_id: str | None = None,
        providers: tuple[str, ...] = (),
    ) -> bool:
        if not self._window_alive():
            return False
        # Preserve the legacy public host contract for the default route:
        # existing GTK harnesses and plugins accept no providers keyword.
        # Only a caller explicitly narrowing the scope uses the extension.
        if providers:
            return self.window.search_books(
                query, field=field, online=online, identity_id=identity_id,
                providers=providers,
            )
        return self.window.search_books(
            query, field=field, online=online, identity_id=identity_id,
        )
    def public_notice_cover_ref(
        self, item: object, *, identity_id: str,
    ) -> object | None:
        """Public, read-only Core admission of an exact Search C document.

        A recommendations plugin may share the already published public C
        miniature but must never import Core internals or mint a reference
        from ISBN, title, URL, affinity or provider metadata. The active
        identity and live host are verified before any proof is consulted.
        The Core validator itself is pure: no GTK SQLite/HTTP/image IO.
        """
        if (not self._window_alive()
                or type(identity_id) is not str or not identity_id):
            return None
        service = getattr(self.window, "service", None)
        current = getattr(getattr(service, "current_identity", None),
                          "identity_id", None)
        if type(current) is not str or current != identity_id:
            return None
        from ..core.notice_c_known_projection import (
            matching_live_public_canonical_ref,
        )
        from ..core.notice_c_recommendation_known import known_public_c_binding_facts
        known = known_public_c_binding_facts(item)
        if known is not None:
            return known[0]
        return matching_live_public_canonical_ref(
            item, identity_id=identity_id,
        )

    def public_notice_cover_binding(
        self, item: object, *, identity_id: str,
    ) -> tuple[object, object] | None:
        """Optional exact C reference + opaque Core-owned epoch receipt."""
        if not self._window_alive():
            return None
        from .plugin_public_c_binding import issue_public_c_binding
        return issue_public_c_binding(self.window, item, identity_id=identity_id)

    def public_notice_group_cover_binding(
        self, item: object, *, members: tuple[object, ...], identity_id: str,
    ) -> tuple[object, object] | None:
        """Same-revision native C group paint receipt; no ranking key input."""
        if not self._window_alive():
            return None
        from .plugin_public_c_binding import issue_public_c_group_binding
        return issue_public_c_group_binding(
            self.window, item, members=members, identity_id=identity_id,
        )

    def public_notice_alternative_fields(
        self, item: object, *, identity_id: str, document: object,
        receipt: object, catalogue_sources: tuple[str, ...] = (),
    ):
        """Optional passive fields for the original, current known-C row.

        The plugin forwards its existing opaque receipt unchanged. No new
        receipt, rights, provider operation or SQLite read is performed.
        """
        if not self._window_alive():
            return ()
        from .plugin_public_c_binding import public_c_binding_contains, public_c_binding_revision
        if (not public_c_binding_contains(receipt, item)
                or type(identity_id) is not str or receipt.identity_id != identity_id
                or public_c_binding_revision(self.window, document, receipt) is None):
            return ()
        from ..core.notice_c_recommendation_known import known_public_c_alternative_hits
        from .search_known_public_c_bibliography import _render_known_public_alternatives

        hits = known_public_c_alternative_hits(item)
        if not hits:
            return ()
        section = _render_known_public_alternatives(
            item.metadata.get("notice_c_source_alternatives"), hits,
            catalogue_sources=catalogue_sources,
        )
        return section.fields if section is not None else ()

    def public_notice_primary_age_fields(
        self, item: object, *, identity_id: str, document: object,
        receipt: object, catalogue_sources: tuple[str, ...] = (),
    ):
        """Source-attested age on an original known-C Recommendations receipt.

        No provider callbacks, metadata inference, SQL or GTK creation here.
        The immutable source packet must still match the exact published row.
        """
        if (not self._window_alive()
                or type(catalogue_sources) is not tuple
                or len(catalogue_sources) > 128
                or any(type(source) is not str for source in catalogue_sources)):
            return ()
        from .plugin_public_c_binding import public_c_binding_contains, public_c_binding_revision
        if (not public_c_binding_contains(receipt, item)
                or type(identity_id) is not str or receipt.identity_id != identity_id
                or public_c_binding_revision(self.window, document, receipt) is None):
            return ()
        from ..core.notice_c_recommendation_known import known_public_c_primary_hit
        hit = known_public_c_primary_hit(item)
        if (hit is None or hit.age_observation is None
                or catalogue_sources and hit.provider_id not in catalogue_sources):
            return ()
        age = hit.age_observation
        ranges = age.filter_ranges()
        meta = item.metadata
        evidence = meta.get("bibliography_evidence")
        if (not 1 <= len(ranges) <= 16
                or type(evidence) is not dict
                or evidence.get("youth_age") != age.wire()
                or type(meta.get("youth_age_ranges")) is not list
                or meta["youth_age_ranges"] != ranges):
            return ()
        from datetime import datetime, timezone
        from dataclasses import replace
        from ..plugin_api import Provenance, YouthAgeRange
        from ..book_detail_metadata import detail_metadata_fields

        try:
            observed = datetime.fromtimestamp(hit.observed_at, timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError, TypeError):
            return ()
        provenance = Provenance(
            source=age.source_field, provider_id=hit.provider_id,
            source_id=hit.record_id, observed_at=observed,
        )
        typed = tuple(YouthAgeRange(
            age_min=part["age_min"], age_max=part["age_max"],
            age_kind=part["age_kind"], source_label=part["source_label"],
            provenance=provenance,
        ) for part in ranges)
        fields = detail_metadata_fields({"youth_age_ranges": typed})
        return tuple(replace(field, id=f"known-public-primary-age-{index}")
                     for index, field in enumerate(fields, 1))

    def can_open_loaded_search_notice(
        self, *, provider: str, credential: str, record_id: str,
        docbase: str, source_collection: str, identity_id: str,
    ) -> bool:
        if not self._window_alive():
            return False
        return self.window.can_open_loaded_search_notice(
            provider=provider, credential=credential, record_id=record_id,
            docbase=docbase, source_collection=source_collection,
            identity_id=identity_id,
        )

    def open_loaded_search_notice(
        self, *, provider: str, credential: str, record_id: str,
        docbase: str, source_collection: str, identity_id: str,
    ) -> bool:
        if not self._window_alive():
            return False
        return self.window.open_loaded_search_notice(
            provider=provider, credential=credential, record_id=record_id,
            docbase=docbase, source_collection=source_collection,
            identity_id=identity_id,
        )

    def can_open_known_search_notice(
        self, *, provider: str, credential: str, record_id: str,
        docbase: str, source_collection: str, identity_id: str,
    ) -> bool:
        if not self._window_alive():
            return False
        return self.window.can_open_known_search_notice(
            provider=provider, credential=credential, record_id=record_id,
            docbase=docbase, source_collection=source_collection,
            identity_id=identity_id,
        )

    def open_known_search_notice(
        self, *, provider: str, credential: str, record_id: str,
        docbase: str, source_collection: str, identity_id: str,
    ) -> bool:
        if not self._window_alive():
            return False
        return self.window.open_known_search_notice(
            provider=provider, credential=credential, record_id=record_id,
            docbase=docbase, source_collection=source_collection,
            identity_id=identity_id,
        )

    def present_loaded_search_detail_in_place(
        self, *, view, context_sections, is_current,
        provider: str, credential: str, record_id: str,
        docbase: str, source_collection: str, identity_id: str,
    ) -> bool:
        """Explicit user action: exact Core Search detail in plugin pane."""
        if (not self._window_alive()
                or type(view) is not PublicBookMasterDetailView
                or view._window is not self.window):
            return False
        from .recommendation_exact_detail import present_loaded_search_detail_in_place
        return present_loaded_search_detail_in_place(
            self.window, view=view,
            context_sections=context_sections, is_current=is_current,
            provider=provider, credential=credential, record_id=record_id,
            docbase=docbase, source_collection=source_collection,
            identity_id=identity_id,
        )

    def present_known_search_detail_in_place(
        self, *, view, context_sections, is_current,
        provider: str, credential: str, record_id: str,
        docbase: str, source_collection: str, identity_id: str,
    ) -> bool:
        """The exact active mirrored v2 notice, without Search navigation."""
        if (not self._window_alive()
                or type(view) is not PublicBookMasterDetailView
                or view._window is not self.window):
            return False
        from .recommendation_exact_detail import present_loaded_search_detail_in_place
        return present_loaded_search_detail_in_place(
            self.window, view=view,
            context_sections=context_sections, is_current=is_current,
            provider=provider, credential=credential, record_id=record_id,
            docbase=docbase, source_collection=source_collection,
            identity_id=identity_id, known_source=True,
        )

    def build_action_bar(self, actions):
        bar = AdaptiveActionBar()
        generation = getattr(self.window, "_shell_page_rebuild_token", None)
        for action in actions:
            button = action_button(action.title, action.icon_name)
            # A detached plugin page may outlive its source registration and
            # dispatch a queued GTK click after the shell has been rebuilt.
            button.connect('clicked', lambda _button, contribution=action: (
                contribution.callback(self)
                if self._window_alive()
                and getattr(self.window, "_shell_page_rebuild_token", None) is generation
                else None
            ))
            bar.append(button)
        return bar
    def build_book_master_detail(self, *, title: str, subtitle: str = "", empty_title: str = "Aucun document", empty_desc: str = "Aucun document à afficher."):
        return PublicBookMasterDetailView(
            self.window, title=title, subtitle=subtitle,
            empty_title=empty_title, empty_desc=empty_desc,
        )
    def mount_maintenance_tools(self, context):
        """Optional public #7100 content port; no authority or raw registry."""
        if (not self._window_alive()
                or getattr(self.window, "_shell_page_rebuild_token", None)
                is not self._performance_generation):
            return None
        from gi.repository import Gtk
        from ..plugin_api.maintenance_page import MaintenancePageContent
        from .maintenance_page_mount import mount_page_content

        result = mount_page_content(self.window, context, Gtk=Gtk)
        return MaintenancePageContent(*result) if result is not None else None

    def build_standard_page(self, route: str):
        return self.window._build_standard_page(route)
    def build_local_query_controls(self, *, changed, placeholder: str):
        from .query_controls import LocalQueryControls

        return LocalQueryControls(changed, placeholder)
    def import_acsm(self):
        if self._window_alive():
            self.window.choose_acsm()
    def consultation_loan_capacity(self):
        from .consultation_capacity_host import read_capacity_for_window
        return read_capacity_for_window(self.window)
    def identity_overview(self) -> list[dict[str, Any]]:
        if not self._window_alive():
            return []
        from copy import deepcopy
        return deepcopy(self.window.service.dashboard_state())
    def open_identity_library(self, identity_id: str) -> None:
        if self._window_alive():
            self.window.open_identity_library(identity_id)
    def supports_identity_view_filters(self) -> bool:
        return True
    def open_identity_view(self, identity_id: str, *, route: str, providers=()) -> None:
        if self._window_alive():
            self.window.open_identity_view(identity_id, route=route, providers=providers)
    def synchronize(self, *, deep: bool = False, control=None) -> None:
        if self._window_alive():
            self.window.run_opening_sync(control, deep=deep)
    def subscribe_identity_overview(self, callback):
        # Do not register a new owner-bound observer once teardown has started.
        if not self._window_alive():
            return lambda: None
        listeners = getattr(self.window, "_overview_listeners", None)
        if listeners is None:
            listeners = []; self.window._overview_listeners = listeners
        listeners.append(callback)
        def cancel():
            # Equality is not subscription identity: callable objects may
            # compare equal while representing distinct plugin subscriptions.
            for index, listener in enumerate(listeners):
                if listener is callback:
                    del listeners[index]
                    break
        return cancel
    def plugin_statuses(self) -> list[dict[str, Any]]:
        if not self._window_alive():
            return []
        manager = self.window.plugin_manager
        return manager.diagnostic() if manager is not None else []
