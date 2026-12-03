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


def read_consultation_recent(service, *, identity_id, witness, limit=100):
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
            rows.append((occurrence, item))
    result = [item for key, item in rows if key not in duplicates]
    # Do not allow a crafted real placement to alias a foreign display key.
    from collections import Counter
    keys = Counter(item.get("_consultation_recent_key", item["placement_id"]) for item in result)
    result = [item for item in result
              if keys[item.get("_consultation_recent_key", item["placement_id"])] == 1]
    result.sort(key=_timestamp, reverse=True)
    return result[:limit]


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
    window.recent_page.detail.empty("Récupérations récentes", "Actualisez cette vue.")
    window._render_recent([])
    visible = getattr(getattr(window, "view_stack", None), "get_visible_child_name", None)
    if callable(visible) and visible() == "recent":
        window.refresh_recent()
