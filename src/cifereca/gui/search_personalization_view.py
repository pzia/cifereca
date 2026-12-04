"""#2311: local/remote shared presentation adapter; no provider or action authority.

Inactive until the host supplies a qualified contribution and a current
canonical search witness. Never change the underlying inventory, source keys,
document references, action callbacks, or result ownership.
"""
from __future__ import annotations

from ..core.search_personalization import project_loaded_preferences
from ..core.consultation_scope import ConsultationKind
from ..identities.models import IdentityPreferences


def primary_c_preference_packet(original, identity_id):
    """Only sealed, exact-source C facts whose mirrors remain identical.

    Deliberately keep contradictory source age ranges for the classifier,
    not as eligible filter ranges. No alternative source facts are merged.
    """
    from ..core.notice_c_known_projection import known_public_primary_facts
    from ..core.public_search_projection import (
        PublicLanguageObservation, declared_public_language_observation,
    )
    from .search_known_public_c_age import _qualified_primary_age, _same_native
    packet = {"metadata": {}}
    if (type(original.get("identity_id")) is not str
            or original["identity_id"] != identity_id):
        return packet
    hit = known_public_primary_facts(original)
    if hit is None:
        return packet
    packet.update(provider_id=hit.provider_id, item_id=hit.record_id)
    meta = original["metadata"]
    evidence = meta.get("bibliography_evidence")
    if type(evidence) is not dict:
        return packet
    language = hit.language_observation
    if type(language) is PublicLanguageObservation:
        declared = declared_public_language_observation(
            meta, provider_id=hit.provider_id, scenario=language.scope,
        )
        if declared is not None and _same_native(declared.wire(), language.wire()):
            packet["metadata"]["languages"] = list(declared.languages)
            packet["_preference_language_source"] = declared.source_field
    age = _qualified_primary_age(hit.age_observation, hit)
    if (age is not None and _same_native(evidence.get("youth_age"), age.wire())
            and _same_native(meta.get("youth_age_ranges", []), age.filter_ranges())):
        # Keep bounds and kinds from the validated observation, including
        # disagreements, for the preference classifier only.
        packet["youth_age_ranges"] = age.wire()["ranges"]
        packet["_preference_age_source"] = age.source_field
        packet["_preference_age_revision"] = age.source_revision
    return packet


def remote_preference_packet(original, item):
    """Reuse the Core same-call age witness, which asdict() cannot carry.

    Preserve legacy exact-row structured evidence for private/local mirrors.
    Public same-call ages must not fall back to a loose or copied claim.
    """
    from ..models import SearchResult
    from ..core.notice_c_public_age import verified_same_call_public_age
    from ..core.public_search_projection import declared_public_language_observation
    if type(item) is not SearchResult:
        return {}
    if (original.get("provider_id") != item.source_provider
            or original.get("item_id") != item.record_id):
        return {}
    packet = dict(original)
    # These presentation-only keys are issued here, not accepted from a
    # supplier's serialized result.
    for field in ("_preference_language_source", "_preference_age_source",
                  "_preference_age_revision"):
        packet.pop(field, None)
    if item.source_credential == "__public__" and item.source_collection == "public_catalog":
        language = declared_public_language_observation(
            item.metadata, provider_id=item.source_provider, scenario=item.scenario,
        )
        if language is not None:
            packet["_preference_language_source"] = language.source_field
        # The public DTO's serialized mirror deliberately omits native age.
        # Only the actual admitted object can supply the missing observation.
        age = verified_same_call_public_age(item)
        if age is not None:
            packet["youth_age_ranges"] = age.wire()["ranges"]
            packet["_preference_age_source"] = age.source_field
            packet["_preference_age_revision"] = age.source_revision
        elif (item.metadata or {}).get("search_provenance") != "known_catalog_stale":
            packet["youth_age_ranges"] = ()
    return packet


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
            if original.get("source") == "notice_c_public":
                packet = primary_c_preference_packet(original, current[2])
            elif original.get("state") == "remote_catalog" and hasattr(view, "_canonical_search_source"):
                source = view._canonical_search_source
                admitted_sources = getattr(window, "search_objects", None)
                packet = (
                    remote_preference_packet(original, source)
                    if type(admitted_sources) is dict and admitted_sources.get(key) is source
                    else {}
                )
            else:
                packet = dict(original)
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
    language_unknown = sum(e.language == "unknown" for e in projected.evidence)
    language_incompatible = sum(e.language == "incompatible" for e in projected.evidence)
    age_unknown = sum(e.age == "unknown" for e in projected.evidence)
    age_incompatible = sum(e.age == "incompatible" for e in projected.evidence)
    # Counts are source occurrences before documentary card grouping.
    # The existing page count continues to describe visible cards.
    caption = (
        f"{projected.shown}/{projected.total} occurrences · langues attestées "
        f"{language_known}/{projected.total} (inconnues {language_unknown}, "
        f"incompatibles {language_incompatible})"
    )
    if prefs.search_target_age is not None:
        caption += (
            f" · âges attestés {age_known}/{projected.total} "
            f"(inconnus {age_unknown}, incompatibles {age_incompatible}, conflits {age_conflicts})"
        )
    if contribution.strict:
        caption += " · filtre strict actif"
    contribution.label.set_label(caption)
    contribution.label.set_tooltip_text("Couverture du lot chargé avant regroupement des cartes. Les preuves proviennent de chaque notice exacte ; aucune preuve des autres éditions n’est transférée. Les détails conservent les sources existantes.")
    # Do not offer a first strict activation if the loaded cohort carries
    # no usable evidence. Keep an already-active toggle reversible even
    # when a later facet change or progressive batch produces zero matches.
    contribution.button.set_sensitive(
        contribution.strict or language_known > 0 or age_known > 0
    )
    # Once the user toggles strict on, both this filtered cohort and the
    # reversal retain the same cache-only policy until a new admitted search.
    # Row-local policy survives delayed GTK materialization (unlike a global
    # flag around a synchronous render) and never affects another view.
    if contribution.strict:
        contribution._cache_only_receipt = admitted
    cache_only = getattr(contribution, "_cache_only_receipt", None) is admitted
    for packet, evidence in zip(packets, projected.evidence):
        view = views[id(packet)]
        view._search_preferences_cache_only = cache_only
        if hasattr(view, "meta"):
            base = getattr(view, "_search_preferences_base_meta", view.meta)
            view._search_preferences_base_meta = base
            view.meta = " · ".join(part for part in (
                base, preference_provenance(packet, evidence),
            ) if part)
    return [views[id(packet)] for packet in projected.rows]


def preference_provenance(packet, evidence):
    """Bounded, plain-text description of the same edition's evidence."""
    from ..core.attested_age_filter import attested_age_ranges
    from ..core.search_personalization import _language_tags
    from ..core.public_search_projection import _public_bibliographic_text
    import re
    states = {"match": "compatible", "incompatible": "incompatible",
              "unknown": "inconnu", "conflict": "contradictoire"}
    kinds = {"publisher": "éditeur", "interest": "intérêt",
             "reading": "lecture", "recommended": "recommandé"}
    def coordinate(value):
        return value if (type(value) is str and len(value) <= 160
                         and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value)
                         and ".." not in value) else ""
    parts = []
    meta = packet.get("metadata")
    meta = meta if type(meta) is dict else {}
    if evidence.language in states:
        tags = tuple(dict.fromkeys(code for key in
            ("language", "languages", "lang", "dc_language", "dc:language")
            for code in _language_tags(meta.get(key))))
        source = coordinate(packet.get("_preference_language_source"))
        parts.append("Langue " + states[evidence.language] +
                     ((" : " + ", ".join(tags[:8])) if tags else "") +
                     ((" (" + source + ")") if source else ""))
    if evidence.age in states:
        ranges = attested_age_ranges(packet) if evidence.age != "unknown" else ()
        labels = []
        for value in ranges[:4]:
            if value.age_min is None:
                bounds = f"≤ {value.age_max}"
            elif value.age_max is None:
                bounds = f"≥ {value.age_min}"
            else:
                bounds = f"{value.age_min}–{value.age_max}"
            label = kinds[value.age_kind] + " " + bounds + " ans"
            # Retain the publisher's original wording, not an inferred
            # range. Reuse the public scalar policy before any GTK display.
            if _public_bibliographic_text(value.source_label, required=True, limit=120):
                label += " (« " + value.source_label + " »)"
            labels.append(label)
        if len(ranges) > 4:
            labels.append(f"+{len(ranges) - 4} tranches attestées")
        source = coordinate(packet.get("_preference_age_source"))
        revision = coordinate(packet.get("_preference_age_revision"))
        parts.append("Âge " + states[evidence.age] +
                     ((" : " + "; ".join(labels)) if labels else "") +
                     ((" (" + source + ")") if source else "") +
                     ((" rév. " + revision) if revision else ""))
    return " · ".join(parts)
