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


def update_consultation_sources(window):
    label = getattr(window, "_consultation_sources_summary", None)
    if label is None:
        return
    if getattr(window, "_library_all_profiles", False) is not True:
        label.set_visible(False)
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
        # Owner and provider are local display coordinates, never a
        # credential identifier, consent or a broker execution target.
        summary = "Sources configurées dans la consultation : " + " ; ".join(
            f"{owner} — {provider} : {count}" for owner, provider, count in counts
        ) + ". Connexions non vérifiées."
    else:
        summary = "Aucune source configurée dans cette consultation."
    label.set_label(summary + " Les commandes ci-dessous restent limitées au profil actif.")
