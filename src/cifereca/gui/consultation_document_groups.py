"""#4325: visual documentary grouping, never merging business occurrences."""
from __future__ import annotations

from ..core.notice_c_local_origin_projection import valid_local_public_c_link


def documentary_group_key(row, *, owner):
    """Only exact Core OriginLink/Placement documentary proof, not a heuristic."""
    if type(row) is not dict or type(owner) is not str or row.get("identity_id") != owner:
        return None
    if row.get("_library_view_owner") not in (None, owner):
        return None
    if row.get("local") is not True:
        return None
    # Prefer the independent documentary receipt when supplied. A rejected
    # documentary packet must not fall through to a different cover proof.
    link = row.get("_public_canonical_document_link")
    if link is None:
        link = row.get("_public_canonical_cover_link")
    if not valid_local_public_c_link(
        link, identity_id=owner, artifact_id=row.get("artifact_id"),
        placement_id=row.get("placement_id"),
    ):
        return None
    return (link.document, link.epoch, tuple(sorted(link.source_refs)))


def group_occurrences(entries):
    """Keep distinct owner/placement rows, order exact cross-owner groups adjacently.

    Only label an admitted cohort containing at least two real owners.
    No representative row owns another member's actions, cover or metadata.
    Ordering and count are presentation-only. Never pass a proof packet into
    a foreign row: callers supply keys separately from their display copies.
    """
    from collections import defaultdict

    cohorts = defaultdict(list)
    for index, (row, document) in enumerate(entries):
        if document is not None:
            cohorts[document].append(index)
    groups = {
        key: tuple(indices) for key, indices in cohorts.items()
        if len(indices) > 1
    }
    result = []
    emitted = set()
    for index, (row, document) in enumerate(entries):
        if index in emitted:
            continue
        indices = groups.get(document, (index,))
        grouped = len(indices) > 1
        token = object() if grouped else None
        for position, i in enumerate(indices, start=1):
            item = entries[i][0]
            # Clear previous presentation annotation before recalculation.
            if grouped or "_consultation_document_group_size" in item or "_consultation_document_group_position" in item or "_consultation_document_group_token" in item:
                item = dict(item)
                item.pop("_consultation_document_group_size", None)
                item.pop("_consultation_document_group_position", None)
                item.pop("_consultation_document_group_token", None)
            if grouped:
                item["_consultation_document_group_token"] = token
                item["_consultation_document_group_size"] = len(indices)
                item["_consultation_document_group_position"] = position
            result.append(item)
            emitted.add(i)
    return result


def documentary_group_label(row):
    size = row.get("_consultation_document_group_size")
    position = row.get("_consultation_document_group_position")
    if type(size) is int and type(position) is int and 2 <= size <= 20000 and 1 <= position <= size:
        return f"Notice commune · occurrence {position}/{size}"
    return ""


def documentary_cards(rows):
    """Project filtered occurrences into cards, without assigning business authority.

    Tokens are snapshot-local opaque identities minted only after exact proof
    admission. Never infer a cohort from descriptive fields or group counts.
    Return tuples of original occurrences; no mutation or representative action.
    """
    cards = []
    cohorts = {}
    for row in rows:
        token = row.get("_consultation_document_group_token")
        if type(token) is not object:
            cards.append([row])
            continue
        if token not in cohorts:
            cohorts[token] = []
            cards.append(cohorts[token])
        cohorts[token].append(row)
    return tuple(tuple(card) for card in cards)
