from __future__ import annotations

from collections import defaultdict
from typing import Any, Sequence

from recommendation_engine import (
    ProfileVector,
    CatalogNoticeVariant,
    RankedCandidate,
    _remember_notice,
    _candidate_features,
    _content_score_prevalidated,
    _jaccard,
    _rrf_scores,
    _text,
    author_values,
    build_profile,
    candidate_key,
    content_score,
    get_field,
    metadata,
    is_already_present,
    normalize,
    series_values,
    subject_values,
)


class _ProfileCacheIdentity:
    """Keep the exact ranking profile alive while its cached scores exist.

    An object-id integer alone may be recycled when the caller reuses a
    cache across A -> B -> A or after explicit feedback changes.
    """

    __slots__ = ("profile",)

    def __init__(self, profile: ProfileVector) -> None:
        self.profile = profile

    def __hash__(self) -> int:
        return id(self.profile)

    def __eq__(self, other: object) -> bool:
        return (
            type(other) is _ProfileCacheIdentity
            and self.profile is other.profile
        )


def _score_signature(item: Any) -> tuple[Any, ...]:
    """Stable signature of every field consumed by content_score()."""
    md = metadata(item)
    return (
        tuple(sorted(normalize(value) for value in author_values(item) if normalize(value))),
        tuple(sorted(normalize(value) for value in subject_values(item) if normalize(value))),
        tuple(sorted(normalize(value) for value in series_values(item) if normalize(value))),
        normalize(get_field(item, "title", "")),
        normalize(get_field(item, "description", "") or md.get("description")),
        bool(_text(get_field(item, "author", ""))),
        bool(_text(get_field(item, "description", ""))),
        bool(_text(get_field(item, "published_at", ""))),
        bool(_text(get_field(item, "format", ""))),
    )


def _representative_source_key(item: Any) -> tuple[Any, ...]:
    """Deterministic *display* representative for one bibliographic edition.

    Candidate deduplication already uses a checksum-valid ISBN or scoped
    documentary key. Equal content scores should prefer an exact provider
    notice over an unscoped one, then pick an order-independent source.
    This never grants an entitlement, download, borrow or source consent.
    """
    fields = (
        "source_provider", "source_credential", "record_id",
        "docbase", "source_collection",
    )
    coords = tuple(
        value if type(value) is str and 0 < len(value) <= 1024
        and value.isprintable() else ""
        for name in fields
        for value in (get_field(item, name),)
    )
    return (not all(coords[:4]), *coords)


def score_candidate_cached(
    profile: ProfileVector,
    item: Any,
    cache: dict[tuple[Any, ...], tuple[float, tuple[str, ...]]],
    *,
    known_absent: bool = False,
) -> tuple[float, tuple[str, ...]]:
    # The signature below describes *content*, not ISBN/edition identity
    # or source-scope presence. A cached unowned notice with identical content
    # must never override an exact ownership check on another edition.
    # "known_absent" is only granted by the caller's prior possession check.
    if known_absent is not True and is_already_present(profile, item):
        return 0.0, ()

    # Scores and rationales are functions of the *profile* as well as the
    # candidate. "known_absent" also changes the ownership exclusion rule.
    # Keep these dimensions in the key even if a caller reuses a dict.
    signature = (
        _ProfileCacheIdentity(profile), known_absent is True,
        *_score_signature(item),
    )
    cached = cache.get(signature)
    if cached is not None:
        return cached
    # The guarded path has already performed its exact ownership check,
    # so a second check through content_score() is unnecessary.
    scored = _content_score_prevalidated(profile, item)
    cache[signature] = scored
    return scored


def _feature_similarity(
    left: tuple[set[str], set[str], set[str], set[str]],
    right: tuple[set[str], set[str], set[str], set[str]],
) -> float:
    la, ls, lt, lser = left
    ra, rs, rt, rser = right
    return min(
        1.0,
        0.45 * _jaccard(la, ra)
        + 0.25 * _jaccard(ls, rs)
        + 0.20 * _jaccard(lt, rt)
        + 0.10 * _jaccard(lser, rser),
    )


def _mmr_fast(order: Sequence[RankedCandidate], exploration: int, limit: int) -> list[RankedCandidate]:
    """Bound CPU/GIL use while preserving MMR semantics on the useful head."""
    limit = max(1, int(limit))
    if exploration <= 0 or len(order) <= 2:
        return list(order[:limit])

    # Only plausible head candidates are diversified. This prevents the MMR tail
    # from monopolising the Python GIL when federated catalogs return many rows.
    pool_size = min(len(order), max(limit * 4, limit + 80))
    remaining = list(order[:pool_size])
    features = {id(row): _candidate_features(row.item) for row in remaining}
    max_similarity = {id(row): 0.0 for row in remaining}
    selected: list[RankedCandidate] = []
    penalty = min(0.60, max(0.0, exploration / 100.0 * 0.60))

    while remaining and len(selected) < limit:
        if not selected:
            chosen = remaining.pop(0)
        else:
            best_i = max(
                range(len(remaining)),
                key=lambda index: (
                    remaining[index].score / 100.0
                    - penalty * max_similarity[id(remaining[index])]
                ),
            )
            chosen = remaining.pop(best_i)
        selected.append(chosen)

        chosen_features = features[id(chosen)]
        for candidate in remaining:
            key = id(candidate)
            similarity = _feature_similarity(features[key], chosen_features)
            if similarity > max_similarity[key]:
                max_similarity[key] = similarity
    return selected


def rank_candidates_prepared(
    profile: ProfileVector,
    batches: Sequence[Sequence[Any]],
    *,
    limit: int = 120,
    exploration: int = 25,
    score_cache: dict[tuple[Any, ...], tuple[float, tuple[str, ...]]] | None = None,
    exclude_owned: bool = True,
    group_key=None,
) -> list[RankedCandidate]:
    """Rank against a profile built once, with cached content scores and fast MMR."""
    # Do not let an excluded original contribute a hit to an attested group.
    # Preserve the legacy RRF policy for unattested rows.
    if group_key is not None and exclude_owned:
        rrf_batches = [
            [item for item in batch
             if group_key(item) is None or not is_already_present(profile, item)]
            for batch in batches
        ]
    else:
        rrf_batches = batches
    rrf, query_hits = _rrf_scores(rrf_batches, group_key=group_key)
    merged: dict[str, tuple[Any, float, tuple[str, ...]]] = {}
    sources_by_key: defaultdict[str, list[str]] = defaultdict(list)
    notices_by_key: defaultdict[str, dict[tuple[str, ...], CatalogNoticeVariant]] = defaultdict(dict)
    score_cache = score_cache if score_cache is not None else {}

    for batch in batches:
        for item in batch:
            if exclude_owned and is_already_present(profile, item):
                continue
            group = group_key(item) if group_key is not None else None
            key = group or candidate_key(item)
            _remember_notice(notices_by_key[key], item, exact_group=group is not None)
            source = _text(get_field(item, "source_provider", ""))
            if source and source not in sources_by_key[key]:
                sources_by_key[key].append(source)
            cscore, reasons = score_candidate_cached(
                profile, item, score_cache, known_absent=True
            )
            previous = merged.get(key)
            if (previous is None or cscore > previous[1]
                    or (cscore == previous[1]
                        and _representative_source_key(item)
                        < _representative_source_key(previous[0]))):
                # Do not let catalogue scheduling select the representative
                # when identical ISBNs yield an identical content score.
                # All exact original variants remain in notices_by_key.
                merged[key] = (item, cscore, reasons)

    ranked: list[RankedCandidate] = []
    for key, (item, cscore, reasons) in merged.items():
        rscore = rrf.get(key, 0.0)
        hits = query_hits.get(key, 0)
        if cscore <= 0.0 and hits < 2:
            continue
        final = 0.72 * cscore + 0.28 * rscore
        reason_list = list(reasons)
        if hits >= 2 and len(reason_list) < 3:
            reason_list.append(f"retrouvé par {hits} signaux du profil")
        if not reason_list:
            reason_list.append("plusieurs signaux concordants")
        ranked.append(
            RankedCandidate(
                item=item,
                score=max(1, min(100, int(round(final)))),
                reasons=tuple(reason_list[:3]),
                sources=tuple(sources_by_key.get(key, ())),
                query_hits=hits,
                notices=tuple(notices_by_key[key].values()),
                group_key=key if key.startswith("c-group:") else "",
            )
        )

    ranked.sort(
        key=lambda row: (
            -row.score,
            normalize(get_field(row.item, "title", "")),
            normalize(get_field(row.item, "author", "")),
            # Equal relevance and display labels are not a reason to inherit
            # provider-arrival order. Two distinct attested ISBN editions or
            # source-scoped records must have a stable, documentary tiebreak.
            # candidate_key is descriptive only, never lending permission.
            row.group_key or candidate_key(row.item),
        )
    )
    return _mmr_fast(
        ranked,
        exploration=max(0, min(100, int(exploration))),
        limit=max(1, int(limit)),
    )


def rank_candidates_fast(
    books: Sequence[Any],
    batches: Sequence[Sequence[Any]],
    *,
    limit: int = 120,
    exploration: int = 25,
) -> list[RankedCandidate]:
    return rank_candidates_prepared(
        build_profile(books), batches, limit=limit, exploration=exploration
    )
