"""#2311: presentation-only projection over admitted, already loaded editions.

No provider, storage, identity selection, or action authority belongs here.
The caller supplies the existing scope witness and normalized evidence rows.
It must retain the original inventory so disabling strict mode is reversible.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from ..identities.models import IdentityPreferences
from ..language import normalize_language_tag
from .attested_age_filter import attested_age_ranges
from .consultation_scope import ConsultationKind, ConsultationScope

EvidenceState = Literal["match", "incompatible", "unknown", "conflict", "inactive"]


@dataclass(frozen=True)
class SearchPreferenceEvidence:
    language: EvidenceState
    age: EvidenceState
    language_rank: int = 0
    original_bonus: int = 0


@dataclass(frozen=True)
class SearchPreferenceProjection:
    rows: tuple[dict[str, Any], ...]
    evidence: tuple[SearchPreferenceEvidence, ...]
    shown: int
    total: int


def _language_tags(raw: object) -> tuple[str, ...]:
    # The historic ranking accepts structured codes as well as strings.
    # Only the closed field vocabulary is eligible; do not stringify or
    # infer from arbitrary dict values, labels or supplier objects.
    values = raw if type(raw) in (tuple, list) else (raw,)
    if len(values) > 32:
        return ()
    out = []
    for value in values:
        if type(value) is dict:
            if len(value) > 16 or any(type(key) is not str for key in value):
                continue
            candidates = tuple(value[key] for key in ("code", "id", "value", "name") if key in value)
        else:
            candidates = (value,)
        for candidate in candidates:
            if type(candidate) is not str or len(candidate) > 64 or not candidate.isascii():
                continue
            tag = normalize_language_tag(candidate)
            if tag:
                primary = tag.split("-", 1)[0]
                # Undetermined, unspecified multiple languages and no
                # linguistic content cannot attest a preferred language.
                if primary not in ("und", "mul", "zxx", "mis") and primary not in out:
                    out.append(primary)
    return tuple(out)


def preference_evidence(row: dict[str, Any], prefs: IdentityPreferences) -> SearchPreferenceEvidence:
    """Use only the admitted edition's structured language and age fields."""
    meta = row.get("metadata")
    meta = meta if type(meta) is dict else {}
    languages = tuple(dict.fromkeys(
        code for key in ("language", "languages", "lang", "dc_language", "dc:language")
        for code in _language_tags(meta.get(key))
    ))
    wanted = _language_tags(prefs.reading_languages)
    rank = next((len(wanted) - i for i, code in enumerate(wanted) if code in languages), 0)
    language: EvidenceState = ("inactive" if not wanted else
                               "unknown" if not languages else
                               "match" if rank else "incompatible")
    originals = tuple(dict.fromkeys(
        code for key in ("original_language", "originalLanguage", "language_original")
        for code in _language_tags(meta.get(key))
    ))
    bonus = int(prefs.prefer_original_language is True and len(originals) == 1
                and originals[0] in languages)
    age: EvidenceState = "inactive"
    target = prefs.search_target_age
    if type(target) is int and 0 <= target < 18:
        ranges = attested_age_ranges(row)
        outcomes = {part.contains(target) for part in ranges}
        # Different bounds of the same kind are contradictory even when
        # this particular target lies in their overlap. Keep the existing
        # Notice C abstention semantics; never infer an intersection.
        by_kind = {}
        for part in ranges:
            by_kind.setdefault(part.age_kind, set()).add((part.age_min, part.age_max))
        conflict = len(outcomes) > 1 or any(len(bounds) > 1 for bounds in by_kind.values())
        age = ("unknown" if not outcomes else "conflict" if conflict
               else "match" if True in outcomes else "incompatible")
    return SearchPreferenceEvidence(language, age, rank, bonus)


def project_loaded_preferences(
    rows: tuple[dict[str, Any], ...], *,
    scope: ConsultationScope | None, identity_id: str | None,
    preferences: IdentityPreferences | None, enabled: bool,
    admitted_generation: object, current_generation: object,
    strict: bool = False,
) -> SearchPreferenceProjection:
    """Return original row references; stable order, no mutation or new query.

    The caller must pass the canonical live generation token, not just an
    identity string (A/B/A must not re-admit a stale token). No preference is
    applied in Ensemble or any group, even a one-member group.
    """
    if admitted_generation is None or admitted_generation is not current_generation:
        return SearchPreferenceProjection((), (), 0, len(rows))
    active = (enabled is True and type(scope) is ConsultationScope
              and scope.kind is ConsultationKind.PROFILE
              and type(identity_id) is str and bool(identity_id)
              and scope.key == identity_id
              and type(preferences) is IdentityPreferences)
    if not active:
        return SearchPreferenceProjection(rows, tuple(
            SearchPreferenceEvidence("inactive", "inactive") for _ in rows
        ), len(rows), len(rows))
    decorated = [(row, preference_evidence(row, preferences)) for row in rows]
    if strict is True:
        visible = [(row, evidence) for row, evidence in decorated
                   if evidence.language in ("inactive", "match")
                   and evidence.age in ("inactive", "match")]
    else:
        visible = decorated[:]
    visible.sort(key=lambda pair: (
        pair[1].language_rank, pair[1].original_bonus, pair[1].age == "match",
    ), reverse=True)
    # Evidence is aligned with the full original inventory, including excluded
    # rows, so coverage is distinguishable from incompatibility.
    return SearchPreferenceProjection(tuple(row for row, _ in visible),
                                      tuple(e for _, e in decorated),
                                      len(visible), len(rows))
