"""Reuse a *selected exact Core N2* Search cover for detail presentation.

The producer-specific SourceKey and all four live context epochs must match
the currently selected GTK row. This is an opt-in, read-only visual fallback:
neither a catalogue title/ISBN nor a stored image URL is a documentary join.

A previously attested holdings image can remain available when the next
provider detail omits its image or a list cell is recycled. The stored Core
decision expires/invalidate according to N2; no rights, Loan, SearchResult or
ItemDetail DTO is changed and no provider requests are made.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..models import ItemDetail, SearchResult
from .search_cover_bridge import SearchCoverBridge


def exact_search_occurrence(window: Any, item: SearchResult, key: str) -> str | None:
    """Classify a live occurrence by exclusive registry membership."""
    mode = getattr(window, "_search_mode", None)
    if (getattr(window, "_closed", False) or type(item) is not SearchResult
            or type(key) is not str or not key or mode not in ("global", "local")):
        return None
    known = getattr(window, "_search_local_objects", {})
    remote = getattr(window, "search_objects", {})
    if type(known) is not dict or type(remote) is not dict:
        return None
    if key in known and key in remote:
        return None
    if key in remote:
        return "remote" if mode == "global" and remote[key] is item else None
    if key not in known:
        return None
    raw = known[key]
    if (type(raw) is not dict or raw.get("key") != key
            or raw.get("_consultation_foreign") is True
            or raw.get("_exact_local_cover_evidence") is not None):
        return None
    identity_id = getattr(
        getattr(getattr(window, "service", None), "current_identity", None),
        "identity_id", None,
    )
    from ..core.known_catalog_provenance import known_catalog_search_result
    qualified = known_catalog_search_result(raw, identity_id=identity_id)
    if qualified is None or any(
        getattr(qualified, field) != getattr(item, field)
        for field in ("id", "source_provider", "source_credential", "record_id",
                      "docbase", "medium", "source_collection", "source_account_id",
                      "revision_id")
    ):
        return None
    return "known"


def known_search_list_cover(window: Any, raw: dict) -> str | None:
    """Project the same exact known cover in local and extended Search."""
    if raw.get("_exact_local_cover_evidence") is not None or raw.get("source") == "notice_c_public":
        return None
    cover = raw.get("thumbnail_url")
    bridge = getattr(window, "_search_cover_bridge", None)
    if not isinstance(bridge, SearchCoverBridge) or raw.get("_consultation_foreign") is True:
        return cover
    service = window.service
    identity_id = getattr(getattr(service, "current_identity", None), "identity_id", None)
    from ..core.known_catalog_provenance import known_catalog_search_result
    item = known_catalog_search_result(raw, identity_id=identity_id)
    if item is None or exact_search_occurrence(window, item, raw.get("key")) != "known":
        return cover
    resolved = bridge.selected_url(
        item, identity_id=identity_id,
        context=(
            getattr(window, "_identity_context_generation", None),
            getattr(window, "_search_generation", None),
            getattr(service, "_account_context_epoch", None),
            getattr(service, "_source_context_epoch", None),
        ),
    )
    return resolved if resolved is not None else cover


def attach_known_local_cover(window, row, item):
    """Preserve the exact Core local packet across both Search modes."""
    from cifereca.core.local_cover_evidence import VerifiedLocalCoverEvidence
    proof = item.get("_exact_local_cover_evidence")
    owner = getattr(
        getattr(window.service, "current_identity", None),
        "identity_id", None,
    )
    if (type(proof) is VerifiedLocalCoverEvidence
            and proof.scope.identity_id == owner
            and proof.scope.identity_id == item.get("identity_id")
            and proof.scope.source_key == item.get("key")
            and proof.scope.artifact_id == item.get("artifact_id")
            and proof.scope.placement_id == item.get("placement_id")):
        row._cover_local_evidence = proof
        row._cover_document_ref = proof.scope


def cached_exact_selected_search_cover(window: Any, item: SearchResult) -> str | None:
    """Only reuse a live *same-notice* N2 decision for a selected Search row."""
    if type(item) is not SearchResult:
        return None
    service = getattr(window, "service", None)
    identity_id = getattr(
        getattr(service, "current_identity", None), "identity_id", None,
    )
    bridge = getattr(window, "_search_cover_bridge", None)
    if (type(identity_id) is not str or not identity_id
            or type(bridge) is not SearchCoverBridge):
        return None

    page = getattr(window, "search_page", None)
    selection = getattr(page, "selection", None)
    row = selection.get_selected_item() if selection is not None else None
    key = getattr(row, "key", None)
    if type(key) is not str or not key:
        return None
    if exact_search_occurrence(window, item, key) is None:
        return None

    return bridge.selected_url(
        item, identity_id=identity_id,
        context=(
            getattr(window, "_identity_context_generation", None),
            getattr(window, "_search_generation", None),
            getattr(service, "_account_context_epoch", None),
            getattr(service, "_source_context_epoch", None),
        ),
    )


def visual_search_item(window: Any, item: SearchResult) -> SearchResult:
    """Presentation-only copy for the initial detail while holdings loads."""
    cover = cached_exact_selected_search_cover(window, item)
    if cover is None or item.thumbnail_url:
        return item
    return replace(item, thumbnail_url=cover)


def visual_search_detail(
    window: Any, item: SearchResult, detail: ItemDetail,
) -> ItemDetail:
    """Do not overwrite newer actual holdings evidence or the supplier DTO."""
    if type(item) is not SearchResult or type(detail) is not ItemDetail:
        return detail
    if (detail.thumbnail_url
            or detail.source_provider != item.source_provider
            or detail.source_credential != item.source_credential
            or detail.record_id != item.record_id
            or detail.docbase != item.docbase):
        return detail
    cover = cached_exact_selected_search_cover(window, item)
    if cover is None:
        return detail
    return replace(detail, thumbnail_url=cover)


__all__ = [
    "cached_exact_selected_search_cover",
    "visual_search_item", "visual_search_detail",
]
