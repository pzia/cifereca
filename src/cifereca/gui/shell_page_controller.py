"""Page contribution and navigation rebuild coordinator (#1130).

MainWindow owns GTK, plugin identities and view state. The GTK binding and
shell helpers are injected to keep this module importable without PyGObject.
"""
from __future__ import annotations

def rebuild_plugin_pages(window, *, Gtk, Pango, clear_box, resolve_pages) -> None:
    # A page factory or a plugin manager hook can synchronously dispose the
    # window or trigger another rebuild. Its abandoned invocation must never
    # continue mutating navigation, restoring filters or selecting a route.
    if getattr(window, "_closed", False):
        return
    token = object()
    window._shell_page_rebuild_token = token

    def is_current():
        return (
            not getattr(window, "_closed", False)
            and getattr(window, "_shell_page_rebuild_token", None) is token
        )

    window._overview_listeners = []
    if not hasattr(window, "view_stack"):
        return
    query_states = {route: controls.state() for route in ("search", "library")
                    if (controls := getattr(window, route + "_controls", None)) is not None}
    if not is_current():
        return
    previous = window.view_stack.get_visible_child_name() or "dashboard"
    if not is_current():
        return
    # #908: PluginManagerPage.refresh already replaced its own cards and
    # scheduled a viewport/focus restore. Destroying the *whole page* here
    # loses both, even though the activation succeeded. Reuse only the
    # active Core-owned manager bound to the same window/manager instance.
    retained_plugins = None
    if previous == "plugins":
        try:
            candidate = window._plugin_page_widgets.get("plugins")
            if (candidate is not None
                    and getattr(candidate, "_cifereca_builtin_plugin_manager_page", False) is True
                    and getattr(candidate, "manager", None) is window.plugin_manager
                    and getattr(candidate, "window", None) is window):
                retained_plugins = candidate
        except Exception:
            # Plugin-contributed widgets must never prevent shell recovery.
            retained_plugins = None
    from . import page_lifecycle_controller
    lifecycle = page_lifecycle_controller.reset(window)
    if not is_current():
        return
    for widget in tuple(window._plugin_page_widgets.values()):
        window.view_stack.remove(widget)
        if not is_current():
            return
    window._plugin_page_widgets.clear()
    clear_box(window.nav_list)
    if not is_current():
        return
    window.nav_rows.clear()
    window._nav_groups.clear()
    from ..builtin_ui.cifereca_builtin_ui import Pages
    from dataclasses import replace
    fallback = [replace(page, priority=-10000) for page in Pages().pages()]
    try:
        contributed = window.plugin_manager.page_contributions() if window.plugin_manager else []
    except Exception:
        contributed = []
    if not is_current():
        return
    if not contributed:
        contributed = list(fallback)
    # Management pages remain reachable to recover from broken/disabled UI.
    contributed += [p for p in fallback if p.route in {"plugins", "settings", "readers", "public_catalogue"} and all(x.route != p.route for x in contributed)]
    # Retired product routes cannot be resurrected by installed plugins.
    # Reject before any factory, widget, lifecycle or navigation registration.
    resolved = [page for page in resolve_pages(contributed)
                if page.route not in {"bookings", "youth"}]
    if not is_current():
        return
    window._pages = {}
    host = window._UiHost(window)
    if not is_current():
        return
    group = None
    for page in resolved:
        if not is_current():
            return
        try:
            core_plugins_route = (
                page.route == "plugins" and page.title == "Plugins"
                and page.icon_name == "application-x-addon-symbolic"
                and page.group == "configuration" and page.priority <= 0
            )
            page_host = host
            if page.route in ("status", "diagnostics"):
                page_host = window._UiHost(window)
                page_host._agent_dossier_route = page.route
                page_host._status_page = page.route == "status"
            widget = (
                retained_plugins
                if core_plugins_route and retained_plugins is not None
                else page.factory(page_host)
            )
            if not is_current():
                return
            if not isinstance(widget, Gtk.Widget):
                raise TypeError("Page factory must return Gtk.Widget")
        except Exception:
            if not is_current():
                return
            # The route and exception originate from a plugin contribution;
            # neither is safe for a diagnostic archive.
            window.diagnostics.add(
                "PLUGIN", "ui.page build", "error",
                detail={"code": "page_factory_failed"},
            )
            if not is_current():
                return
            recovery = next((p for p in fallback if p.route == page.route and p.route in {"plugins", "settings", "readers", "public_catalogue"}), None)
            if recovery is None:
                continue
            widget = recovery.factory(host)
            if not is_current():
                return
            page = recovery
        window.view_stack.add_named(widget, page.route)
        if not is_current():
            return
        window._plugin_page_widgets[page.route] = widget
        window._pages[page.route] = page
        lifecycle.mount(page.route, widget)
        if not is_current():
            return
        if page.group != group:
            group = page.group
            expanded = window._nav_group_expanded.setdefault(group, group != "configuration")
            group_label = {"usage": "Pages", "configuration": "Configuration / Technique"}.get(group, group)
            button = Gtk.ToggleButton()
            button_label = Gtk.Label(label=group_label, xalign=0)
            button_label.set_ellipsize(Pango.EllipsizeMode.END)
            button.set_child(button_label)
            button.set_active(expanded)
            button.set_tooltip_text(f"{group_label} — Déplier / replier la rubrique")
            # Old group buttons can still emit a late GTK signal during rebuild.
            # Their callbacks only belong to the rebuild that created them.
            def toggled(source, owner_group=group):
                if is_current():
                    window._toggle_nav_group(owner_group, source.get_active())
            button.connect("toggled", toggled)
            row = Gtk.ListBoxRow()
            row.set_selectable(False)
            row.set_activatable(False)
            row.set_child(button)
            window.nav_list.append(row)
            if not is_current():
                return
        window._add_nav_row(page.route, page.title, page.icon_name)
        if not is_current():
            return
        window._nav_groups[page.route] = group
        window.nav_rows[page.route].set_visible(window._nav_group_expanded[group])
    for route, state in query_states.items():
        if not is_current():
            return
        controls = getattr(window, route + "_controls", None)
        if route in window._pages and controls is not None:
            controls.set_state(state)
    if is_current() and window._pages:
        if previous == "youth" and "search" in window._pages:
            previous = "search"
        window.navigate(previous if previous in window._pages else next(iter(window._pages)))


def build_standard_page(window, route, *, Gtk, PluginManagerPage):
    from .notice_c_public_catalogue_page import build_public_catalogue_page
    def public_catalogue_page():
        from gi.repository import GLib
        return build_public_catalogue_page(window, Gtk=Gtk, GLib=GLib)
    builders = {"public_catalogue": public_catalogue_page,
                "dashboard": window._build_dashboard_page, "loans": window._build_loans_page,
                "search": window._build_search_page, "history": window._build_history_page,
                "library": window._build_library_page,
                "readers": window._build_readers_page,
                "recent": window._build_recent_page, "sync": window._build_sync_page,
                "settings": window._build_settings_page,
                "plugins": lambda: PluginManagerPage(window, window.plugin_manager, window._plugins_changed)
                if window.plugin_manager else Gtk.Label(label="Gestionnaire indisponible")}
    widget = builders[route]()
    attr = {"loans": "loan"}.get(route, route)
    setattr(window, attr + "_page", widget)
    if route == "library": window.kobo_page = widget
    return widget
