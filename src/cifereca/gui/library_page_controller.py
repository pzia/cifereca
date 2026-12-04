"""Library and Recent GTK page assembly with explicit widget dependencies (#1129).

The MainWindow facade retains all state and callbacks.  This module does not
import the GTK runtime or MainWindow and starts no scans or downloads.
"""
from __future__ import annotations

from typing import Any


def configured_consultation_groups(window):
    """Read the canonical persisted group snapshot, never infer from rows."""
    config = getattr(window, "config", None)
    reader = getattr(config, "consultation_groups", None)
    return reader() if callable(reader) else {}


def select_library_consultation(window, control, *, all_profiles, group_key=None):
    """Select a read scope directly, without activating a business identity."""
    if (getattr(window, "_closed", False)
            or getattr(window, "_library_scope_button", None) is None):
        return
    if group_key is not None and (
        not all_profiles or group_key not in configured_consultation_groups(window)
    ):
        return
    if (getattr(window, "_library_all_profiles", False) is all_profiles
            and getattr(window, "_library_consultation_group", None) == group_key):
        return
    window._library_all_profiles = all_profiles
    window._library_consultation_group = group_key
    invalidate_library_consultation(window, control=control)


def invalidate_library_consultation(window, *, control=None):
    """Revoke rows and retained actions, including group membership ABA."""
    if (getattr(window, "_closed", False)
            or getattr(window, "_library_scope_button", None) is None):
        return
    window._library_scope_generation += 1
    from .consultation_search import invalidate_consultation_search
    invalidate_consultation_search(window)
    from .consultation_recent import invalidate_consultation_recent
    invalidate_consultation_recent(window)
    from .consultation_inventory import invalidate_consultation_inventory
    invalidate_consultation_inventory(window)
    from .consultation_sources import update_consultation_sources
    update_consultation_sources(window)
    window._library_entries_cache = []
    render = getattr(window, "_render_library", None)
    if callable(render):
        render()
    update_library_consultation_controls(window)
    # Home consumes the same local scope; only refresh a visible dashboard.
    route = getattr(getattr(window, "view_stack", None), "get_visible_child_name", None)
    dashboard = getattr(window, "_render_dashboard", None)
    if callable(route) and route() == "dashboard" and callable(dashboard):
        dashboard()
    window.refresh_library(False, control)


def toggle_library_consultation(window, control):
    select_library_consultation(
        window, control,
        all_profiles=getattr(window, "_library_all_profiles", False) is not True,
    )


def open_library_consultation(window, control, *, Gtk):
    """One explicit menu choice; no cycling through intermediate groups."""
    if (getattr(window, "_closed", False)
            or getattr(window, "_library_scope_button", None) is None):
        return
    groups = configured_consultation_groups(window)
    if not groups:
        toggle_library_consultation(window, control)
        return
    popover = Gtk.Popover()
    popover.set_parent(control)
    choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_max_content_height(300)
    scroller.set_propagate_natural_height(True)
    scroller.set_child(choices)
    popover.set_child(scroller)
    receipt = object()
    window._consultation_menu_receipt = receipt
    generation = getattr(window, "_library_scope_generation", None)
    route = getattr(window, "_route_display_token", None)
    service = getattr(window, "service", None)

    def choose(_button, all_profiles, key):
        if (getattr(window, "_closed", False)
                or getattr(window, "_consultation_menu_receipt", None) is not receipt
                or getattr(window, "_library_scope_generation", None) != generation
                or getattr(window, "_route_display_token", None) is not route
                or getattr(window, "service", None) is not service
                or configured_consultation_groups(window) != groups):
            popover.popdown()
            return
        window._consultation_menu_receipt = None
        popover.popdown()
        select_library_consultation(
            window, control, all_profiles=all_profiles, group_key=key,
        )

    options = [
        ("Profil actif", False, None),
        ("Ensemble", True, None),
        *((f"Groupe : {group.name}", True, key) for key, group in groups.items()),
    ]
    for label, all_profiles, key in options:
        button = Gtk.Button(label=label)
        button.set_tooltip_text(label)
        child = button.get_child()
        if callable(getattr(child, "set_wrap", None)):
            child.set_wrap(True)
            child.set_max_width_chars(32)
        button.connect("clicked", choose, all_profiles, key)
        choices.append(button)

    def closed(widget):
        if getattr(window, "_consultation_menu_receipt", None) is receipt:
            window._consultation_menu_receipt = None
        widget.unparent()

    popover.connect("closed", closed)
    popover.popup()
    first = choices.get_first_child()
    if first is not None:
        first.grab_focus()


def update_library_consultation_controls(window):
    all_profiles = getattr(window, "_library_all_profiles", False) is True
    groups = configured_consultation_groups(window)
    key = getattr(window, "_library_consultation_group", None)
    group = groups.get(key)
    caption = (
        group.name if group is not None else "Groupe indisponible"
    ) if key is not None and all_profiles else "Ensemble" if all_profiles else "profil"
    for name, label in (
        ("_library_scope_button", f"Vue : {caption}" if groups else
         "Profil courant" if all_profiles else "Tous les profils"),
        ("consultation_button", f"Vue : {caption}"),
    ):
        setter = getattr(getattr(window, name, None), "set_label", None)
        if callable(setter):
            setter(label)
    header = getattr(window, "consultation_button", None)
    if header is not None:
        header.set_tooltip_text(
            "Consultation Accueil, Bibliothèque, Recherche locale, Récupérations, Prêts et Historique : profil actif, Ensemble ou groupes nommés. "
            "Cliquez pour changer de vue ; identité et comptes actifs inchangés."
        )
    for name in ("_consultation_batch_button", "_consultation_recent_batch_button"):
        batch_button = getattr(window, name, None)
        if batch_button is not None:
            batch_button.set_sensitive(all_profiles)
    refresh_button = getattr(window, "_library_refresh_button", None)
    if refresh_button is not None:
        refresh_button.set_tooltip_text(
            "Actualiser la lecture des profils sans scan"
            if all_profiles else "Rescanner la bibliothèque"
        )


def build_library_page(window, *, Gtk, MasterDetailPage):
    page = MasterDetailPage(window, "Bibliothèque", "Fichiers locaux · droits distants non confirmés.", "Bibliothèque vide", "Fichiers locaux, livres possédés et empruntés.")
    window.library_filter = "all"
    controls = window._query_controls(lambda: window._render_library(), lambda: window._render_library(), library=True)
    window.library_controls = controls; window.library_filter_entry = controls.entry
    page.toolbar.append(controls)
    search = Gtk.Button(label="Recherche"); search.connect("clicked", window._library_search_online); controls.primary.append(search)
    # Optional cross-profile *read* scope. Opening the page still displays
    # the selected profile; only an explicit click loads all Core projections.
    window._library_all_profiles = False
    window._library_consultation_group = None
    window._library_scope_generation = 0
    scope = Gtk.Button(label="Tous les profils")
    scope.set_tooltip_text(
        "Ensemble : consulter les livres des profils locaux sans fusionner les droits "
        "ni lancer de téléchargement ou synchronisation."
    )

    scope.connect("clicked", lambda button: open_library_consultation(window, button, Gtk=Gtk))
    controls.primary.append(scope)
    window._library_scope_button = scope
    actions = page.header_actions
    refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
    refresh.set_tooltip_text("Rescanner la bibliothèque")
    window._library_refresh_button = refresh
    refresh.connect("clicked", lambda _b: window.refresh_library(True, refresh))
    actions.append(refresh)
    update_library_consultation_controls(window)

    folder = Gtk.Button.new_from_icon_name("folder-open-symbolic")
    folder.set_tooltip_text("Ouvrir le dossier de la bibliothèque")
    folder.connect("clicked", lambda _b: window.open_library_folder())
    actions.append(folder)

    advanced = Gtk.MenuButton(label="Opérations…")
    advanced.set_tooltip_text("Opérations avancées et maintenance de la bibliothèque")
    advanced_popover = Gtk.Popover()
    advanced_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    advanced_box.set_margin_top(8); advanced_box.set_margin_bottom(8)
    advanced_box.set_margin_start(8); advanced_box.set_margin_end(8)

    covers = Gtk.Button(label="Réinspecter les couvertures")
    covers.set_tooltip_text("Réinspecter toutes les couvertures EPUB locales, sans téléchargement")
    covers.connect("clicked", lambda _b: window.refresh_library(True, covers, refresh_covers=True))
    advanced_box.append(covers)

    acsm = Gtk.Button(label="Importer un ACSM…")
    acsm.set_tooltip_text("Importer manuellement un fichier ACSM dans la bibliothèque")
    acsm.connect("clicked", lambda _b: window.choose_acsm())
    advanced_box.append(acsm)

    # Library maintenance must never launch a global Kobo acquisition.
    # The Synchronisation page exposes the source/identity-scoped actions.
    acquire = Gtk.Button(label="Gérer la synchronisation Kobo…")
    acquire.set_tooltip_text(
        "Ouvrir Synchronisation pour actualiser les notices et droits Kobo ; "
        "aucun téléchargement ne démarre depuis Bibliothèque."
    )
    acquire.connect("clicked", lambda _b: window.navigate("sync"))
    advanced_box.append(acquire)

    batch = Gtk.Button(label="Copier des occurrences vers mon profil…")
    batch.set_tooltip_text("Préparer un lot de fichiers visibles. Confirmer chaque copie séparément.")
    def prepare_batch(_button):
        advanced_popover.popdown()
        from .consultation_batch_send import open_library_batch_send
        open_library_batch_send(window)
    batch.connect("clicked", prepare_batch)
    advanced_box.append(batch)
    window._consultation_batch_button = batch
    batch.set_sensitive(getattr(window, "_library_all_profiles", False) is True)

    advanced_popover.set_child(advanced_box)
    advanced.set_popover(advanced_popover)
    actions.append(advanced)
    page.connect_selected(window._library_selected)
    window._library_objects = {}
    return page


def build_recent_page(window, *, Gtk, MasterDetailPage):
    page = MasterDetailPage(
        window, "Récupérations récentes",
        "Dernières matérialisations locales de la consultation",
        "Aucune récupération récente",
        "Les acquisitions locales apparaîtront ici.",
    )
    refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
    refresh.set_tooltip_text("Actualiser les récupérations récentes")
    refresh.connect("clicked", lambda _b: window.refresh_recent(refresh)); page.header_actions.append(refresh)
    batch = Gtk.Button(label="Copier des occurrences…")
    batch.set_tooltip_text("Préparer les copies étrangères visibles, avec confirmation individuelle.")
    def prepare_batch(_button):
        from .consultation_batch_send import open_library_batch_send
        open_library_batch_send(window, view="recent")
    batch.connect("clicked", prepare_batch)
    page.header_actions.append(batch)
    window._consultation_recent_batch_button = batch
    batch.set_sensitive(getattr(window, "_library_all_profiles", False) is True)
    page.connect_selected(window._recent_selected)
    window._recent_objects: dict[str, dict[str, Any]] = {}
    return page