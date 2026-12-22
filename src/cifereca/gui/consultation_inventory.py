"""Aggregate loan/history views use separate inert observations (#4325)."""
from __future__ import annotations

from ..core.consultation_inventory import read_inventory_observations
from ..task_queue import TaskPriority
from .library_refresh import _library_scope, _same_library_scope
from .detail_model import book_detail_presentation
from .consultation_profile_label import consultation_profile_label


def aggregate_inventory_active(window):
    return getattr(window, "_library_all_profiles", False) is True


def _page(window, kind):
    return getattr(window, "loan_page" if kind == "loans" else "history_page", None)


def _states(window):
    states = getattr(window, "_consultation_inventory_states", None)
    if states is None:
        states = {}
        window._consultation_inventory_states = states
    return states


def render_inventory(window, kind, *, row_factory):
    page = _page(window, kind)
    if page is None:
        return
    state = _states(window).get(kind)
    current = state is not None and _same_library_scope(state["scope"], _library_scope(window))
    items = state.get("rows", ()) if current else ()
    language_control = getattr(window, "loan_languages" if kind == "loans" else "history_languages", None)
    languages = set(language_control.values()) if language_control is not None else set()
    medium = getattr(window, "loan_filter", "all") if kind == "loans" else "all"
    if kind == "loans":
        for key, button in getattr(window, "loan_filter_buttons", {}).items():
            from .loan_view import LOAN_FILTER_LABELS
            count = sum(key == "all" or item.medium == key for item in items)
            button.set_label(f"{LOAN_FILTER_LABELS.get(key, key)} · {count}")
    visible = [item for item in items if (medium == "all" or item.medium == medium)
               and (not languages or item.languages & languages)]
    rows = []
    objects = {}
    for item in visible:
        label = "Échéance observée" if kind == "loans" else "Emprunt observé"
        owner_label = consultation_profile_label(getattr(window, "service", None), item.owner)
        row = row_factory(item.key, item.title, item.author,
                          f"Profil : {owner_label} · {label} : {item.date or '—'}",
                          "Cache local", None)
        row._consultation_inventory_observation = item
        if kind == "loans":
            row._consultation_cover_route = kind
        objects[item.key] = item
        rows.append(row)
    if state is not None:
        state["visible"] = objects
    if kind == "loans" and hasattr(window, "loan_scope_count"):
        window.loan_scope_count.set_label(f"{len(rows)} observation(s) · inventaire non vérifié")
    page.show_rows(rows, total_count=len(rows))


def select_inventory(window, kind, row):
    page = _page(window, kind)
    if page is None:
        return
    state = _states(window).get(kind)
    if (row is None or state is None
            or not _same_library_scope(state["scope"], _library_scope(window))
            or (item := state.get("visible", {}).get(getattr(row, "key", None))) is None
            or getattr(row, "_consultation_inventory_observation", None) is not item):
        page.detail.empty("Observation indisponible", "Actualisez la consultation locale.")
        return
    owner_label = consultation_profile_label(getattr(window, "service", None), item.owner)
    page.detail.show_presentation(book_detail_presentation(
        title=item.title, subtitle=item.author, thumbnail=None,
        badges=("Observation locale", "Disponibilité non vérifiée"),
        section_rows=(("Provenance", (
            ("Profil", owner_label), ("Source", item.provider),
            ("Support", item.medium), ("Date observée", item.date or "—"),
            ("Retour observé", item.returned or "—") if kind == "history"
            else ("Inventaire fournisseur", "Non actualisé"),
        )),),
    ))
    if kind == "loans":
        from .consultation_cover import bind_consultation_detail
        bind_consultation_detail(window, page, row)
    from .consultation_profile_navigation import profile_navigation
    receipt = object()
    page._consultation_navigation_receipt = receipt
    def current():
        selection = getattr(page, "selection", None)
        return (getattr(page, "_consultation_navigation_receipt", None) is receipt
                and _states(window).get(kind) is state
                and state.get("visible", {}).get(row.key) is item
                and getattr(selection, "get_selected_item", lambda: None)() is row)
    action = profile_navigation(window, item.owner, route=kind, current=current)
    if action is not None and current():
        from gi.repository import Gtk
        button = Gtk.Button(label=f"Ouvrir le profil {owner_label} · {item.provider}")
        button.set_tooltip_text("Quitter la consultation. Choisir ensuite le compte et l’action réelle ; aucun renouvellement ni téléchargement automatique.")
        button.connect("clicked", action)
        page.detail.add_actions([button])


def refresh_inventory(window, kind, *, control=None, reuse=False):
    if getattr(window, "_closed", False) or not aggregate_inventory_active(window):
        return
    page = _page(window, kind)
    if page is None:
        return
    scope = _library_scope(window)
    states = _states(window)
    previous = states.get(kind)
    if (reuse and previous is not None and _same_library_scope(previous["scope"], scope)):
        return
    state = {"scope": scope, "rows": (), "visible": {}}
    states[kind] = state
    page.detail.empty("Consultation locale", "Observations en cache, sans requête fournisseur.")
    page.show_rows([], total_count=0)
    if scope is None or scope[5] is None or not scope[6]:
        return
    service, _, viewer, _, _, _, members = scope
    cover_sources = {}
    state["cover_account_epoch"] = getattr(service, "_account_context_epoch", None)

    def work():
        return read_inventory_observations(
            service, members=members, viewer=viewer, kind=kind, cover_sources=cover_sources,
        )

    def done(rows):
        if (getattr(window, "_closed", False) or not aggregate_inventory_active(window)
                or _states(window).get(kind) is not state
                or not _same_library_scope(scope, _library_scope(window))):
            return
        state["rows"] = rows
        state["cover_sources"] = cover_sources
        if kind == "loans":
            window._render_loans()
        else:
            window._rerender_history()

    window.runner.submit(
        "Consultation des observations locales…", work, done,
        control=control, priority=TaskPriority.USER_ACTION if control is not None else TaskPriority.NORMAL,
        kind=kind, origin="user" if control is not None else "automatic",
    )


def invalidate_consultation_inventory(window):
    window._consultation_inventory_states = {}
    window._displayed_loan = None
    for kind in ("loans", "history"):
        page = _page(window, kind)
        if page is None:
            continue
        page.detail.empty("Consultation modifiée", "Sélectionnez une nouvelle occurrence.")
        page.show_rows([], total_count=0)
    visible = getattr(getattr(window, "view_stack", None), "get_visible_child_name", None)
    route = visible() if callable(visible) else None
    if aggregate_inventory_active(window):
        if route in ("loans", "history"):
            refresh_inventory(window, route)
    else:
        render = getattr(window, "_render_loans", None)
        if callable(render) and _page(window, "loans") is not None:
            render()
        render = getattr(window, "_rerender_history", None)
        if callable(render) and _page(window, "history") is not None:
            render()
