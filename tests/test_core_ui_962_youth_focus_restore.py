"""#4531: the retired Youth route cannot regain presentation or focus."""
from types import SimpleNamespace as NS

from cifereca.gui import navigation_controller as navigation
from cifereca.gui.navigation_history import NavigationState
from cifereca.gui.route_display_controller import show_route


def test_injected_youth_page_never_presents_or_schedules_focus():
    calls = []
    host = NS(
        _pages={"youth": object()}, _restoring_navigation=True,
        view_stack=NS(set_visible_child_name=lambda route: calls.append(route)),
    )
    show_route(host, "youth", Gtk=NS(), idle_add=lambda cb: calls.append(cb))
    assert calls == []
    assert not hasattr(host, "_route_display_token")


def test_retired_route_cannot_be_visited_or_selected_even_if_injected():
    calls = []
    host = NS(
        _pages={"youth": object()}, nav_rows={"youth": object()},
        _visit_route=lambda route: calls.append(route),
    )
    navigation.visit_route(host, "youth")
    navigation.navigate(host, "youth")
    assert calls == []


def test_old_history_returns_to_search_without_replaying_profile_or_filters():
    calls = []
    host = NS(
        _pages={"search": object(), "youth": object()},
        service=NS(current_identity=NS(identity_id="current")),
        nav_rows={}, _restoring_navigation=False,
        search_controls=NS(set_state=lambda state: calls.append(("filters", state))),
        _activate_identity=lambda identity: calls.append(("identity", identity)),
        _show_route=lambda route: calls.append(("show", route)),
        _render_search_results=lambda: calls.append(("render", None)),
        _update_navigation_buttons=lambda: calls.append(("buttons", None)),
    )
    navigation.restore_navigation_state(host, NavigationState("youth", "old", "old query"))
    assert calls == [("show", "search"), ("render", None), ("buttons", None)]
    assert host._restoring_navigation is False


def test_old_history_without_search_is_inert():
    calls = []
    host = NS(_pages={"youth": object()}, _update_navigation_buttons=lambda: calls.append("buttons"))
    navigation.restore_navigation_state(host, NavigationState("youth", "old"))
    assert calls == ["buttons"]
