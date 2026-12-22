"""Presentation-only labels for exact profile identifiers in consultation views."""
from __future__ import annotations


def consultation_profile_label(service, owner: object) -> str:
    """Use the selector's live Identity.label, never an action/display-key alias."""
    if type(owner) is not str or not owner:
        return "Profil indisponible"
    identities = getattr(service, "identities", ())
    if not isinstance(identities, (list, tuple)):
        return "Profil indisponible"
    matches = [identity for identity in identities
               if getattr(identity, "identity_id", None) == owner]
    if len(matches) != 1:
        return "Profil indisponible"
    label = getattr(matches[0], "label", None)
    if (type(label) is str and 0 < len(label) <= 160
            and label.strip() and label.isprintable()):
        return label
    return "Profil sans nom"
