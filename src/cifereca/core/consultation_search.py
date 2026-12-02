"""#4325: aggregate already-indexed search, never a provider search or authority."""
from __future__ import annotations

from .search import KnownCatalogSearch
from .search_orchestration import _known_public_c_page
from .notice_c_known_projection import merge_public_notice_c_known_rows


def search_consultation_known(service, query, scope, *, field, members, viewer):
    """One local catalogue snapshot, per-owner canonical search, one public C.

    Return the viewer's original rows and independent foreign owner wrappers.
    Foreign rows cannot replace the viewer's exact local rights. An empty
    group has no member rows; the independent public catalogue remains public.
    """
    if (type(viewer) is not str or not viewer
            or type(members) is not frozenset
            or any(type(owner) is not str or not owner for owner in members)
            or len(str(query or "").strip()) < 2):
        return [], []
    roster = {
        identity.identity_id for identity in service.identities
        if type(getattr(identity, "identity_id", None)) is str
    }
    if viewer not in roster:
        return [], []
    members = members & roster
    page = _known_public_c_page(service, query, scope, field=field)
    buckets = {owner: [] for owner in members}
    # Unowned legacy catalogue rows are retained only in the viewer's
    # conventional read, not relabelled as another profile's observation.
    shared = []
    if members:
        for row in service.catalog_entries():
            if type(row) is not dict:
                continue
            owner = row.get("identity_id")
            if type(owner) is str and owner in buckets:
                buckets[owner].append(row)
            elif owner in (None, "") and viewer in members:
                shared.append(row)
    own, foreign = [], []
    for owner in sorted(members):
        catalog = buckets[owner] + (shared if owner == viewer else [])
        def entries(*, identity_id, scan):
            if identity_id != owner or scan is not False:
                return []
            return [
                row for row in service.library_entries(identity_id=owner, scan=False)
                if type(row) is dict and row.get("identity_id") == owner
            ]
        rows = KnownCatalogSearch(lambda: catalog, entries).search(
            query, identity_id=owner, scope=scope, field=field,
        )
        if page is not None:
            # Suppress only public mirrors proven to match this C page, using
            # the existing exact-source projection. Retain the C rows once.
            rows = merge_public_notice_c_known_rows(rows, page, identity_id=owner)
        if owner == viewer:
            own = rows
        else:
            foreign.extend(
                {"identity_id": owner, "entry": row} for row in rows
                if row.get("source") != "notice_c_public"
                and row.get("identity_id") == owner
            )
    if viewer not in members and page is not None:
        own = merge_public_notice_c_known_rows([], page, identity_id=viewer)
    return own, foreign
