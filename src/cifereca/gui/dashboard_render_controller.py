"""P0 #1051: render current identity overview without retaining GTK ownership.

The host controls lifetime and service snapshot; Gtk and CSS styling are
explicitly injected, and plugin overview notifications are not duplicated.
No activation, subscriptions, provider traffic or implicit rescan is started.
"""
from __future__ import annotations

from datetime import datetime

from ..plugin_api.digital_loan_availability import digital_loan_availability_lines

def _dashboard_count(stats: dict, key: str) -> str:
    """In a dashboard snapshot, unknown is not a real count of zero."""
    value = stats.get(key)
    return str(value) if type(value) is int and value >= 0 else "—"


def _dashboard_has_no_loan_source(card: object, stats: object) -> bool:
    """A negative loan statement requires scoped, live capability evidence.

    Provider IDs, absent live sessions and a zero count are not evidence of
    missing loan support. Never turn an unknown lender into a false absence.
    """
    if type(card) is not dict or type(stats) is not dict:
        return False
    if card.get("loan_sources_explicitly_absent") is not True:
        return False
    caps = card.get("capabilities")
    if isinstance(caps, (list, tuple)) and any(
        type(cap) is dict and cap.get("id") == "loans" for cap in caps
    ):
        return False
    observed = stats.get("loan_sources_observed")
    known = stats.get("known_loans")
    # Historical loans remain visible after source disconnect or revocation.
    return not ((type(observed) is int and observed > 0)
                or (type(known) is int and known > 0))


def _dashboard_source_label(source: object) -> str:
    """Display the plugin-provided name without interpreting its provider ID."""
    if type(source) is not dict:
        return "Source inconnue"
    label = source.get("label")
    return label if type(label) is str and label.strip() else "Source inconnue"


def render_dashboard(window, *, Gtk, add_css) -> None:
    if getattr(window, '_closed', False):
        return
    token = object()
    window._dashboard_render_token = token

    def is_current():
        return (
            not getattr(window, "_closed", False)
            and getattr(window, "_dashboard_render_token", None) is token
        )

    if hasattr(window, '_refresh_statistics'):
        window._refresh_statistics()
    if not is_current():
        return

    # A plugin may unsubscribe, replace the entire listener list or dispose
    # MainWindow while handling the first notification. Snapshot iteration is
    # safe only while the original callback is still actively registered.
    for callback in list(getattr(window, "_overview_listeners", [])):
        if not is_current():
            return
        if not any(listener is callback for listener in getattr(window, "_overview_listeners", ())):
            continue
        try:
            callback()
        except Exception as exc:
            if is_current():
                window.diagnostics.add(
                    "UI", "identity overview callback", "error",
                    detail={"error": type(exc).__name__},
                )
    if not is_current() or not hasattr(window, "dashboard_cards"):
        return
    child = window.dashboard_cards.get_first_child()
    while child is not None:
        if not is_current():
            return
        nxt = child.get_next_sibling()
        window.dashboard_cards.remove(child)
        child = nxt
    if not is_current():
        return
    cards = window.service.dashboard_state()
    if not is_current():
        return
    capacity_panel = getattr(window, "dashboard_capacity_summary", None)
    if capacity_panel is not None:
        from .consultation_capacity_host import read_capacity_for_window
        from ..plugin_api.consultation_capacity import consultation_capacity_lines
        summary, details = consultation_capacity_lines(read_capacity_for_window(window))
        if not is_current():
            return
        capacity_panel.set_label(summary)
        window.dashboard_capacity_detail_text.set_label("\n".join(details))
        window.dashboard_capacity_details.set_visible(bool(details))
    # A transient contradictory selection cannot make the fallback inspect
    # loans for multiple profiles. Keep the ordinary overview visible.
    selected = [
        card.get("identity_id") for card in cards
        if type(card) is dict and card.get("selected") is True
    ]
    selected_id = (
        selected[0] if len(selected) == 1
        and type(selected[0]) is str and selected[0] else None
    )
    for card in cards:
        if not is_current():
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(14); box.set_margin_end(14)
        add_css(box, "cover-frame")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name = Gtk.Button(label=str(card.get("label") or "Utilisateur")); name.set_hexpand(True)
        name.get_child().set_wrap(True)
        name.set_tooltip_text("Sélectionner cette identité et ouvrir sa bibliothèque")
        name.connect("clicked", lambda _b, iid=card["identity_id"]: (
            window.open_identity_library(iid) if is_current() else None
        ))
        add_css(name, "flat", "book-title"); head.append(name)
        sync = card.get("sync") or {}
        # A missing run is not evidence that this profile has never synced.
        # It can mean the current startup has not refreshed its old history.
        sync_label = (window._sync_status_label(sync.get("status"))
                      if sync else "Non actualisée")
        badge = Gtk.Label(label=sync_label); add_css(badge, "badge"); head.append(badge)
        box.append(head)
        stats=card.get('statistics') or {}
        if stats:
            local = _dashboard_count(stats, "local_books")
            loans = _dashboard_count(stats, "known_loans")
            native_purchases = "observed_purchase_sources" in stats
            owned = _dashboard_count(stats, "observed_purchase_sources" if native_purchases else "remote_owned_rights")
            loan_label = (
                "aucune source de prêt configurée"
                if _dashboard_has_no_loan_source(card, stats)
                else f"{loans} prêts de bibliothèque connus"
            )
            count=Gtk.Label(label=f"{local} livres locaux · {loan_label}",xalign=0)
            count.set_wrap(True);box.append(count)
            # A distant store entitlement is neither a library loan nor
            # evidence of a downloaded EPUB. Never add these three counts.
            rights=Gtk.Label(
                label=(f"{owned} sources d’achat observées · fichier local non présumé"
                       if native_purchases else
                       f"{owned} droits d’achat distants · fichier local non présumé"),
                xalign=0,
            )
            rights.set_wrap(True);box.append(rights)
            actions=stats.get('actions') or {}
            if actions:
                ok=sum(int(actions.get(key,0) or 0) for key in ('acquisitions_succeeded','imports_succeeded','synchronizations_succeeded','transformations_succeeded','transfers_succeeded'))
                failed=sum(int(actions.get(key,0) or 0) for key in ('acquisitions_failed','imports_failed','synchronizations_failed','transformations_failed','transfers_failed'))
                action_label=Gtk.Label(label=f"Actions (30 j) : {ok} réussies · {failed} échouées",xalign=0)
                action_label.set_wrap(True); add_css(action_label, 'caption', 'dim-label'); box.append(action_label)
        # Native fallback for a disabled/uninstalled Home plugin. Use the
        # SAME public identity broker and presentation projection, with a
        # pinned profile ID. Never ask a provider for loan inventory on render.
        if capacity_panel is None and card.get("selected") is True:
            from ..brokers import IdentityBrokerImpl
            if selected_id is None:
                availability = ()
            else:
                try:
                    availability = IdentityBrokerImpl(
                        window.service,
                    ).digital_loan_availability(selected_id)
                except Exception:
                    availability = ()
            head = Gtk.Label(
                label="Prêts numériques — disponibles", xalign=0,
            )
            add_css(head, "heading")
            box.append(head)
            for sentence in digital_loan_availability_lines(
                availability, identity_id=card["identity_id"],
            ):
                detail = Gtk.Label(label=sentence, xalign=0)
                detail.set_wrap(True)
                add_css(detail, "caption")
                box.append(detail)
        providers = ", ".join(
            _dashboard_source_label(source) + (
                "" if source.get("connected") is True
                else " (recherche indisponible)"
                if source.get("public_catalogue") is True
                else " (à connecter)"
            )
            for source in card.get("sources", [])
            if type(source) is dict
        ) or "Aucune source connectée"
        source_label = Gtk.Label(label=f"Sources : {providers}", xalign=0); source_label.set_wrap(True); box.append(source_label)
        profile = "Lié" if card.get("adept_profile_id") else "À configurer"
        box.append(Gtk.Label(label=f"Profil Adobe : {profile}", xalign=0))
        deep_last_at = card.get("deep_last_at")
        if deep_last_at:
            try:
                deep_label = datetime.fromtimestamp(int(deep_last_at)).strftime("%d/%m/%Y %H:%M")
            except Exception:
                deep_label = str(deep_last_at)
            lab = Gtk.Label(label=f"Dernière vérification complète : {deep_label}", xalign=0); add_css(lab, "caption", "dim-label"); box.append(lab)
        if sync:
            sync_detail = sync.get("detail") or {}
            provisioning = sync_detail.get("adept_provisioning") or {}
            if provisioning.get("state"):
                box.append(Gtk.Label(label=f"Provisioning : {provisioning.get('state')}", xalign=0))
            details = f"Nouvelles acquisitions : {sync.get('new_acquisitions', 0)} · Actions : {sync.get('attention_required', 0)} · Erreurs : {sync.get('errors', 0)}"
            lab = Gtk.Label(label=details, xalign=0); lab.set_wrap(True); add_css(lab, "caption", "dim-label"); box.append(lab)
            if sync.get("errors") or sync.get("attention_required"):
                issues = Gtk.Button(label="Voir les erreurs et actions")
                issues.connect("clicked", lambda _b, c=card: (
                    window._show_sync_issues(c) if is_current() else None
                ))
                box.append(issues)
        box.set_size_request(300, -1)
        for capability in card.get("capabilities", []):
            label = Gtk.Label(label="✓ " + capability["label"], xalign=0); add_css(label, "caption")
            box.append(label)
        window.dashboard_cards.insert(box, -1)


