"""P1 #2854: Liseuses page using the existing GTK MasterDetailPage.

Only previously loaded Library entries plus identity-scoped SQLite snapshots
are read. No USB scan, device mount, provider request, artifact copy/delete,
automatic library refresh or new entitlement is started on navigation.
"""
from __future__ import annotations

import time

from .detail_model import book_detail_presentation
from .reader_library_projection import project_reader_library
from .local_detail_cover import exact_local_detail_cover
from ..core.local_cover_evidence import VerifiedLocalCoverEvidence
from .recent_time import format_recent_timestamp


FILTERS = ("all", "to_send", "to_remove", "without_intent", "last_present", "anomalies")
FILTER_LABELS = ("Tous", "Souhait de présence", "Souhait de retrait", "Sans intention", "Dernier état présent", "À vérifier")


def build_readers_page(window, *, Gtk, MasterDetailPage):
    page = MasterDetailPage(
        window, "Liseuses",
        "Souhaits par appareil · aucun transfert automatique",
        "Aucun livre local disponible",
        "Les livres déjà chargés dans Bibliothèque apparaissent ici. "
        "Aucune présence USB n'est présumée.",
    )
    chooser_label = Gtk.Label(label="Appareil", xalign=0)
    page.toolbar.append(chooser_label)
    chooser = Gtk.DropDown.new_from_strings(["Aucune liseuse configurée"])
    chooser.set_hexpand(True)
    chooser.set_tooltip_text(
        "Liseuses USB configurées pour le seul profil actuellement actif."
    )
    page.toolbar.append(chooser)
    filter_label = Gtk.Label(label="État souhaité", xalign=0)
    page.toolbar.append(filter_label)
    filter_chooser = Gtk.DropDown.new_from_strings(list(FILTER_LABELS))
    filter_chooser.set_tooltip_text(
        "Filtrer les souhaits enregistrés. Les opérations restantes nécessitent un examen du support."
    )
    page.toolbar.append(filter_chooser)

    notice = Gtk.Label(label="", xalign=0)
    notice.set_wrap(True)
    notice.set_margin_start(18)
    notice.set_margin_end(18)
    notice.set_margin_bottom(8)
    # Place status between toolbar and pane, visible on narrow widths.
    page.insert_child_after(notice, page.toolbar)
    window._reader_status_label = notice
    window._reader_device_dropdown = chooser
    window._reader_filter_dropdown = filter_chooser
    window._reader_device_ids = ()
    window._reader_items = {}
    window._reader_source_items = {}
    window._reader_scope_identity = None
    window._reader_filter = "all"
    window._reader_selection_generation = 0
    window._reader_library_snapshot = None
    window._reader_usb_decision_details = None
    window._reader_usb_detail_source_snapshot = None
    window._reader_gtk = Gtk

    def select_reader(_dropdown, _pspec):
        if (getattr(window, "_closed", False)
                or getattr(window, "_readers_rendering", False)):
            return
        index = chooser.get_selected()
        ids = getattr(window, "_reader_device_ids", ())
        if type(index) is not int or not 0 <= index < len(ids):
            # A stale GTK position (or -1 from a test/custom model) cannot
            # silently select the last configured reader via Python indexing.
            return
        if getattr(window, "_reader_selected_device_id", None) != ids[index]:
            # A→B→A in one route must revoke an earlier in-flight dry-run.
            window._reader_selection_generation += 1
        window._reader_selected_device_id = ids[index]
        window._render_readers()

    def select_filter(_dropdown, _pspec):
        if (getattr(window, "_closed", False)
                or getattr(window, "_readers_rendering", False)):
            return
        index = filter_chooser.get_selected()
        if type(index) is not int or not 0 <= index < len(FILTERS):
            return
        window._reader_filter = FILTERS[index]
        window._render_readers()

    chooser.connect("notify::selected", select_reader)
    filter_chooser.connect("notify::selected", select_filter)
    page.connect_selected(lambda row: reader_selected(window, row))
    refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
    refresh._cifereca_action_id = "reader-local-refresh"
    refresh.set_tooltip_text(
        "Actualiser uniquement les souhaits locaux enregistrés. "
        "Ne scanne pas la liseuse ni les fournisseurs."
    )
    refresh.connect("clicked", lambda _button: window._render_readers())
    page.header_actions.append(refresh)
    # Voluntary action only: never scan during page construction or routing.
    inspect = Gtk.Button.new_from_icon_name("document-properties-symbolic")
    inspect._cifereca_action_id = "reader-usb-dry-run"
    inspect.set_tooltip_text(
        "Examiner les changements : détecter le volume USB associé. "
        "Choix manuel si absent ou ambigu ; lecture seule, sans transfert."
    )
    def examine_clicked(button):
        from .reader_usb_preview_actions import request_reader_usb_preview
        request_reader_usb_preview(window, button, Gtk=Gtk)
    inspect.connect("clicked", examine_clicked)
    page.header_actions.append(inspect)
    inventory = Gtk.Button.new_from_icon_name("view-list-symbolic")
    inventory._cifereca_action_id = "reader-existing-inventory"
    inventory.set_tooltip_text("Inventorier les livres présents sur la liseuse, en lecture seule.")
    def inventory_clicked(button):
        from .reader_usb_preview_actions import request_reader_usb_preview
        request_reader_usb_preview(window, button, Gtk=Gtk, inventory=True)
    inventory.connect("clicked", inventory_clicked)
    page.header_actions.append(inventory)
    sync = Gtk.Button(label="Synchroniser")
    sync._cifereca_action_id = "reader-sync-delta"
    sync.set_tooltip_text("Examiner puis confirmer les changements du lecteur sélectionné.")
    def sync_clicked(button):
        from .reader_sync_actions import request_reader_sync
        request_reader_sync(window, button)
    sync.connect("clicked", sync_clicked)
    page.header_actions.append(sync)
    cancel = Gtk.Button.new_from_icon_name("process-stop-symbolic")
    cancel._cifereca_action_id = "reader-sync-cancel"
    cancel.set_tooltip_text("Interrompre la synchronisation en cours.")
    def cancel_clicked(_button):
        event = getattr(window, "_reader_sync_cancel", None)
        if event is not None:
            event.set()
            window._reader_status_label.set_label("Interruption demandée…")
    cancel.connect("clicked", cancel_clicked)
    page.header_actions.append(cancel)
    local = Gtk.Button.new_from_icon_name("folder-new-symbolic")
    local._cifereca_action_id = "reader-local-pair"
    local.set_tooltip_text("Associer un dossier existant comme liseuse locale.")
    def local_clicked(_button):
        from .reader_local_actions import request_local_reader
        request_local_reader(window, Gtk=Gtk)
    local.connect("clicked", local_clicked)
    page.header_actions.append(local)
    setup = Gtk.Button.new_from_icon_name("folder-symbolic")
    setup._cifereca_action_id = "reader-setup-directory"
    setup.set_tooltip_text("Initialiser explicitement le dossier géré.")
    def setup_clicked(button):
        from .reader_local_actions import request_reader_setup
        request_reader_setup(window, button)
    setup.connect("clicked", setup_clicked)
    page.header_actions.append(setup)
    directory = Gtk.Button.new_from_icon_name("folder-documents-symbolic")
    directory._cifereca_action_id = "reader-directory-config"
    directory.set_tooltip_text("Configurer le dossier géré et le nommage des prochains ajouts.")
    def directory_clicked(_button):
        from .reader_local_actions import request_reader_directory
        request_reader_directory(window, Gtk=Gtk)
    directory.connect("clicked", directory_clicked)
    page.header_actions.append(directory)
    forget = Gtk.Button.new_from_icon_name("list-remove-symbolic")
    forget._cifereca_action_id = "reader-forget"
    forget.set_tooltip_text("Dissocier la liseuse sans supprimer de fichiers.")
    def forget_clicked(_button):
        from .reader_local_actions import request_reader_forget
        request_reader_forget(window)
    forget.connect("clicked", forget_clicked)
    page.header_actions.append(forget)


    pair = Gtk.Button.new_from_icon_name("list-add-symbolic")
    pair._cifereca_action_id = "reader-usb-pair"
    pair.set_tooltip_text(
        "Associer une liseuse : choisir un volume USB monté, ou saisir "
        "l'UUID en mode expert. Aucun examen ni transfert automatique."
    )
    def pair_clicked(_button):
        from .reader_pairing_actions import request_reader_pairing
        request_reader_pairing(window, Gtk=Gtk)
    pair.connect("clicked", pair_clicked)
    page.header_actions.append(pair)
    window._reader_pair_button = pair

    formats_button = Gtk.Button.new_from_icon_name("document-edit-symbolic")
    formats_button._cifereca_action_id = "reader-usb-formats"
    formats_button.set_sensitive(False)
    formats_button.set_tooltip_text(
        "Déclarer ou révoquer les formats EPUB, KEPUB, FXL-KEPUB et PDF "
        "acceptés par cette liseuse. Aucun droit ni transfert USB n'en découle."
    )
    def formats_clicked(_button):
        from .reader_format_actions import request_reader_formats
        request_reader_formats(window, Gtk=Gtk)
    formats_button.connect("clicked", formats_clicked)
    page.header_actions.append(formats_button)
    window._reader_formats_button = formats_button

    toggle = Gtk.Button(label="Activer examens USB")
    toggle._cifereca_action_id = "reader-usb-activation"
    toggle.set_sensitive(False)
    toggle.set_tooltip_text(
        "Autoriser ou suspendre les examens USB de la liseuse sélectionnée. "
        "Aucune analyse ni copie automatique."
    )
    def toggle_clicked(_button):
        from .reader_pairing_actions import toggle_reader_examination
        toggle_reader_examination(window)
    toggle.connect("clicked", toggle_clicked)
    page.header_actions.append(toggle)
    window._reader_activation_button = toggle
    if hasattr(Gtk, "AccessibleProperty"):
        for button, label in (
            (refresh, "Actualiser les souhaits locaux"),
            (inspect, "Examiner les changements sur la liseuse"),
            (inventory, "Inventorier les livres sur la liseuse"),
            (cancel, "Interrompre la synchronisation"),
            (local, "Associer une liseuse locale"),
            (setup, "Initialiser le dossier géré"),
            (directory, "Configurer le dossier géré"),
            (forget, "Dissocier la liseuse"),
            (pair, "Associer une liseuse USB"),
            (formats_button, "Déclarer les formats pris en charge"),
        ):
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return page


def render_readers(window, *, Gtk, BookListItem) -> None:
    """Render from cached Library and SQLite, without per-row I/O.

    This function may be called by navigation, filter change or an explicit
    local refresh. Never turn a missing reader or old observation into a
    confirmed book on the device.
    """
    if getattr(window, "_closed", False) or getattr(window, "_readers_rendering", False):
        return
    page = getattr(window, "readers_page", None)
    if page is None:
        return
    window._readers_rendering = True
    try:
        window._reader_items = {}
        window._reader_source_items = {}
        window._reader_library_snapshot = None
        window._reader_usb_decision_details = None
        window._reader_usb_detail_source_snapshot = None
        current = getattr(getattr(window, "service", None), "current_identity", None)
        identity_id = getattr(current, "identity_id", None)
        storage = getattr(getattr(window, "service", None), "storage", None)
        if type(identity_id) is not str or not identity_id or storage is None:
            window._reader_activation_button.set_sensitive(False)
            window._reader_formats_button.set_sensitive(False)
            window._reader_pair_button.set_sensitive(False)
            page.show_rows([])
            window._reader_status_label.set_label(
                "Choisissez un profil pour consulter ses liseuses."
            )
            window._reader_scope_identity = None
            return
        window._reader_pair_button.set_sensitive(True)
        try:
            configured = storage.device_bindings(identity_id=identity_id)
            devices = [
                row for row in configured
                if type(row) is dict and row.get("identity_id") == identity_id
                and type(row.get("device_id")) is str and row["device_id"]
                and type(row.get("metadata")) is dict
                and type(row["metadata"].get("usb_fingerprint")) is str
                and 8 <= len(row["metadata"]["usb_fingerprint"]) <= 128
            ]
            if len(devices) > 16:
                raise ValueError("too many configured readers")
            ids = tuple(row["device_id"] for row in devices)
            if len(set(ids)) != len(ids):
                raise ValueError("duplicate reader binding")
        except Exception:
            window._reader_activation_button.set_sensitive(False)
            window._reader_formats_button.set_sensitive(False)
            page.show_rows([])
            window._reader_status_label.set_label(
                "Liseuses indisponibles : vérifiez la configuration du profil."
            )
            return

        # Never retain a selection from Alice when the active identity is Bob,
        # even if both identities happen to have reader-0 or the same SHA.
        scope_changed = getattr(window, "_reader_scope_identity", None) != identity_id
        if scope_changed:
            window._reader_selected_device_id = None
        window._reader_scope_identity = identity_id
        selected = getattr(window, "_reader_selected_device_id", None)
        if selected not in ids:
            selected = ids[0] if ids else None
        if getattr(window, "_reader_selected_device_id", None) != selected:
            window._reader_selection_generation += 1
        window._reader_selected_device_id = selected

        if scope_changed or ids != getattr(window, "_reader_device_ids", ()):
            labels = [
                (row.get("label") if type(row.get("label")) is str
                 and row["label"].isprintable() and row["label"]
                 else f"Liseuse {index}")
                for index, row in enumerate(devices, start=1)
            ] or ["Aucune liseuse configurée"]
            window._reader_device_dropdown.set_model(Gtk.StringList.new(labels))
            window._reader_device_ids = ids
        if selected is not None:
            window._reader_device_dropdown.set_selected(ids.index(selected))
        if not devices:
            window._reader_activation_button.set_sensitive(False)
            window._reader_formats_button.set_sensitive(False)
            page.show_rows([])
            window._reader_status_label.set_label(
                "Aucune liseuse USB configurée pour ce profil. "
                "Les préférences et les intentions sont séparées des transferts."
            )
            return

        view_filter = getattr(window, "_reader_filter", "all")
        if view_filter not in FILTERS:
            view_filter = "all"
        window._reader_filter = view_filter
        window._reader_filter_dropdown.set_selected(FILTERS.index(view_filter))
        binding = devices[ids.index(selected)]
        window._reader_activation_button.set_sensitive(True)
        window._reader_formats_button.set_sensitive(True)
        window._reader_activation_button.set_label(
            "Désactiver examens USB" if binding.get("enabled") is True
            else "Activer examens USB"
        )
        try:
            local_rows = storage.placements(state="present")
            intentions = storage.device_placements(device_id=selected)
            cached = getattr(window, "_library_entries_cache", ())
            # No auto-read of remote catalogues or file hashes on each
            # navigation. Library owns the authoritative cached book list.
            if type(cached) not in (list, tuple):
                cached = ()
            snapshot = project_reader_library(
                identity_id=identity_id, binding=binding,
                local_placements=local_rows, device_placements=intentions,
                library_entries=cached, view_filter=view_filter,
            )
        except Exception:
            page.show_rows([])
            window._reader_status_label.set_label(
                "État des liseuses à vérifier : aucune présence USB confirmée."
            )
            return
        entries = {
            item.get("key"): item
            for item in cached
            if type(item) is dict and item.get("identity_id") == identity_id
            and type(item.get("key")) is str
        }
        rows = []
        for item in snapshot.books:
            row = BookListItem(
                item.key, item.title, item.author, item.label,
                "Bibliothèque locale", item.thumbnail_url,
            )
            # MasterDetailPage.show_rows has an append-only fast path for
            # unchanged keys. Reader intentions can change in SQLite while
            # the visible book key stays identical (notably after reserving a
            # destination). Mark the complete *presentation* version so GTK
            # replaces that row, restores its selection and re-renders the
            # detail instead of retaining a stale target/action.
            row._public_row_content = (
                "reader", identity_id, selected, item.key,
                item.artifact_id, item.placement_id,
                item.title, item.author, item.thumbnail_url,
                item.desired_state, item.label, item.last_known,
                item.last_observed_at, item.target_relative_path,
                item.target_format,
            )
            rows.append(row)
            window._reader_items[item.key] = item
            source = entries.get(item.key)
            if source is not None:
                window._reader_source_items[item.key] = source
                # Reuse the Library's exact Core producer. Reader intentions
                # alone do not grant a book/cover association, and USB must
                # never become an alternate cover cache or file scanner.
                facts = source.get("_exact_local_cover_evidence")
                if (type(facts) is VerifiedLocalCoverEvidence
                        and facts.scope.identity_id == identity_id
                        and facts.scope.artifact_id == item.artifact_id
                        and facts.scope.placement_id == item.placement_id
                        and facts.scope.source_key == item.key):
                    row._cover_local_evidence = facts
                    row._cover_document_ref = facts.scope
                    row._public_row_content = (*row._public_row_content, facts)
        window._reader_library_snapshot = snapshot
        page.show_rows(rows, total_count=len(rows))
        suffix = (
            " · Appareil désactivé"
            if not snapshot.device_enabled else ""
        )
        from ..core.device_usb_reader_formats import declared_usb_reader_formats
        declared = declared_usb_reader_formats(
            identity_id=identity_id, device_id=selected,
            usb_fingerprint=binding["metadata"]["usb_fingerprint"],
            binding=binding,
        )
        format_summary = (
            "Formats déclarés (non vérifiés) : "
            + ", ".join(value.upper() for value in declared.supported_formats)
            if declared else "Formats liseuse non déclarés"
        )
        preferred = binding["metadata"].get("reader_preferred_format")
        if declared and preferred in declared.supported_formats:
            format_summary += " · Préférence prochains ajouts : " + preferred.upper()
        window._reader_status_label.set_label(
            f"{snapshot.total_local} livre(s) visibles · "
            f"{snapshot.wanted_keep} souhait(s) de présence · "
            f"{snapshot.wanted_remove} souhait(s) de retrait · "
            f"{snapshot.no_intention} sans intention · "
            "Présence USB actuelle non confirmée" + suffix + " · " + format_summary
        )
    finally:
        window._readers_rendering = False
        from .reader_inventory_dialog import close_stale_reader_inventory
        close_stale_reader_inventory(window)


def reader_selected(window, row) -> None:
    if getattr(window, "_closed", False):
        return
    page = getattr(window, "readers_page", None)
    if page is None:
        return
    if row is None:
        page.detail.empty(
            "Sélectionnez un livre",
            "Choisissez un livre local pour consulter son souhait sur cette liseuse.",
        )
        return
    current = getattr(getattr(window, "service", None), "current_identity", None)
    identity_id = getattr(current, "identity_id", None)
    if not identity_id or identity_id != getattr(window, "_reader_scope_identity", None):
        page.detail.empty("Profil modifié", "Rouvrez la page pour vérifier l'identité.")
        return
    item = getattr(window, "_reader_items", {}).get(row.key)
    if item is None:
        return
    status = (
        "Jamais confirmé" if item.last_known == "unknown"
        else f"{'Présent' if item.last_known == 'present' else 'Absent'} "
             "(ancienne observation, à revérifier)"
    )
    rows = [
        ("Souhait", {
            "none": "Aucune intention",
            "keep": "Mettre sur la liseuse",
            "remove": "Retirer de la liseuse",
        }[item.desired_state]),
        ("Présence actuelle", "Non confirmée"),
        ("Dernier état enregistré", status),
        ("Dernière observation",
         format_recent_timestamp(item.last_observed_at, detailed=True)
         if item.last_observed_at is not None else "Aucune"),
    ]
    if item.target_relative_path is not None:
        rows.append(("Chemin réservé", item.target_relative_path))
        if item.target_format is not None:
            rows.append(("Format prévu", item.target_format.upper()))
    presentation = book_detail_presentation(
        title=item.title,
        subtitle=item.author,
        thumbnail=item.thumbnail_url,
        badges=(),
        section_rows=[("Liseuse", rows)],
    )
    cover_evidence = exact_local_detail_cover(
        getattr(window, "_reader_source_items", {}).get(row.key),
        active_identity_id=identity_id,
        artifact_id=item.artifact_id,
        placement_id=item.placement_id,
    )
    if cover_evidence is None:
        page.detail.show_presentation(presentation)
    else:
        page.detail.show_local_presentation(
            presentation, cover_evidence=cover_evidence,
        )
    # A dry-run is a temporary observation of an exact list snapshot. It is
    # neither an instruction to deliver/remove nor a persistent presence
    # indicator. Filter/profile/device refresh clears it atomically.
    from .reader_usb_decisions import ReaderUsbDecisionDetails
    details = getattr(window, "_reader_usb_decision_details", None)
    snapshot = getattr(window, "_reader_library_snapshot", None)
    if (type(details) is ReaderUsbDecisionDetails
            and details.status == "scanned"
            and details.executable is False
            and snapshot is getattr(window, "_reader_usb_detail_source_snapshot", None)
            and details.identity_id == identity_id
            and details.device_id == getattr(window, "_reader_selected_device_id", None)
            and type(details.observed_at) is int
            and 0 <= int(time.time()) - details.observed_at <= 300):
        decision = next(
            (candidate for candidate in details.books
             if candidate.book_key == item.key
             and candidate.executable is False),
            None,
        )
        if decision is not None:
            page.detail.add_group("Dernier examen USB · lecture seule", [
                ("Décision", decision.state_label),
                ("Motif", decision.reason_label),
                ("Observation ponctuelle", decision.current_label),
                ("Examiné le", format_recent_timestamp(details.observed_at, detailed=True)),
                ("Validité", "Aperçu temporaire · aucun transfert ou retrait"),
            ])
    original = getattr(window, "_reader_source_items", {}).get(row.key)
    if (type(original) is dict
            and original.get("identity_id") == identity_id):
        # The existing Library detail owns the same Open/Mettre/Retirer
        # actions, preserving Core revalidation and no automatic transfer.
        # Prefer the actual local placement proven by the snapshot over a
        # catalogue card's optional/stale placement identifier.
        scoped = dict(original)
        scoped.update({
            "placement_id": item.placement_id,
            "artifact_id": item.artifact_id,
            "identity_id": identity_id,
            "local": True,
        })
        window._add_local_book_actions(page.detail, scoped)
    # An explicit second action reserves a deterministic destination for a
    # local 'keep' intention. This changes SQLite only, never the USB volume.
    from .reader_target_actions import append_reader_target_action
    append_reader_target_action(
        window, page.detail, item, Gtk=getattr(window, "_reader_gtk", None),
    )


__all__ = ["build_readers_page", "render_readers", "reader_selected"]
