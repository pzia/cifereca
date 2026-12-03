"""Configured source summary for a consultation scope, not sync authority."""
from __future__ import annotations

from collections import Counter
from re import fullmatch
from .library_refresh import _library_scope


def configured_source_counts(configured, *, members):
    """Count configured connections per real owner and provider, never expose secrets."""
    if type(configured) not in (list, tuple) or len(configured) > 512:
        return None
    counts = Counter()
    for entry in configured:
        if type(entry) is not dict:
            continue
        owner, provider = entry.get("identity_id"), entry.get("provider")
        if (type(owner) is str and owner in members and type(provider) is str
                and fullmatch(r"[a-z][a-z0-9._-]{0,63}", provider)):
            counts[(owner, provider)] += 1
    return tuple((owner, provider, count) for (owner, provider), count in sorted(counts.items()))


def _profile_actions(window, label, counts):
    # Rebuild a small explicit navigation area. No credential identifiers
    # or callbacks from the source configurations enter these buttons.
    parent = getattr(label, "get_parent", lambda: None)()
    if parent is None:
        return
    from gi.repository import Gtk
    from .consultation_profile_navigation import profile_navigation
    previous = getattr(window, "_consultation_source_actions", None)
    if previous is not None and previous.get_parent() is parent:
        parent.remove(previous)
    window._consultation_source_actions = None
    if not counts:
        return
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    for owner in sorted({owner for owner, _, _ in counts}):
        action = profile_navigation(window, owner, route="sync",
                                    current=lambda: getattr(window, "_consultation_source_actions", None) is box)
        if action is None:
            continue
        button = Gtk.Button(label=f"Synchronisation · ouvrir le profil {owner}")
        button.set_tooltip_text("Choisir ensuite une source réelle et confirmer l’action. Aucune synchronisation automatique.")
        child = button.get_child()
        if callable(getattr(child, "set_wrap", None)):
            child.set_wrap(True)
        button.connect("clicked", action)
        box.append(button)
    if box.get_first_child() is not None:
        window._consultation_source_actions = box
        parent.insert_child_after(box, label)


def update_consultation_sources(window):
    label = getattr(window, "_consultation_sources_summary", None)
    if label is None:
        return
    if getattr(window, "_library_all_profiles", False) is not True:
        label.set_visible(False)
        _profile_actions(window, label, None)
        return
    label.set_visible(True)
    scope = _library_scope(window)
    counts = None
    if scope is not None and scope[5] is not None:
        try:
            reader = window.service.config.provider_accounts
            counts = configured_source_counts(reader(), members=scope[6])
        except (AttributeError, ValueError, TypeError):
            pass
    if counts is None:
        summary = "Sources configurées : état non vérifié."
    elif counts:
        summary = "Sources configurées dans la consultation : " + " ; ".join(
            f"{owner} — {provider} : {count}" for owner, provider, count in counts
        ) + ". Connexions non vérifiées."
    else:
        summary = "Aucune source configurée dans cette consultation."
    label.set_label(summary + " Les commandes ci-dessous restent limitées au profil actif.")
    _profile_actions(window, label, counts)
