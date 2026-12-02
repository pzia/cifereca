"""#4325: recent acquisitions in a resolved local read scope."""
from __future__ import annotations

from .consultation_search import aggregate_scope
from .library_refresh import _recent_scope, _same_library_scope
from .library_global_projection import _foreign_descriptive_metadata


def read_consultation_recent(service, members, *, viewer, limit=100):
    """Merge independent exact owner placements, retaining one global limit.

    The canonical Recent worker verifies physical placements; this adapter
    never scans, obtains an entitlement, or changes the active profile.
    """
    if type(members) is not frozenset or type(viewer) is not str:
        return []
    roster = {x.identity_id for x in service.identities
              if type(getattr(x, "identity_id", None)) is str}
    if viewer not in roster:
        return []
    rows = []
    seen = set()
    duplicates = set()
    for owner in sorted(members & roster):
        for source in service.recent_acquisitions(identity_id=owner, limit=limit):
            if type(source) is not dict or source.get("identity_id") != owner:
                continue
            placement = source.get("placement_id")
            artifact = source.get("artifact_id")
            if any(type(x) is not str or not x or not x.isprintable()
                   for x in (placement, artifact)):
                continue
            coords = (owner, placement)
            if coords in seen:
                duplicates.add(coords)
                continue
            seen.add(coords)
            row = dict(source) if owner == viewer else {
                name: source[name] for name in (
                    "identity_id", "placement_id", "artifact_id", "title",
                    "author", "provider_id", "item_id", "media_format",
                    "acquired_at", "updated_at",
                ) if name in source
            }
            if owner != viewer:
                row["metadata"] = _foreign_descriptive_metadata(source.get("metadata"))
                row["thumbnail_url"] = None
            row["_consultation_recent_key"] = f"recent:{len(owner)}:{owner}:{len(placement)}:{placement}"
            row["_library_view_owner"] = owner
            row["local"] = True
            rows.append(row)
    rows = [r for r in rows if (r["identity_id"], r["placement_id"]) not in duplicates]
    def order(row):
        stamp = row.get("acquired_at")
        return (-(stamp if type(stamp) is int else 0), row["_consultation_recent_key"])
    return sorted(rows, key=order)[:limit]


def foreign_recent_current(window, item):
    scope = getattr(window, "_recent_loaded_scope", None)
    if not aggregate_scope(scope) or not _same_library_scope(scope, _recent_scope(window)):
        return False
    owner = item.get("identity_id")
    return (type(owner) is str and owner in scope[6]
            and item.get("_library_view_owner") == owner
            and type(item.get("_consultation_recent_key")) is str
            and window._recent_objects.get(item["_consultation_recent_key"]) is item
            and item.get("local") is True
            and all(type(item.get(k)) is str and item[k] for k in ("artifact_id", "placement_id")))
