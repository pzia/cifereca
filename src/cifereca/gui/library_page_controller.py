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


def toggle_library_consultation(window, control):
    """One read-selection transition for the shell and Library toolbar.

    Only Library consumes this selection for now. Never activate an identity,
    account, supplier session or scan from this callback.
    """
    if (getattr(window, "_closed", False)
            or getattr(window, "_library_scope_button", None) is None):
        return
    groups = configured_consultation_groups(window)
    # The existing broad-read flag also guards foreign row actions.
    # The group key is separate from the real active identity.
    current = getattr(window, "_library_consultation_group", None)
    keys = tuple(groups)
    if getattr(window, "_library_all_profiles", False) is not True:
        window._library_all_profiles = True
        window._library_consultation_group = None
    elif current is None and keys:
        window._library_consultation_group = keys[0]
    elif current in keys and keys.index(current) + 1 < len(keys):
        window._library_consultation_group = keys[keys.index(current) + 1]
    else:
        window._library_all_profiles = False
        window._library_consultation_group = None
    window._library_scope_generation += 1
    window._library_entries_cache = []
    render = getattr(window, "_render_library", None)
    if callable(render):
        render()
    update_library_consultation_controls(window)
    window.refresh_library(False, control)


def update_library_consultation_controls(window):
    all_profiles = getattr(window, "_library_all_profiles", False) is True
    groups = configured_consultation_groups(window)
    key = getattr(window, "_library_consultation_group", None)
    group = groups.get(key)
    caption = (
        group.name if group is not None else "Groupe indisponible"
    ) if key is not None and all_profiles else "Ensemble" if all_profiles else "profil"
    for name, label in (
        ("_library_scope_button", "Changer de vue" if groups else
         "Profil courant" if all_profiles else "Tous les profils"),
        ("consultation_button", f"Vue : {caption}"),
    ):
        setter = getattr(getattr(window, name, None), "set_label", None)
        if callable(setter):
            setter(label)
    header = getattr(window, "consultation_button", None)
    if header is not None:
        header.set_tooltip_text(
            "Consultation Bibliothèque : profil actif, Ensemble, puis groupes nommés. "
            "Cliquez pour changer de vue ; identité et comptes actifs inchangés."
        )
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

    scope.connect("clicked", lambda button: toggle_library_consultation(window, button))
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

    advanced_popover.set_child(advanced_box)
    advanced.set_popover(advanced_popover)
    actions.append(advanced)
    page.connect_selected(window._library_selected)
    window._library_objects = {}
    return page


def build_recent_page(window, *, Gtk, MasterDetailPage):
    page = MasterDetailPage(
        window, "Récupérations récentes",
        "Dernières matérialisations locales de l’identité courante",
        "Aucune récupération récente",
        "Les acquisitions locales apparaîtront ici.",
    )
    refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
    refresh.set_tooltip_text("Actualiser les récupérations récentes")
    refresh.connect("clicked", lambda _b: window.refresh_recent(refresh)); page.header_actions.append(refresh)
    page.connect_selected(window._recent_selected)
    window._recent_objects: dict[str, dict[str, Any]] = {}
    return page