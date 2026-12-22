"""Read-only recent materializations across admitted real profiles (#4325)."""
from __future__ import annotations

from ..core.consultation_scope import ConsultationKind
from .library_global_projection import _foreign_descriptive_metadata
from .library_refresh import _recent_scope, _same_library_scope


def _aggregate(witness):
    return (witness is not None and witness[5] is not None
            and witness[5].kind in (ConsultationKind.ALL, ConsultationKind.GROUP))


def _identifier(value):
    return type(value) is str and 0 < len(value) <= 256 and value.isprintable()


def _timestamp(row):
    value = row.get("acquired_at")
    return value if type(value) in (int, float) else 0


def read_consultation_recent(service, *, identity_id, witness, limit=100,
                             cover_sources=None):
    if cover_sources is not None:
        cover_sources.clear()
    if witness is not None and witness[5] is None:
        return []
    if not _aggregate(witness):
        return service.recent_acquisitions(identity_id=identity_id)
    if witness[0] is not service or witness[2] != identity_id:
        return []
    roster = frozenset(
        profile.identity_id for profile in service.identities
        if _identifier(profile.identity_id)
    )
    if identity_id not in roster:
        return []
    rows = []
    pending_covers = {}
    seen = set()
    duplicates = set()
    for owner in sorted(witness[6] & roster):
        for raw in service.recent_acquisitions(identity_id=owner, limit=limit):
            if type(raw) is not dict or raw.get("identity_id") != owner:
                continue
            placement = raw.get("placement_id")
            if not _identifier(placement):
                continue
            occurrence = (owner, placement)
            if occurrence in seen:
                duplicates.add(occurrence)
                continue
            seen.add(occurrence)
            if owner == identity_id:
                item = dict(raw)
            else:
                # The shared bibliography is descriptive. Keep only the
                # exact coordinates needed by the independent copy admission.
                item = {key: raw.get(key) for key in (
                    "identity_id", "placement_id", "artifact_id", "title",
                    "author", "provider_id", "media_format", "acquired_at",
                )}
                item["metadata"] = _foreign_descriptive_metadata(raw.get("metadata"))
                item["_consultation_recent_foreign"] = True
                item["_consultation_recent_key"] = f"recent:{len(owner)}:{owner}:{placement}"
                item["local"] = True
                if cover_sources is not None:
                    source = _recent_cover_source(raw, owner=owner)
                    if source is not None:
                        pending_covers[id(item)] = source
            rows.append((occurrence, item))
    result = [item for key, item in rows if key not in duplicates]
    # Do not allow a crafted real placement to alias a foreign display key.
    from collections import Counter
    keys = Counter(item.get("_consultation_recent_key", item["placement_id"]) for item in result)
    result = [item for item in result
              if keys[item.get("_consultation_recent_key", item["placement_id"])] == 1]
    result.sort(key=_timestamp, reverse=True)
    result = result[:limit]
    if cover_sources is not None:
        cover_sources.update({
            item["_consultation_recent_key"]: (item, pending_covers[id(item)])
            for item in result if id(item) in pending_covers
        })
    return result


def _recent_cover_source(raw, *, owner):
    # The worker already read this exact owner's Core Recent row. Reuse
    # the profile-view packet checks, before discarding private fields.
    if (raw.get("identity_id") != owner
            or raw.get("_library_view_owner") not in (None, owner)):
        return None
    from .local_detail_cover import exact_recent_detail_cover
    from ..core.notice_c_local_origin_projection import valid_local_public_c_link
    from ..core.consultation_cover import recent_selected_cover
    if raw.get("_exact_local_cover_evidence") is not None:
        return exact_recent_detail_cover(raw, active_identity_id=owner)
    link = raw.get("_public_canonical_cover_link")
    if link is not None:
        return link if valid_local_public_c_link(
            link, identity_id=owner, artifact_id=raw.get("artifact_id"),
            placement_id=raw.get("placement_id"),
        ) else None
    return recent_selected_cover(raw, owner=owner)


def foreign_recent_current(window, item):
    loaded = getattr(window, "_recent_loaded_scope", None)
    if (item.get("_consultation_recent_foreign") is not True
            or not _aggregate(loaded)):
        return False
    return (item.get("identity_id") in loaded[6]
            and _same_library_scope(loaded, _recent_scope(window)))


def invalidate_consultation_recent(window):
    if not hasattr(window, "recent_page"):
        return
    window._recent_refresh_generation = getattr(window, "_recent_refresh_generation", 0) + 1
    window._recent_refresh_pending = False
    window._recent_refresh_dirty = False
    window._recent_pending_service = None
    window._recent_loaded_scope = None
    window._recent_loaded_generation = -1
    window._recent_entries_cache = []
    window._recent_objects = {}
    window._consultation_recent_cover_sources = None
    window.recent_page.detail.empty("Récupérations récentes", "Actualisez cette vue.")
    window._render_recent([])
    visible = getattr(getattr(window, "view_stack", None), "get_visible_child_name", None)
    if callable(visible) and visible() == "recent":
        window.refresh_recent()
