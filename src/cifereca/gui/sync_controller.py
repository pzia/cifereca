"""GTK synchronization page and runner orchestration (#1131).

This module delegates exclusively to existing service/broker contracts, and
uses MainWindow as a host without importing it or starting threads of its own.
"""
from __future__ import annotations

from typing import Any

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Pango

from ..plugin_api import SyncRequest
from .action_widgets import add_css, clear_box
from .sync_view import (
    sync_identity_action_label, sync_source_presentation,
    sync_source_attention, sync_source_row_labels,
    sync_local_preflight_presentation, sync_local_reconciliation_presentation,
)
from .task_runner import TaskPriority
from .sync_action_scope import capture_sync_action_scope, sync_action_scope_current, schedule_contention_expiry
from .sync_action_layout import add_sync_action, sync_action_row
from .sync_source_details import add_sync_detail


def _build_sync_page(self):
    if getattr(self, "_closed", False):
        return Gtk.Label(label="Synchronisation indisponible")
    page_token = object()
    self._sync_page_token = page_token
    # #2141: keep the account context and global actions visible while only
    # the potentially long list of sources scrolls. Previously the whole page
    # lived inside this ScrolledWindow and lost its identity/status on scroll.
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_vexpand(True)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    for edge in ("bottom", "start", "end"):
        getattr(outer, "set_margin_" + edge)(20)
    heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    for edge in ("top", "start", "end"):
        getattr(heading, "set_margin_" + edge)(20)
    heading.set_margin_bottom(8)
    title = Gtk.Label(label="Synchronisation", xalign=0); title.set_hexpand(True); add_css(title, "page-title")
    title.set_wrap(True)
    title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    title.set_width_chars(1)
    refresh = self.action_button("Actualiser l’affichage", "view-refresh-symbolic")
    refresh.set_tooltip_text(
        "Relire les états disponibles, sans lancer de synchronisation ni acquisition."
    )
    all_now = self.action_button(
        "Actualiser les synchronisations actives",
        "emblem-synchronizing-symbolic", suggested=True,
    )
    self._sync_all_button = all_now
    heading.append(title)
    self._sync_summary = Gtk.Label(label="Sélectionnez une identité", xalign=0)
    self._sync_summary.set_wrap(True)
    heading.append(self._sync_summary)
    self._consultation_sources_summary = Gtk.Label(label="", xalign=0)
    self._consultation_sources_summary.set_wrap(True)
    self._consultation_sources_summary.set_visible(False)
    heading.append(self._consultation_sources_summary)
    # Aggregated, closed-state attention summary is independent from
    # per-account acquisition or inventory consent, and reveals no account ID.
    alert_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    alert_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
    alert_text = Gtk.Label(label="", xalign=0)
    alert_text.set_wrap(True)
    alert_row.append(alert_icon)
    alert_row.append(alert_text)
    alert_row.set_visible(False)
    self._sync_attention_row = alert_row
    self._sync_attention_icon = alert_icon
    self._sync_attention_text = alert_text
    heading.append(alert_row)
    # The fixed warning banner navigates to an actual, currently visible
    # source row. It never invokes a Sync command or exposes opaque IDs.
    jump = self.action_button("Voir les points à vérifier", "go-down-symbolic")
    jump.set_tooltip_text(
        "Atteindre successivement les comptes en erreur ou avertissement, "
        "sans lancer de synchronisation."
    )
    jump.set_visible(False)
    alert_row.append(jump)
    self._sync_attention_jump_button = jump
    self._sync_attention_targets = []
    self._sync_attention_cursor = 0
    self._sync_attention_scope = None
    self._sync_scroll = scroll

    def jump_to_attention(_button):
        scope = getattr(self, "_sync_attention_scope", None)
        if (getattr(self, "_sync_page_token", None) is not page_token
                or scope is None or not sync_action_scope_current(self, scope)):
            return
        from cifereca.gui.sync_attention_navigation import (
            next_sync_attention_target, focus_sync_attention_target,
        )
        target, position = next_sync_attention_target(
            getattr(self, "_sync_attention_targets", ()),
            getattr(self, "_sync_attention_cursor", 0),
        )
        if target is not None and focus_sync_attention_target(scroll, target):
            self._sync_attention_cursor = position

    jump.connect("clicked", jump_to_attention)
    add_sync_action(heading, refresh)
    add_sync_action(heading, all_now)
    retries = self.action_button("Téléchargements à reprendre", "dialog-warning-symbolic")
    def show_retries(button):
        action_scope = capture_sync_action_scope(self, page_token=page_token)
        if action_scope is None:
            return
        from cifereca.gui.loan_download_retry_dialog import open_loan_download_retry_dialog
        open_loan_download_retry_dialog(self, action_scope, Gtk=Gtk, Adw=Adw, control=button)
    retries.connect("clicked", show_retries)
    self._sync_retry_button = retries
    retry_summary = Gtk.Label(label="", xalign=0)
    retry_summary.set_wrap(True)
    retry_summary.set_visible(False)
    self._sync_retry_summary = retry_summary
    heading.append(retry_summary)
    add_sync_action(heading, retries)
    root.append(sync_action_row(heading))
    scope_note = Gtk.Label(
        label="L'action globale actualise les inventaires et peut recevoir les fichiers disponibles "
        "lorsque le téléchargement automatique de ce compte est autorisé. "
        "Chaque compte conserve son propre réglage. Les interrupteurs ont "
        "des effets distincts : activation de la source (connexion et synchronisation "
        "disponibles), actualisation programmée des notices et droits (si prise en "
        "charge), et téléchargement automatique des achats/prêts "
        "(autorisation séparée par compte). La recherche de catalogue seule "
        "n'est pas une synchronisation.",
        xalign=0,
    )
    scope_note.set_wrap(True)
    outer.append(scope_note)
    # Source panels consume the available scroll viewport width instead of
    # inheriting a narrow natural width from their child labels/actions.
    outer.set_hexpand(True)
    self._sync_sources_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    self._sync_sources_box.set_hexpand(True)
    outer.append(self._sync_sources_box)
    refresh.connect(
        "clicked",
        lambda _b: self._refresh_sync_page()
        if capture_sync_action_scope(self, page_token=page_token) is not None
        else None,
    )
    def sync_all(button):
        # This button must never silently turn a missing identity into the
        # multi-account SyncRequest(identity_id=None) default.
        scope = capture_sync_action_scope(self, page_token=page_token)
        if scope is None:
            return
        broker = self.plugin_manager.broker("sync") if self.plugin_manager else None
        if broker is None or not sync_action_scope_current(self, scope):
            return
        request = SyncRequest(identity_id=scope.identity_id)

        def completed(_result):
            if not sync_action_scope_current(self, scope):
                return
            self._refresh_sync_page()
            if sync_action_scope_current(self, scope):
                self.refresh_library(False)

        # Once admitted, GTK navigation changes invalidate UI delivery,
        # not the exact-identity Core operation. Source-level consent and
        # binding guards remain enforced by the synchronization broker.
        self.runner.submit(
            "Synchronisation des sources…",
            lambda: broker.synchronize(request),
            completed,
            control=button,
            priority=TaskPriority.USER_ACTION,
            kind="source-sync",
        )
    all_now.connect("clicked", sync_all)
    scroll.set_child(outer)
    root.append(scroll)
    from cifereca.plugin_api.page_lifecycle import PageLifecycleV1

    def invalidate(event):
        if (not event.is_current(require_visible=False)
                or getattr(self, "_sync_page_token", None) is not page_token):
            return
        self._sync_preview_generation = getattr(self, "_sync_preview_generation", 0) + 1
        self._sync_attention_targets = []
        self._sync_attention_scope = None
        self._sync_attention_cursor = 0
        clear_box(self._sync_sources_box)
        all_now.set_sensitive(False)
        retries.set_sensitive(False)
        retry_summary.set_visible(False)
        alert_row.set_visible(False)
        jump.set_visible(False)
        self._sync_summary.set_label("État des sources à actualiser")

    def show(event):
        if event.is_current() and getattr(self, "_sync_page_token", None) is page_token:
            self._refresh_sync_page()

    def dispose():
        if getattr(self, "_sync_page_token", None) is page_token:
            self._sync_page_token = None
            self._sync_preview_generation = getattr(self, "_sync_preview_generation", 0) + 1

    root.cifereca_page_lifecycle_v1 = PageLifecycleV1(invalidate, show, dispose)
    return root


def _refresh_sync_page(self) -> None:
    if getattr(self, "_closed", False):
        return
    from cifereca.gui.consultation_sources import update_consultation_sources
    update_consultation_sources(self)
    box = getattr(self, "_sync_sources_box", None)
    if box is None: return
    clear_box(box)
    if getattr(self, "_closed", False):
        return
    page_token = getattr(self, "_sync_page_token", None)
    self._sync_preview_generation = getattr(self, "_sync_preview_generation", 0) + 1
    preview_generation = self._sync_preview_generation
    broker = self.plugin_manager.broker("sync") if self.plugin_manager else None
    identity = self.service.current_identity
    all_now = getattr(self, "_sync_all_button", None)
    retries = getattr(self, "_sync_retry_button", None)
    retry_summary = getattr(self, "_sync_retry_summary", None)
    if retries is not None:
        retries.set_sensitive(False)
    if retry_summary is not None:
        retry_summary.set_visible(False)
    summary = getattr(self, "_sync_summary", None)
    alert_row = getattr(self, "_sync_attention_row", None)
    self._sync_attention_targets = []
    self._sync_attention_cursor = 0
    self._sync_attention_scope = None
    jump = getattr(self, "_sync_attention_jump_button", None)
    if jump is not None:
        jump.set_visible(False)
    if alert_row is not None:
        # Reset before all early returns (no broker, no identity, stale scope).
        alert_row.set_visible(False)
    if summary is not None:
        summary.set_label("État des sources indisponible")
    global_label = sync_identity_action_label(identity)
    if all_now is not None:
        all_now._cifereca_action_label = global_label
        child = all_now.get_child()
        if child is not None and callable(getattr(child, "set_label", None)):
            child.set_label(global_label)
        else:
            all_now.set_label(global_label)
        all_now.set_sensitive(False)
    if broker is None:
        if all_now is not None:
            all_now.set_tooltip_text("Synchronisation indisponible : broker absent")
        box.append(Gtk.Label(label="Broker de synchronisation indisponible", xalign=0)); return
    # A page showing no identity cannot expose per-account sync controls.
    scope = capture_sync_action_scope(
        self, page_token=page_token, preview_generation=preview_generation,
    )
    if scope is None:
        if summary is not None:
            summary.set_label("Sélectionnez une identité")
        if all_now is not None:
            all_now.set_sensitive(False)
        box.append(Gtk.Label(
            label="Sélectionnez une identité avant de synchroniser.",
            xalign=0,
        ))
        return
    self._sync_attention_scope = scope
    if retries is not None:
        retries.set_sensitive(True)
    if retry_summary is not None and hasattr(self.service, "storage"):
        from cifereca.gui.loan_download_retry_dialog import refresh_loan_download_retry_summary
        refresh_loan_download_retry_summary(self, scope, retry_summary)
    # A failed or malformed broker enumeration must not crash the entire
    # Synchronisation page or masquerade as an empty, healthy inventory.
    def sources_unavailable():
        if not sync_action_scope_current(self, scope):
            return
        if summary is not None:
            summary.set_label("État des sources indisponible · lecture impossible")
        if alert_row is not None:
            self._sync_attention_icon.set_from_icon_name("dialog-error-symbolic")
            self._sync_attention_text.set_label(
                "Impossible de lire les sources. Actualisez l’affichage pour réessayer."
            )
            alert_row.set_visible(True)
        box.append(Gtk.Label(
            label="Sources indisponibles pour cette identité.",
            xalign=0,
        ))

    try:
        rows = broker.sources(scope.identity_id)
    except Exception:
        # Provider exceptions may contain signed URLs or authentication data;
        # show only an actionable, fixed UI message.
        sources_unavailable()
        return
    if not sync_action_scope_current(self, scope):
        return
    if type(rows) not in (list, tuple) or len(rows) > 1024:
        sources_unavailable()
        return
    # Never render or enable another identity's broker row.
    rows = [
        source for source in rows
        if getattr(source, "identity_id", None) == scope.identity_id
    ]
    # Configured credentials without live sessions remain inert notices,
    # never broker SyncSourceRefs. Enumerate bounded provider IDs from this
    # identity's configuration without rendering any account credentials.
    from re import fullmatch
    from cifereca.core.sync_connection_visibility import unavailable_configured_connections
    try:
        reader = getattr(getattr(self.service, "config", None), "provider_accounts", None)
        configured = reader() if callable(reader) else ()
        if type(configured) not in (tuple, list) or len(configured) > 512:
            configured = ()
    except Exception:
        configured = ()
    configured_provider_ids = sorted({
        entry["provider"] for entry in configured
        if type(entry) is dict and entry.get("identity_id") == scope.identity_id
        and type(entry.get("provider")) is str
        and fullmatch(r"[a-z][a-z0-9-]{0,63}", entry["provider"]) is not None
    })[:64]
    unavailable_connections = tuple(
        notice for provider_id in configured_provider_ids
        for notice in unavailable_configured_connections(
            self.service, scope.identity_id, provider_id=provider_id,
        )
    )
    if not sync_action_scope_current(self, scope):
        return
    # A configured but disconnected credential is intentionally NOT a
    # SyncSourceRef and cannot be synchronized. Its existing notice must still
    # contribute to the fixed, identity-scoped attention banner. Voluntarily
    # disabled accounts/plugins are not actionable errors.
    unavailable_connection_warnings = sum(
        getattr(notice, "state", None) in {
            "not_connected", "plugin_missing", "plugin_unavailable",
            "invalid_configuration",
        }
        for notice in unavailable_connections
    )
    schedule_contention_expiry(self, scope, rows, GLib.timeout_add_seconds)
    presentations = [sync_source_presentation(source) for source in rows]
    # Keep a user's open account tools across passive refreshes, but never
    # carry that disclosure state into another identity or retain stale rows.
    open_tools = (getattr(self, "_sync_tools_state", {})
                  if getattr(self, "_sync_tools_identity", None) == scope.identity_id
                  else {})
    self._sync_tools_identity = scope.identity_id
    self._sync_tools_state = {
        source.source_id: open_tools.get(source.source_id, False) is True
        for source in rows
    }
    # Number genuinely indistinguishable same-provider connections without
    # exposing any private credential/account/source ID. Unique titles stay
    # unchanged to preserve existing keyboard navigation and accessible names.
    row_titles = sync_source_row_labels(rows)
    actionable = any(item.action_enabled for item in presentations)
    if summary is not None:
        # Also imported in the standalone AST-based GTK controller harness.
        from cifereca.gui.sync_source_controls_overview import sync_axes_dashboard_summary
        summary.set_label(
            f"{len(rows)} source(s) · "
            f"{sum(item.action_enabled for item in presentations)} synchronisable(s) maintenant"
            + (f" · {len(unavailable_connections)} connexion(s) configurée(s) non disponible(s)"
               if unavailable_connections else "")
            + "\n" + sync_axes_dashboard_summary(rows, broker)
        )
    if alert_row is not None:
        # Never use provider diagnostics or source labels in the global
        # attention count; the bounded fixed-state projection is shared with
        # the individual per-account indicators.
        alerts = [sync_source_attention(source) for source in rows]
        errors = sum(alert is not None and alert[0] == "error" for alert in alerts)
        warnings = (
            sum(alert is not None and alert[0] == "warning" for alert in alerts)
            + unavailable_connection_warnings
        )
        infos = sum(alert is not None and alert[0] == "info" for alert in alerts)
        if errors or warnings:
            if jump is not None:
                jump.set_visible(True)
            self._sync_attention_icon.set_from_icon_name(
                "dialog-error-symbolic" if errors else "dialog-warning-symbolic"
            )
            extra = f" · {infos} couverture(s) partielle(s) informative(s)" if infos else ""
            self._sync_attention_text.set_label(
                f"À vérifier : {errors} échec(s) · {warnings} avertissement(s)"
                + extra + ". Consultez les comptes signalés ci-dessous."
            )
            alert_row.set_visible(True)
        elif infos:
            self._sync_attention_icon.set_from_icon_name("dialog-information-symbolic")
            self._sync_attention_text.set_label(
                f"Information : {infos} source(s) à couverture partielle ; "
                "aucun échec local déclaré."
            )
            alert_row.set_visible(True)
    if all_now is not None:
        all_now.set_sensitive(actionable)
        all_now.set_tooltip_text(
            "Exécuter la synchronisation de cette identité. "
            "Selon les capacités et autorisations déjà enregistrées, "
            "des fichiers peuvent être reçus automatiquement. "
            "Ce bouton ne change aucun consentement."
            if actionable
            else "Aucune source activée, connectée et synchronisable pour cette identité"
        )
    def append_catalogue_searches():
        """Read-only active catalogue inventory: never invent catalogue sync.

        Sources may be singleton_public and have no Account. The Core's
        declared capability snapshot is metadata-only and identity-scoped.
        No switch, network request, sync job or download is created here.
        """
        from cifereca.gui.sync_catalogue_overview import (
            format_catalogue_overview, validated_catalogue_rows,
        )

        def set_catalogue_summary(snapshot):
            # Some legacy inline provider panels also use 'summary' as a
            # local variable for a typed status dictionary. Never close over
            # that mutable loop binding instead of the actual GTK label.
            header = getattr(self, "_sync_summary", None)
            if (header is not None
                    and callable(getattr(header, "set_label", None))
                    and callable(getattr(header, "get_label", None))
                    and sync_action_scope_current(self, scope)):
                # Only a closed, read-only capability count is shown. Never
                # invent a catalogue-refresh control from search support.
                header.set_label(header.get_label() + "\n"
                                 + format_catalogue_overview(snapshot))

        reader = getattr(self.service, "catalogue_source_capabilities", None)
        if not callable(reader):
            set_catalogue_summary(None)
            return
        try:
            raw = reader(identity_id=scope.identity_id)
        except Exception:
            # A plugin/provider diagnostic can contain signed URLs, so do
            # not echo it. Personal-library sync cards remain available.
            set_catalogue_summary(None)
            return
        if not sync_action_scope_current(self, scope):
            return
        try:
            snapshot = validated_catalogue_rows(raw)
        except Exception:
            # A malformed object is not a verified source declaration.
            snapshot = None
        set_catalogue_summary(snapshot)
        if snapshot is None:
            return
        catalogues = [item for item in snapshot
                      if item.catalog_search_supported and item.refresh_unsupported]
        if not catalogues:
            return
        # A disclosure keeps the #2141 dense Synchronisation page usable.
        # These are catalogue SEARCH capabilities, not synchronizable cards.
        disclosure = Gtk.Expander(label=f"Catalogues · recherche ({len(catalogues)})")
        # A disconnected configured catalogue must remain discoverable without
        # pretending that a remote search or catalogue sync is available.
        disclosure.set_expanded(any(
            item.identity_scope == "authenticated"
            and getattr(item, "catalog_search_available", None) is not True
            for item in catalogues
        ))
        group = Adw.PreferencesGroup()
        group.set_title("Recherche de catalogues — aucune actualisation d’index")
        for item in catalogues:
            row = Adw.ActionRow()
            # Only registered descriptor IDs, never credentials, can label
            # a catalogue in this read-only section.
            # Names are descriptor metadata, not supplier-specific policies.
            # A missing/invalid display name falls back to the bounded ID
            # already validated above; never render provider diagnostics.
            name_reader = getattr(self.service, "provider_display_name", None)
            try:
                display_name = name_reader(item.provider_id) if callable(name_reader) else None
            except Exception:
                display_name = None
            if (type(display_name) is not str or not 1 <= len(display_name) <= 80
                    or not display_name.isprintable()
                    or any(char in display_name for char in "/\\?@")):
                display_name = item.provider_id
            row.set_title(display_name)
            availability = (
                "Recherche disponible"
                if getattr(item, "catalog_search_available", None) is True
                else "Recherche indisponible (source non connectée)"
            )
            scope_label = (
                "Catalogue public"
                if item.identity_scope == "public"
                else "Catalogue avec compte"
            )
            row.set_subtitle(
                f"{scope_label} · {availability}\n"
                "Synchronisation de catalogue non prise en charge ; "
                "aucun téléchargement."
            )
            group.add(row)
        disclosure.set_child(group)
        # Descriptor callbacks may change navigation or close the window.
        # Never attach a catalogue snapshot captured for an obsolete scope.
        if sync_action_scope_current(self, scope):
            box.append(disclosure)

    def append_unavailable_connections():
        # Disabled cards cannot be routed through broker.synchronize_source,
        # toggled as SyncSourceRef, or used as proof of an active loan.
        descriptions = {
            "not_connected": "Compte configuré · connexion non établie dans cette session.",
            "account_disabled": "Compte désactivé dans la configuration de ce profil.",
            "plugin_missing": "Plugin absent ou non chargé.",
            "plugin_unavailable": "Plugin non prêt.",
            "plugin_disabled": "Plugin désactivé pour ce profil.",
            "invalid_configuration": "Configuration du compte à vérifier.",
        }
        # Only validated descriptor display names can decorate these cards.
        label_reader = getattr(self.service, "provider_display_name", None)
        labels = {}
        for provider_id in configured_provider_ids:
            try:
                name = label_reader(provider_id) if callable(label_reader) else None
            except Exception:
                name = None
            labels[provider_id] = (
                name if type(name) is str and 1 <= len(name) <= 80
                and name.isprintable() and not any(c in name for c in "/\\?@")
                else provider_id
            )
        totals = {}
        for notice in unavailable_connections:
            totals[notice.provider_id] = totals.get(notice.provider_id, 0) + 1
        seen = {}
        for notice in unavailable_connections:
            if not sync_action_scope_current(self, scope):
                return
            provider_id = notice.provider_id
            seen[provider_id] = seen.get(provider_id, 0) + 1
            group = Adw.PreferencesGroup()
            group.set_hexpand(True)
            add_css(group, "sync-source-panel")
            row = Adw.ActionRow()
            row.set_title(
                labels.get(provider_id, provider_id) + " · Connexion configurée"
                + (f" ({seen[provider_id]})" if totals[provider_id] > 1 else "")
            )
            row.set_subtitle(
                descriptions[notice.state]
                + "\nPrêts : synchronisation impossible sans compte connecté et vérifié."
            )
            row.set_subtitle_lines(0)
            icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
            icon.set_valign(Gtk.Align.CENTER)
            row.add_prefix(icon)
            if notice.can_reconnect and callable(getattr(self, "connect_configured_sources", None)):
                reconnect = self.action_button(
                    "Reconnecter toutes les sources", "view-refresh-symbolic",
                )
                reconnect.set_tooltip_text(
                    "Action volontaire : relance les connexions et leur synchronisation d’ouverture"
                )
                def retry(button):
                    if not sync_action_scope_current(self, scope):
                        return
                    button.set_sensitive(False)
                    from cifereca.gui.startup_lifecycle import connection_caller
                    with connection_caller(self, "explicit_refresh"):
                        self.connect_configured_sources()
                reconnect.connect("clicked", retry)
                row.add_suffix(reconnect)
            group.add(row)
            box.append(group)
            if notice.state in {
                "not_connected", "plugin_missing", "plugin_unavailable",
                "invalid_configuration",
            }:
                self._sync_attention_targets.append(("warning", row))

    if not rows:
        if not unavailable_connections:
            box.append(Gtk.Label(label="Aucune source synchronisable pour cette identité", xalign=0))
        append_unavailable_connections()
        append_catalogue_searches()
        return
    append_unavailable_connections()
    # Prioritize actual sync-capable accounts. Public-only catalogues remain
    # reachable and activatable, but must not push Kobo/Numilog below the fold.
    ordered_sources = sorted(
        zip(rows, presentations, row_titles),
        key=lambda item: (item[0].sync_capable is not True, not item[1].action_enabled),
    )
    for source, presentation, display_label in ordered_sources:
        if not sync_action_scope_current(self, scope):
            return
        # Refuse a broker row whose ownership does not match the explicitly
        # selected profile. No toggle/preview may be wired to that row.
        if getattr(source, "identity_id", None) != scope.identity_id:
            continue
        source_consent_api = all(callable(getattr(broker, name, None)) for name in (
            "source_sync_consent", "set_source_sync_consent",
        ))
        if source_consent_api:
            presentation = sync_source_presentation(source, canonical=True)
        # The scoped broker order determines ephemeral labels only; sid remains
        # the opaque, separate source route for each row.
        group = Adw.PreferencesGroup()
        # A distinct visual boundary must survive a long expanded tools list:
        # group and actions are scoped to exactly this account.
        group.set_hexpand(True)
        add_css(group, "sync-source-panel")
        box.append(group)
        group._cifereca_sync_tools_state = self._sync_tools_state
        group._cifereca_sync_source_id = source.source_id
        row = Adw.ActionRow(); row.set_title(display_label)
        add_css(row, "sync-source-heading")
        if source.sync_capable is True:
            # Errors cannot disappear in low-contrast multi-line subtitles or
            # behind the per-account tools expander. An icon and a short fixed
            # first line stay at the source header without provider secrets.
            alert = sync_source_attention(source)
            if alert is not None:
                severity, message = alert
                if severity in {"error", "warning"}:
                    self._sync_attention_targets.append((severity, row))
                icon = Gtk.Image.new_from_icon_name(
                    "dialog-error-symbolic" if severity == "error"
                    else "dialog-information-symbolic" if severity == "info"
                    else "dialog-warning-symbolic"
                )
                icon.set_valign(Gtk.Align.CENTER)
                icon.set_tooltip_text(message)
                add_css(icon, severity)
                row.add_prefix(icon)
            # Keep the full phase/account evidence below the prominent line.
            # The two policy controls are independent of the source ON/OFF
            # switch and of the last-run delivery result. Read only the
            # existing Core broker state; never infer a server quota or a
            # catalogue-sync capability from a source label.
            from cifereca.gui.sync_source_controls_overview import (
                sync_source_controls_overview,
            )
            control_overview = sync_source_controls_overview(source, broker)
            # Preserve the existing first-line provider identity contract
            # (including accessible name and old GTK consumers), while
            # placing the two settings immediately under that fixed heading.
            display_summary = presentation.summary
            if control_overview:
                head, separator, remainder = display_summary.partition("\n")
                display_summary = (
                    head + "\n" + control_overview
                    + ("\n" + remainder if separator else "")
                )
            # Preserve the full evidence for the optional disclosure, but
            # show no more than two lines in the account header. This keeps
            # the problem and its next step ahead of diagnostic phase text.
            from cifereca.gui.sync_source_card_guidance import (
                sync_source_card_guidance,
            )
            next_step = sync_source_card_guidance(source, alert)
            # #3416: the full typed Core receipt stays in the hover/focus
            # summary. Show its compact counts without hiding a current
            # warning, guidance or disabled-source state.
            from cifereca.gui.sync_view import sync_source_cycle_pulse
            pulse = (
                sync_source_cycle_pulse(source)
                if getattr(source, "enabled", None) is True else ""
            )
            if pulse and alert is None and not next_step:
                head, separator, remainder = display_summary.partition("\n")
                display_summary = (
                    head + "\n" + pulse
                    + ("\n" + remainder if separator else "")
                )
            elif pulse:
                next_step = pulse + (" · " + next_step if next_step else "")
            if getattr(source, "enabled", None) is False:
                # The previous failed/partial run remains in the tooltip but
                # must not dominate the collapsed card of a voluntarily OFF
                # account or contribute to active attention counts.
                connection = (
                    "Connectée" if getattr(source, "connected", None) is True
                    else "Déconnectée"
                )
                row.set_subtitle(
                    "Synchronisation : désactivée · aucune synchronisation attendue\n"
                    f"Connexion : {connection} · dernier cycle au survol si disponible."
                )
            else:
                row.set_subtitle(
                    (alert[1] + "\n" if alert is not None else "")
                    + (next_step + "\n" if next_step else "")
                    + display_summary
                )
            row.set_subtitle_lines(2)
            # Full closed-state details remain available on hover/focus,
            # without inserting a new child into any source card. Legacy
            # GTK and E2E consumers rely on the existing controls' order.
            row.set_tooltip_text(presentation.summary)
        else:
            # An account row without sync capability is NOT evidence of a
            # public catalogue, much less an exhaustively refreshable one.
            # Keep a neutral explanation and the independent activation flag.
            row.set_subtitle(
                "Recherche de catalogue distincte, si disponible · "
                + presentation.activation_label
                + " · " + presentation.connection_label
                + "\nInventaire synchronisé non pris en charge"
            )
            row.set_subtitle_lines(2)
        toggle = Gtk.Switch(); toggle.set_active(source.enabled is True); toggle.set_valign(Gtk.Align.CENTER)
        # Account availability and automatic file consent are independent.
        # Never imply that enabling a source authorizes a new acquisition.
        toggle.set_tooltip_text(
            "Activer cette source pour la recherche éventuelle ; "
            "n’autorise aucun téléchargement automatique."
            if source.sync_capable is not True else
            "Activer cette source pour la connexion et ses synchronisations disponibles. "
            "Les téléchargements automatiques exigent une autorisation distincte. "
            "N'autorise pas à elle seule la livraison automatique des achats et prêts."
        )
        def toggled(widget, _param, sid=source.source_id):
            if not sync_action_scope_current(self, scope):
                return
            try:
                broker.set_enabled(sid, widget.get_active())
                if sync_action_scope_current(self, scope):
                    self._refresh_sync_page()
            except Exception:
                if sync_action_scope_current(self, scope):
                    # Exceptions from provider hooks may contain credentials.
                    self.show_error(
                        "Modification de la source indisponible.",
                        "Synchronisation",
                    )
        toggle.connect("notify::active", toggled); row.add_suffix(toggle)
        now = self.action_button(presentation.action_label, "emblem-synchronizing-symbolic")
        now.set_sensitive(presentation.action_enabled)
        now.set_tooltip_text(
            presentation.action_label if presentation.action_enabled else presentation.disabled_reason
        )
        def one(_button, sid=source.source_id, label=display_label):
            if not sync_action_scope_current(self, scope):
                return
            def completed(_result):
                if not sync_action_scope_current(self, scope):
                    return
                self._refresh_sync_page()
                # Refresh replaces preview_generation by design. Preserve
                # Library refresh only if identity and page owner are intact.
                refreshed = capture_sync_action_scope(self, page_token=page_token)
                if refreshed is not None and refreshed.identity_id == scope.identity_id:
                    self.refresh_library(False)
            # After admission, sid is the immutable exact source route.
            # Navigation invalidates GTK delivery, not the already accepted
            # Core operation. The broker rechecks source/account ownership,
            # enablement and consent when the queued worker actually runs.
            self.runner.submit(
                f"Synchronisation {label}…",
                lambda: broker.synchronize_source(sid),
                completed, control=_button,
                priority=TaskPriority.USER_ACTION, kind="source-sync",
            )
        now.connect("clicked", one)
        now.set_valign(Gtk.Align.CENTER)
        if source.sync_capable is True:
            add_sync_action(row, now)
            if source_consent_api:
                from cifereca.gui.source_sync_consent_controls import (
                    append_source_sync_consent_controls,
                )
                group.add(sync_action_row(row))
                append_source_sync_consent_controls(self, broker, source, scope, group)
                declared = getattr(source, "sync_capabilities", ())
                if (type(declared) in (tuple, list)
                        and "remote_inventory" in declared
                        and "scheduled_refresh" in declared):
                    from cifereca.gui.source_inventory_schedule_controls import (
                        append_source_inventory_schedule_controls,
                    )
                    append_source_inventory_schedule_controls(
                        self, broker, source, scope, group,
                    )
                # The Core broker owns both independent decisions: remote
                # notices/rights scheduling and automatic file acquisition.
                # Legacy per-vendor widgets must not re-enter this pathway.
                # even if the generic read fails or the adapter is unsupported.
                continue
        # Compatibility surface only when the generic consent controls are
        # absent: a declared materialization capability, never provider name,
        # selects explicit manual preview / confirmation. No action runs here.
        local_capabilities = getattr(source, "sync_capabilities", ())
        if (source.sync_capable is True
                and type(local_capabilities) in (tuple, list)
                and "local_materialization" in local_capabilities):
            # Only a targeted Core broker may resolve the private credential.
            # Neither page building nor switching identity reads the ledger.
            preflight = self.action_button(
                "Aperçu local…", "document-properties-symbolic",
            )
            capability = True  # already validated via strict capability declaration
            supported = callable(getattr(broker, "preview_local_materialization", None))
            preflight.set_sensitive(bool(source.enabled is True and capability and supported))
            preflight.set_tooltip_text(
                "Prévisualiser ce seul compte, hors réseau, sans téléchargement"
                if capability and supported else
                "Aperçu local non pris en charge par cette source"
            )
            preflight.set_valign(Gtk.Align.CENTER)
            add_sync_action(row, preflight)
            preview_row = Adw.ActionRow()
            preview_row.set_title("Aperçu local des acquisitions")
            preview_row.set_subtitle(
                "Non consulté · pas de téléchargement ni de rafraîchissement distant"
            )
            preview_row.set_subtitle_lines(0)
            def preview_one(
                button, sid=source.source_id, identity_id=source.identity_id,
                version=preview_generation, output=preview_row,
            ):
                current = getattr(self.service.current_identity, "identity_id", None)
                if (
                    not sync_action_scope_current(self, scope)
                    or current != identity_id
                ):
                    return
                output.set_subtitle("Calcul local en cours…")
                def still_current():
                    return (
                        not getattr(self, "_closed", False)
                        and getattr(self, "_sync_preview_generation", None) == version
                        and getattr(self.service.current_identity, "identity_id", None) == identity_id
                        and sync_action_scope_current(self, scope)
                    )
                def completed(result):
                    if still_current():
                        output.set_subtitle(sync_local_preflight_presentation(result))
                def failed(_error):
                    if still_current():
                        # Never display an exception that may contain private
                        # paths, provider errors, credentials or bearer URLs.
                        output.set_subtitle(
                            "Aperçu local indisponible. Aucun téléchargement autorisé."
                        )
                self.runner.submit(
                    "Prévisualisation locale…",
                    # This is an admitted, exact-source read. Navigation
                    # only invalidates the GTK projection in completed().
                    lambda: broker.preview_local_materialization(sid),
                    completed, failed, control=button,
                    priority=TaskPriority.USER_ACTION, kind="sync-preflight",
                )
            preflight.connect("clicked", preview_one)
            group.add(sync_action_row(row))
            add_sync_detail(group, preview_row, action=preflight, source_row=row)

            # Compatibility GUI for explicitly confirmed local acquisitions.
            # Unlike the advisory local preview above, the
            # broker prepares a fresh account-bound manifest and one-use token.
            # No preparation or materialization runs while building this page.
            download_button = self.action_button(
                "Télécharger les livres manquants…", "folder-download-symbolic",
            )
            can_download = (
                source.enabled is True and source.connected is True and capability
                and callable(getattr(broker, "prepare_local_materialization", None))
                and callable(getattr(broker, "materialize_source", None))
            )
            download_button.set_sensitive(bool(can_download))
            download_button.set_tooltip_text(
                "Préparer puis confirmer le téléchargement de ce compte uniquement"
                if can_download else
                "Compte connecté et capable de téléchargement requis"
            )
            stop_download = self.action_button("Annuler le téléchargement", "process-stop-symbolic")
            stop_download.set_sensitive(False)
            # Do not add these actions to the existing source row: its
            # refresh, preview and audit buttons already consume horizontal
            # space. At 1366px GTK otherwise squeezes the source title into
            # a one-character column and expands the row to several thousand
            # pixels, putting even unrelated audit actions off-screen.
            acquisition_row = Adw.ActionRow()
            acquisition_row.set_title("Téléchargement local · confirmation obligatoire")
            acquisition_row.set_subtitle(
                "Non préparé · aucun fichier téléchargé. Vérifiez d’abord les droits et fichiers."
            )
            acquisition_row.set_subtitle_lines(0)
            download_button.set_valign(Gtk.Align.CENTER)
            add_sync_action(acquisition_row, download_button)
            stop_download.set_valign(Gtk.Align.CENTER)
            add_sync_action(acquisition_row, stop_download)
            add_sync_detail(group, acquisition_row)
            acquisition_state = {"serial": 0, "cancel": None}

            def download_current(expected_identity=source.identity_id, captured_scope=scope):
                return (
                    sync_action_scope_current(self, captured_scope)
                    and getattr(self.service.current_identity, "identity_id", None)
                        == expected_identity
                )

            def cancel_download(_button, state=acquisition_state, output=acquisition_row,
                                current=download_current):
                active = state["cancel"]
                if active is not None:
                    active.set()
                    _button.set_sensitive(False)
                    if current():
                        output.set_subtitle(
                            "Annulation demandée. Les fichiers déjà terminés sont conservés."
                        )
            stop_download.connect("clicked", cancel_download)

            def prepare_download(
                button, sid=source.source_id, identity_id=source.identity_id,
                account_label=display_label, output=acquisition_row,
                stop=stop_download, state=acquisition_state,
                current=download_current, allowed=bool(can_download),
            ):
                if not current() or not allowed or state["cancel"] is not None:
                    return
                state["serial"] += 1
                serial = state["serial"]
                state["cancel"] = None
                stop.set_sensitive(False)
                output.set_subtitle(
                    "Préparation distante des droits et vérification locale… Aucun téléchargement."
                )

                def prepared(result):
                    if not current() or state["serial"] != serial:
                        return
                    facts = getattr(result, "facts", None)
                    if (
                        getattr(result, "ok", None) is not True
                        or not isinstance(facts, dict)
                        or facts.get("status") != "prepared"
                        or facts.get("requires_explicit_confirmation") is not True
                        or facts.get("acquisition_authorized") is not False
                        or facts.get("manifest_refreshed") is not True
                    ):
                        output.set_subtitle(
                            "Préparation refusée : droits, compte ou rapprochements à vérifier. "
                            "Aucun téléchargement."
                        )
                        return
                    token = facts.get("confirmation_token")
                    expires = facts.get("expires_in_seconds")
                    counts = facts.get("counts")
                    required = (
                        "already_local_linked", "already_local_verified",
                        "needs_reconciliation", "candidate_unverified",
                        "potentially_missing", "attention_required",
                        "blocked_scope", "blocked_unlinked", "not_downloadable",
                        "invalid_manifest_items",
                    )
                    if (
                        type(token) is not str or len(token) != 64
                        or any(char not in "0123456789abcdef" for char in token)
                        or type(expires) is not int or not 0 < expires <= 600
                        or not isinstance(counts, dict)
                        or any(type(counts.get(key)) is not int
                               or not 0 <= counts[key] <= 1000000 for key in required)
                    ):
                        output.set_subtitle(
                            "Réponse de préparation invalide. Aucun téléchargement."
                        )
                        return
                    linked = counts["already_local_linked"] + counts["already_local_verified"]
                    missing = counts["potentially_missing"]
                    uncertain = counts["needs_reconciliation"] + counts["candidate_unverified"]
                    blocked = sum(counts[key] for key in (
                        "attention_required", "blocked_scope", "blocked_unlinked",
                        "not_downloadable", "invalid_manifest_items",
                    ))
                    summary = (
                        f"Compte : {account_label} · déjà locaux : {linked} · "
                        f"manquants possibles : {missing} · à rapprocher : {uncertain} · "
                        f"non admissibles : {blocked}."
                    )
                    if missing == 0:
                        output.set_subtitle(summary + " Aucun fichier à télécharger.")
                        return
                    output.set_subtitle(summary + " En attente d’une confirmation explicite.")
                    dialog = Adw.MessageDialog.new(
                        self, "Confirmer les téléchargements de ce compte ?",
                        summary + "\n\nSeuls les fichiers admissibles de ce compte "
                        "seront traités. Le manifeste et les preuves locales "
                        "seront revérifiés sous verrou. Les fichiers déjà "
                        "acquis sont conservés en cas d'annulation."
                    )
                    dialog.add_response("cancel", "Annuler")
                    dialog.add_response("run", "Télécharger pour ce compte")
                    dialog.set_response_appearance(
                        "run", Adw.ResponseAppearance.SUGGESTED,
                    )

                    def response(_dialog, choice):
                        if choice != "run" or not current() or state["serial"] != serial:
                            return
                        # The token remains in this closure only: no logs,
                        # widget property or persisted setting may hold it.
                        from threading import Event
                        cancellation = Event()
                        state["cancel"] = cancellation
                        stop.set_sensitive(True)
                        output.set_subtitle(
                            "Téléchargement de ce compte en cours · nombre total inconnu…"
                        )

                        def work(report):
                            # No widget access from the worker. Scope is a
                            # GTK-free identity/page generation predicate.
                            # Authorization is the clicked, confirmed source
                            # plus the Core broker's live source/grant lease.
                            # A different GTK-selected profile is NOT
                            # revocation of this already admitted operation.
                            if cancellation.is_set():
                                return None

                            class ScopedControl:
                                def cancelled(self):
                                    return cancellation.is_set()

                                def check_cancelled(self):
                                    if self.cancelled():
                                        raise RuntimeError("Acquisition annulée")

                                def report(self, *, current=None, total=None, message=""):
                                    if self.cancelled():
                                        return
                                    if type(current) is int and 0 <= current <= 1000000:
                                        report(f"Téléchargement local · {current} fichier(s) acquis")
                                    else:
                                        report("Téléchargement local en cours…")

                            try:
                                return broker.materialize_source(
                                    sid, token, control=ScopedControl(),
                                )
                            except Exception:
                                # TaskRunner records exceptions before its
                                # callback; redact at the worker boundary.
                                raise RuntimeError("Téléchargement local indisponible") from None

                        def done(result):
                            if not current() or state["serial"] != serial:
                                return
                            stop.set_sensitive(False)
                            state["cancel"] = None
                            if result is None:
                                output.set_subtitle(
                                    "Opération interrompue : aucune nouvelle acquisition lancée."
                                )
                                return
                            facts_out = getattr(result, "facts", None)
                            facts_out = facts_out if isinstance(facts_out, dict) else {}
                            status = facts_out.get("status")
                            changed = getattr(result, "changed", None)
                            if type(changed) is not int or not 0 <= changed <= 1000000:
                                changed = None
                            count_label = (
                                f"{changed} fichier(s) acquis durablement" if changed is not None
                                else "Nombre de fichiers acquis indéterminé"
                            )
                            if getattr(result, "ok", None) is True and status == "success":
                                output.set_subtitle("Téléchargement terminé · " + count_label + ".")
                            else:
                                known_status = {
                                    "cancelled": "Annulé",
                                    "partial": "Partiel",
                                    "blocked": "Bloqué",
                                    "acquisition_busy": "Verrou occupé",
                                    "manifest_changed": "Manifeste modifié",
                                    "preview_changed": "État local modifié",
                                }.get(status if type(status) is str else None, "Non terminé")
                                output.set_subtitle(
                                    known_status + " · " + count_label
                                    + ". Relancer une préparation avant toute reprise."
                                )
                            if facts_out.get("completion_unknown") is True:
                                output.set_subtitle(
                                    "Résultat incomplet : vérifier les fichiers avant toute reprise."
                                )
                            if changed and current():
                                self.refresh_library(False)

                        def failed(_exc):
                            if current() and state["serial"] == serial:
                                stop.set_sensitive(False)
                                state["cancel"] = None
                                output.set_subtitle(
                                    "Téléchargement indisponible ; vérifier les fichiers "
                                    "avant de réessayer. Aucun rollback des fichiers acquis."
                                )

                        self.runner.submit(
                            "Téléchargement local confirmé…",
                            work, done, failed, control=button,
                            priority=TaskPriority.USER_ACTION,
                            kind="source-materialize", with_progress=True,
                            origin="user",
                        )
                    dialog.connect("response", response)
                    dialog.present()

                def failed(_error):
                    if current() and state["serial"] == serial:
                        output.set_subtitle(
                            "Préparation indisponible. Aucun téléchargement lancé."
                        )

                def prepare_work():
                    # A queued, explicitly requested preparation keeps its
                    # captured source; a stale GTK page cannot mint a
                    # confirmation because prepared() still checks current().
                    try:
                        return broker.prepare_local_materialization(sid)
                    except Exception:
                        # Do not leak a provider exception via TaskRunner.
                        raise RuntimeError("Préparation locale indisponible") from None

                self.runner.submit(
                    "Préparer les acquisitions locales…",
                    prepare_work,
                    prepared, failed, control=button,
                    priority=TaskPriority.USER_ACTION,
                    kind="sync-preflight", origin="user",
                )
            download_button.connect("clicked", prepare_download)

        else:
            group.add(sync_action_row(row))

        # Legacy fallback only: the broker's declared private-inventory
        # capability, never supplier branding, selects this read-only policy UI.
        # Malformed/missing declarations do not create schedule controls.
        inventory_capabilities = getattr(source, "sync_capabilities", ())
        if (type(inventory_capabilities) in (tuple, list)
                and 0 < len(inventory_capabilities) <= 64
                and all(type(capability) is str and bool(capability)
                        for capability in inventory_capabilities)
                and len(set(inventory_capabilities)) == len(inventory_capabilities)
                and "remote_inventory" in inventory_capabilities):
            # Inventory consent is separate from local materialization.
            def inventory_current(expected_identity=source.identity_id, captured_scope=scope):
                return (
                    sync_action_scope_current(self, captured_scope)
                    and getattr(self.service.current_identity, "identity_id", None)
                        == expected_identity
                )

            inventory_provider = str(source.provider_id).replace("-", " ").title()
            # #1346/#1905: an independent private-store policy for refreshing remote
            # inventory and rights. Never re-use the local acquisition toggle:
            # reading this policy makes no network request or download.
            inventory_reader = getattr(broker, "inventory_refresh_schedule", None)
            inventory_writer = getattr(broker, "set_inventory_refresh_schedule", None)
            inventory_mode = "unavailable"
            inventory_minutes = 60
            inventory_supported = callable(inventory_reader) and callable(inventory_writer)
            if inventory_supported:
                try:
                    raw_policy = inventory_reader(source.source_id)
                    if (
                        type(raw_policy) is dict
                        and raw_policy.get("mode") in {"manual", "on_start", "periodic"}
                        and type(raw_policy.get("interval_minutes")) is int
                        and 15 <= raw_policy["interval_minutes"] <= 10080
                    ):
                        inventory_mode = raw_policy["mode"]
                        inventory_minutes = raw_policy["interval_minutes"]
                except Exception:
                    # Never reflect provider-owned paths, URLs or credentials.
                    pass

            inventory_row = Adw.ActionRow()
            inventory_row.set_title(f"Actualisation automatique des notices {inventory_provider}")
            inventory_row.set_subtitle_lines(0)
            if inventory_mode == "manual":
                inventory_row.set_subtitle(
                    "Mode manuel (par défaut) : notices et droits à la demande. "
                    "Aucun téléchargement de fichier autorisé."
                )
            elif inventory_mode == "on_start":
                inventory_row.set_subtitle(
                    f"Actualisation des notices au démarrage autorisée "
                    f"(intervalle minimal : {inventory_minutes} min). "
                    "N'autorise aucun téléchargement."
                )
            elif inventory_mode == "periodic":
                inventory_row.set_subtitle(
                    f"Actualisation des notices périodique autorisée "
                    f"(toutes les {inventory_minutes} min, si ordonnanceur actif). "
                    "N'autorise aucun téléchargement."
                )
            else:
                inventory_row.set_subtitle(
                    "Planification des notices indisponible. "
                    "Aucune synchronisation automatique autorisée ici."
                )
            inventory_button = self.action_button(
                "Désactiver les actualisations" if inventory_mode in {"on_start", "periodic"}
                else "Planifier les notices…",
                "preferences-system-symbolic",
            )
            inventory_button.set_sensitive(bool(
                inventory_supported and (
                    inventory_mode in {"on_start", "periodic"}
                    or (inventory_mode == "manual" and source.enabled is True
                        and source.connected is True and source.sync_capable is True
                        and "remote_inventory" in source.sync_capabilities)
                )
            ))
            inventory_button.set_tooltip_text(
                "Modifie seulement la politique de notices/droits de ce compte. "
                "Aucune acquisition et aucun téléchargement."
            )
            inventory_button.set_valign(Gtk.Align.CENTER)
            add_sync_action(inventory_row, inventory_button)
            add_sync_detail(group, inventory_row)

            def change_inventory_schedule(
                button, sid=source.source_id, account_label=display_label,
                prior_mode=inventory_mode, prior_minutes=inventory_minutes,
                current=inventory_current, provider_label=inventory_provider,
            ):
                if not current() or prior_mode not in {"manual", "on_start", "periodic"}:
                    return

                def apply_mode(target):
                    if not current():
                        return
                    try:
                        fresh = inventory_reader(sid)
                        if (
                            type(fresh) is not dict
                            or fresh.get("mode") != prior_mode
                            or fresh.get("interval_minutes") != prior_minutes
                        ):
                            if current():
                                self._refresh_sync_page()
                            return
                        saved = inventory_writer(
                            sid, target, interval_minutes=prior_minutes,
                        )
                        if (
                            type(saved) is not dict
                            or saved.get("mode") != target
                            or saved.get("interval_minutes") != prior_minutes
                        ):
                            raise ValueError("invalid inventory schedule acknowledgement")
                    except Exception:
                        if current():
                            self.show_error(
                                f"Planification des notices {provider_label} indisponible.",
                                "Synchronisation",
                            )
                        return
                    if current():
                        self._refresh_sync_page()

                if prior_mode != "manual":
                    # Revocation is possible even after disconnect or rebinding
                    # and must not require a confirmation dialog.
                    apply_mode("manual")
                    return
                dialog = Adw.MessageDialog.new(
                    self, f"Planifier les notices {provider_label} ?",
                    f"Compte : {account_label}.\n\n"
                    "Ce réglage autorise uniquement la mise à jour des "
                    "notices des livres possédés et des droits du compte : "
                    "sans téléchargement EPUB/ACSM, sans ADEPT ni "
                    "acquisition. Le catalogue commercial public est une recherche "
                    "distincte. La cadence est limitée par le "
                    f"dernier essai et un intervalle de {prior_minutes} min. "
                    "L’actualisation périodique nécessite un ordonnanceur actif. "
                    "Vous pourrez revenir au mode manuel à tout moment.",
                )
                dialog.add_response("cancel", "Annuler")
                dialog.add_response("on_start", "Au démarrage")
                dialog.add_response("periodic", "Périodique")
                dialog.set_response_appearance(
                    "on_start", Adw.ResponseAppearance.SUGGESTED,
                )

                def on_response(_dialog, choice):
                    if choice in {"on_start", "periodic"} and current():
                        apply_mode(choice)

                dialog.connect("response", on_response)
                dialog.present()

            inventory_button.connect("clicked", change_inventory_schedule)

    # Personal inventories come first. Public and authenticated catalogue
    # searches remain an optional, collapsed second section.
    if sync_action_scope_current(self, scope):
        append_catalogue_searches()


def run_opening_sync(self, control: Gtk.Widget | None = None, *, deep: bool = False) -> None:
    # Connection completion schedules this via GLib.idle_add. The window
    # might have closed after scheduling but before this callback runs.
    if getattr(self, "_closed", False):
        return
    # Only startup_coordinator's scoped initial callback can set this flag.
    # The worker's future completion captures it, independent of a later
    # identity/profile switch or an unrelated manual opening command.
    user_requested = (
        control is not None
        or getattr(self, "_opening_sync_explicit_request", False) is True
    )
    first_opening = (
        getattr(self, "_source_inventory_startup_pending", False) is True
        and not user_requested and deep is False
    )
    origin = "user" if user_requested else "maintenance" if deep else "automatic"
    # Opening Sync spans every configured identity. Its Core is bound at
    # admission, independently from later account/window navigation.
    opening_service = self.service
    from cifereca.core.source_context import source_context_epoch
    from cifereca.plugin_api import Cancelled

    try:
        opening_epoch = source_context_epoch(opening_service)
    except ValueError:
        return

    def opening_epoch_current():
        try:
            return source_context_epoch(opening_service) == opening_epoch
        except (TypeError, ValueError):
            return False

    def opening_scope_current():
        return (not getattr(self, "_closed", False)
                and self.service is opening_service
                and opening_epoch_current())

    def progress(event: dict[str, Any], report) -> None:
        if not opening_scope_current():
            return
        kind = str(event.get("event") or "")
        if kind == "identity_begin":
            # Identity IDs are private internal routing keys. If the service
            # has no user-facing name, do not fall back to the raw ID.
            identity_label = event.get("label")
            identity_label = identity_label.strip() if type(identity_label) is str else ""
            label = f"Synchronisation · {identity_label or 'une identité'}…"
            report(label)
    def work(report):
        # Preserve the already admitted Core even if the window displays a
        # replacement service. Only revocation of that Core's own epoch (or
        # teardown) cancels its operation; delivery still needs the UI scope.
        if getattr(self, "_closed", False) or not opening_epoch_current():
            raise Cancelled("opening_sync_scope_changed")
        try:
            return opening_service.opening_sync(
                progress=lambda event: progress(event, report), deep=deep,
            )
        except Exception as exc:
            if isinstance(exc, Cancelled):
                raise Cancelled("opening_sync_cancelled") from None
            from cifereca.locking import LockBusyError
            from cifereca.providers import ProviderConfigurationError
            if (isinstance(exc, ProviderConfigurationError)
                    and isinstance(exc.__cause__, LockBusyError)):
                raise LockBusyError("Synchronisation déjà en cours") from None
            # TaskRunner also renders failed worker payloads in global GTK
            # feedback *before* invoking err(). Never enqueue a raw provider
            # exception with a bearer URL/path/account ID into that boundary.
            raise RuntimeError("Synchronisation des bibliothèques indisponible") from None

    def ok(summary: dict[str, Any]) -> None:
        if not opening_scope_current():
            return
        from time import perf_counter

        def record_gtk_phase(phase: str, started: float) -> None:
            # This callback runs on GTK. Count only the local model/render
            # cost, not provider HTTP, background Core work, or async Library
            # refreshes scheduled below. UiPerfMonitor bounds the samples.
            record = getattr(getattr(self, "ui_perf", None), "record_phase", None)
            if not callable(record):
                return
            try:
                record(
                    "opening-sync", phase, (perf_counter() - started) * 1000,
                    trigger=origin,
                    outcome="success",
                )
            except Exception:
                # Optional performance capture may never break Sync delivery.
                pass

        from cifereca.gui.library_refresh import startup_sync_outcome
        identities = summary.get("identities")
        mirror = summary.get("catalog_mirror")
        complete = (
            type(identities) is list
            and all(type(row) is dict and row.get("status") == "success" for row in identities)
            and type(mirror) is dict and mirror.get("status") == "inventory_only"
        )
        startup_sync_outcome(
            self, ("unconfirmed" if summary.get("library_projection_complete") is False
                   else "success") if complete else "partial",
        )
        started = perf_counter()
        self._render_dashboard()
        record_gtk_phase("model_update", started)
        started = perf_counter()
        self._populate_loans(self.service.last_loans)
        record_gtk_phase("render", started)
        # Both views must observe the commit even when an explicit or
        # automatic read was already in flight.
        from cifereca.gui.library_refresh import invalidate_library, invalidate_recent
        invalidate_library(self)
        invalidate_recent(self)
        acquisitions = sum(int(x.get("new_acquisitions") or 0) for x in summary.get("identities", []))
        attention = sum(int(x.get("attention_required") or 0) for x in summary.get("identities", []))
        errors = sum(int(x.get("errors") or 0) for x in summary.get("identities", []))
        def guard_count(key: str) -> int:
            values = [row.get(key) for row in summary.get("identities", [])]
            return sum(value for value in values
                       if type(value) is int and 0 <= value <= 1_000_000)

        borrower = guard_count("skipped_borrower_binding")
        cross_identity = guard_count("skipped_cross_identity")
        if acquisitions or attention or errors or borrower or cross_identity:
            message = f"Synchronisation : {acquisitions} acquisition(s), {attention} action(s), {errors} erreur(s)"
            reasons = []
            if borrower:
                reasons.append(f"{borrower} association(s) emprunteur à configurer")
            if cross_identity:
                reasons.append(f"{cross_identity} conflit(s) entre identités")
            if reasons:
                message += " · " + ", ".join(reasons)
            needs_attention = bool(attention or errors or borrower or cross_identity)
            self._activity_result(
                message, success=not needs_attention, persistent=needs_attention,
            )
        # The global opening worker has finished and released its process
        # acquisition lock. Only now may opted-in Kobo inventory sources
        # request a *separate* metadata/rights refresh. No opt-in => no task.
        if first_opening:
            from .source_inventory_startup import dispatch_after_opening
            dispatch_after_opening(self)
    def err(exc: BaseException) -> None:
        if not opening_scope_current():
            return
        from cifereca.gui.library_refresh import startup_sync_outcome
        startup_sync_outcome(self, "failed")
        from cifereca.locking import LockBusyError
        if isinstance(exc, LockBusyError):
            self.diagnostics.add("SYNC", "opening sync", "warning",
                                 detail={"reason": "operation_busy"})
            self._render_dashboard()
            return
        if isinstance(exc, Cancelled):
            self.diagnostics.add("SYNC", "opening sync", "warning",
                                 detail={"reason": "opening_sync_cancelled"})
            self._render_dashboard()
            return
        self.diagnostics.add("SYNC", "opening sync", "error", detail={"reason": "opening_sync_failed"})
        self._render_dashboard()
        if control is not None:
            self.show_error("Synchronisation des bibliothèques indisponible.", "Synchronisation impossible")
    task_label = "Vérification complète de la bibliothèque…" if deep else "Synchronisation des bibliothèques…"
    self.runner.submit(
        task_label, work, ok, err, control=control,
        priority=TaskPriority.USER_ACTION if user_requested else (TaskPriority.MAINTENANCE if deep else TaskPriority.ACTIVE_LOAN),
        kind="deep-sync" if deep else "opening-sync",
        with_progress=True,
        # Opening sync covers *all configured identities*: its automatic
        # shallow requests have one scope. Never coalesce a physical refresh
        # button, a deep verification, or a distinct source sync.
        coalesce_key="opening:global:shallow" if not user_requested and not deep else None,
        origin=origin,
    )

# Reader/storage targets are provided by storage.target plugins.
# The first 0.9.2 prototype intentionally has no brand-specific reader UI.
