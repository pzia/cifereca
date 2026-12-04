"""#2311: local/remote shared presentation adapter; no provider or action authority.

Inactive until the host supplies a qualified contribution and a current
canonical search witness. Never change the underlying inventory, source keys,
document references, action callbacks, or result ownership.
"""
from __future__ import annotations

from ..core.search_personalization import project_loaded_preferences
from ..core.consultation_scope import ConsultationKind
from ..identities.models import IdentityPreferences


def personalize_visible_rows(window, rows, objects):
    # No plugin runtime or control has been mounted yet: preserve all legacy
    # ordering, including the historic linguistic ranking, at zero evidence cost.
    contribution = getattr(window, "_search_personalization_contribution", None)
    if contribution is None:
        return rows
    from .library_refresh import _library_scope, _same_library_scope
    from .search_personalization_contribution import (
        SearchPersonalizationContribution, personalization_current, reset_personalization,
    )

    if type(contribution) is not SearchPersonalizationContribution:
        return rows
    if not personalization_current(window, contribution):
        reset_personalization(window, contribution)
        return rows
    identity = getattr(window.service, "current_identity", None)
    prefs = getattr(identity, "preferences", None)
    admitted = getattr(window, "_search_personalization_witness", None)
    if type(prefs) is not IdentityPreferences or type(admitted) is not tuple or len(admitted) != 3:
        return rows
    witness, generation, token = admitted
    current = _library_scope(window)
    if (not _same_library_scope(witness, current)
            or current[5] is None or current[5].kind is not ConsultationKind.PROFILE
            or generation != getattr(window, "_search_generation", None)
            or token is not contribution):
        return rows
    packets = []
    views = {}
    for view in rows:
        key = view.key
        original = objects.get(key)
        if type(original) is not dict:
            # Unknown evidence is still retained in preferred mode.
            packet = {}
        else:
            packet = dict(original)
            if original.get("source") == "notice_c_public":
                # Never borrow an age from an alternate edition's C metadata.
                from .search_known_public_c_age import primary_known_public_c_ages
                packet["youth_age_ranges"] = primary_known_public_c_ages(original)
        packets.append(packet)
        views[id(packet)] = view
    projected = project_loaded_preferences(
        tuple(packets), scope=current[5], identity_id=current[2],
        preferences=prefs, enabled=True, admitted_generation=token,
        current_generation=contribution, strict=contribution.strict,
    )
    age_known = sum(e.age in ("match", "incompatible") for e in projected.evidence)
    age_conflicts = sum(e.age == "conflict" for e in projected.evidence)
    language_known = sum(e.language in ("match", "incompatible") for e in projected.evidence)
    caption = f"{projected.shown}/{projected.total} résultats · langues attestées {language_known}/{projected.total}"
    if prefs.search_target_age is not None:
        caption += f" · âges attestés {age_known}/{projected.total} · conflits {age_conflicts}"
    if contribution.strict:
        caption += " · filtre strict actif"
    contribution.label.set_label(caption)
    contribution.button.set_sensitive(True)
    return [views[id(packet)] for packet in projected.rows]
