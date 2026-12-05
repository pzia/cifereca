"""Core-neutral search session selection by exact local account ownership.

A selected catalogue session is not acquisition permission. Preferences
only break ties among credentials attached to the CURRENT identity; they
must never promote a foreign account over a locally owned account.
"""
from __future__ import annotations

from collections.abc import Mapping
import logging

_LOG = logging.getLogger("cifereca")


def choose_search_sessions(service, sessions, identity, *,
                           preferred_credentials=None):
    """Select the manifest public singleton, otherwise the active owner.

    Callers have already filtered connected, policy-enabled sources. A
    configured account cannot stand in for the anonymous singleton, even
    when it belongs to the active reader. This is catalogue routing only.
    """
    active = getattr(identity, "identity_id", None)
    preferences = preferred_credentials if isinstance(
        preferred_credentials, Mapping,
    ) else {}
    chosen = {}
    ranks = {}
    singleton_modes = {}
    status_for = getattr(service, "_provider_plugin_status", None)
    for session in sessions:
        provider = session.provider_id
        if provider not in singleton_modes:
            status = status_for(provider) if callable(status_for) else None
            singleton_modes[provider] = (
                getattr(getattr(status, "descriptor", None), "instantiation", None)
                == "singleton_public"
            )
        if singleton_modes[provider]:
            if provider in chosen:
                continue
            if getattr(session, "credential_id", None) != "__public__":
                continue
            try:
                owner = service.storage.identity_for_connection(provider, "__public__")
            except (AttributeError, LookupError, TypeError, ValueError):
                continue
            if owner is not None:
                continue
            chosen[provider] = session
            _LOG.info("TRACE catalogue route provider_id=%s route=singleton_public", provider)
            continue
        # A full-rank local preferred session cannot be replaced by a foreign
        # session, nor by another ordinary local account on later iterations.
        if ranks.get(provider) == 3:
            continue
        credential = getattr(session, "credential_id", None)
        is_active = False
        if (type(active) is str and active
                and type(credential) is str and credential):
            try:
                owner = service.storage.identity_for_connection(
                    provider, credential,
                )
                is_active = owner == active
            except (AttributeError, LookupError, TypeError, ValueError):
                # Unknown owner is never a local owner or a preferred one.
                pass
        rank = 2 if is_active else 1
        if (is_active and type(provider) is str
                and type(credential) is str
                and type(preferences.get(provider)) is str
                and credential == preferences[provider]):
            rank = 3
        if rank > ranks.get(provider, 0):
            chosen[provider] = session
            ranks[provider] = rank
    for provider, singleton in singleton_modes.items():
        if singleton and provider not in chosen:
            _LOG.info("TRACE catalogue route provider_id=%s reason=public_singleton_unavailable", provider)
    return list(chosen.values())
