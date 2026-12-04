"""Core-owned mounting of the declarative ui.search.preferences/1 feature.

The package contributes a capability only. Core retains all personal values,
evidence, filter state and widgets; the plugin never receives search results.
"""
from contextlib import nullcontext
from dataclasses import dataclass

from ..plugin_api.search_preferences import SEARCH_PREFERENCES_CAPABILITY as CAPABILITY


@dataclass(eq=False)
class SearchPersonalizationContribution:
    button: object
    label: object
    manager: object
    strict: bool = False
    registry_generation: int | None = None


def contribution_enabled(manager):
    candidates = getattr(manager, "candidates", None)
    if not callable(candidates):
        return False
    # Resolve by the public capability, not a package/plugin brand or ID.
    # Ambiguous declarations do not select a winner implicitly.
    qualified = [item for item in candidates("meta.bundle")
                 if item.state == "ready" and item.enabled is True
                 and item.descriptor.entrypoint is None
                 and CAPABILITY in item.descriptor.capabilities]
    return len(qualified) == 1


def mount_personalization(window, page, Gtk):
    window._search_personalization_contribution = None
    window._search_personalization_witness = None
    manager = getattr(window, "plugin_manager", None)
    if not contribution_enabled(manager):
        return
    bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    button = Gtk.CheckButton(label="Préférences : filtre strict")
    button.set_tooltip_text("Masquer seulement sur demande les résultats sans correspondance attestée ; décocher pour tous les retrouver. La sélection est effacée pour ne pas relancer les disponibilités.")
    button.set_sensitive(False)
    label = Gtk.Label(label="Préférences : lancez une recherche", xalign=0)
    label.set_wrap(True)
    bar.append(button)
    bar.append(label)
    page.insert_child_after(bar, page.header_actions)
    contribution = SearchPersonalizationContribution(button, label, manager)
    window._search_personalization_contribution = contribution

    def toggle(_button):
        if not personalization_current(window, contribution):
            return
        apply_strict_toggle(window, contribution, button.get_active() is True)

    button.connect("toggled", toggle)


def apply_strict_toggle(window, contribution, strict):
    """Clear native selection before replacement; never reselect a notice.

    The legacy selection callback may request remote holdings even for a
    previously selected row. A preference toggle is not a detail request.
    The existing render pipeline still owns all action/cover receipts.
    """
    if not personalization_current(window, contribution):
        return
    page = window.search_page
    # Synchronous GTK notifications can still see the previous rows.
    # Guard before deselection; the projected rows retain their existing
    # cache-only policy for delayed materialization after this scope.
    loader = getattr(window, "covers", None)
    transition = getattr(loader, "cache_only_transition", None)
    with (transition() if callable(transition) else nullcontext()):
        page.selection.set_selected(0xFFFFFFFF)
        # Native selection notifications may synchronously invalidate this owner.
        if not personalization_current(window, contribution) or window.search_page is not page:
            return
        contribution.strict = strict is True
        window._render_search_results()
        if personalization_current(window, contribution) and window.search_page is page:
            window._sync_search_detail_after_results()


def reset_personalization(window, contribution):
    if getattr(window, "_search_personalization_contribution", None) is not contribution:
        return
    window._search_personalization_witness = None
    contribution._cache_only_receipt = None
    contribution.strict = False
    if contribution.button.get_active():
        contribution.button.set_active(False)
    contribution.button.set_sensitive(False)
    contribution.label.set_label("Préférences : lancez une recherche pour ce profil")


def begin_personalization(window):
    """Capture only at explicit admission, never by stamping a cached row."""
    contribution = getattr(window, "_search_personalization_contribution", None)
    if contribution is None:
        return None
    window._search_personalization_witness = None
    reset_personalization(window, contribution)
    from .library_refresh import _library_scope
    from ..core.consultation_scope import ConsultationKind
    witness = _library_scope(window)
    if (witness is None or witness[5] is None
            or witness[5].kind is not ConsultationKind.PROFILE
            or not contribution_enabled(contribution.manager)):
        return None
    contribution.registry_generation = getattr(contribution.manager, "registry_generation", None)
    return (witness, window._search_generation, contribution)


def admit_personalization(window, receipt):
    """The existing search delivery guard has already accepted this batch."""
    if receipt is None:
        return
    from .library_refresh import _library_scope, _same_library_scope
    witness, generation, contribution = receipt
    if (getattr(window, "_search_personalization_contribution", None) is contribution
            and generation == getattr(window, "_search_generation", None)
            and _same_library_scope(witness, _library_scope(window))
            and contribution.registry_generation == getattr(contribution.manager, "registry_generation", None)
            and contribution_enabled(contribution.manager)):
        window._search_personalization_witness = receipt


def personalization_current(window, contribution):
    if (getattr(window, "_closed", False)
            or getattr(window, "_search_personalization_contribution", None) is not contribution
            or getattr(window, "plugin_manager", None) is not contribution.manager
            or contribution.registry_generation != getattr(contribution.manager, "registry_generation", None)
            or not contribution_enabled(contribution.manager)):
        return False
    receipt = getattr(window, "_search_personalization_witness", None)
    if type(receipt) is not tuple or len(receipt) != 3:
        return False
    from .library_refresh import _library_scope, _same_library_scope
    witness, generation, token = receipt
    return (token is contribution and generation == getattr(window, "_search_generation", None)
            and _same_library_scope(witness, _library_scope(window)))
