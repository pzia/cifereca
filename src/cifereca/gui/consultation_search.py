"""Local Search scope witness and read-only cross-profile presentation."""
from __future__ import annotations

from ..core.consultation_scope import ConsultationKind
from ..core.consultation_search import search_consultation_known
from .library_refresh import _library_scope, _same_library_scope
from .library_global_projection import global_library_display_rows
from .consultation_document_groups import documentary_group_key, group_occurrences


def capture_consultation_search(window):
    if not hasattr(window, "_library_scope_generation"):
        return None
    return _library_scope(window)


def aggregate_scope(witness):
    return (
        witness is not None and witness[5] is not None
        and witness[5].kind in (ConsultationKind.ALL, ConsultationKind.GROUP)
    )


def consultation_search_current(window, witness):
    if witness is None:
        return True
    live = getattr(window, "consultation_search_scope", None)
    if live is None:
        live = capture_consultation_search(window)
    return _same_library_scope(witness, live)


def read_local_search(service, query, scope, *, field, identity_id, witness):
    if witness is not None and witness[5] is None:
        return []
    if not aggregate_scope(witness):
        return service.search_known_catalog(
            query, scope, field=field, identity_id=identity_id,
        )
    if witness[0] is not service or witness[2] != identity_id:
        return []
    own, foreign = search_consultation_known(
        service, query, scope, field=field, members=witness[6], viewer=identity_id,
    )
    keys = {row.get("key") for row in own}
    # Search has a support facet in addition to the Library fields. Only
    # retain the closed, already-attested support value, never arbitrary
    # metadata from a foreign source.
    support_by_owner_key = {
        (wrapper["identity_id"], wrapper["entry"].get("key")): wrapper["entry"].get("medium")
        for wrapper in foreign
        if type(wrapper["entry"].get("key")) is str
    }
    # Only the original Core occurrence may attest a documentary group.
    # Foreign UI copies intentionally do not retain the origin proof.
    documents = {
        (wrapper["identity_id"], wrapper["entry"].get("key")):
            documentary_group_key(wrapper["entry"], owner=wrapper["identity_id"])
        for wrapper in foreign if type(wrapper["entry"].get("key")) is str
    }
    rows = [(row, documentary_group_key(row, owner=identity_id)) for row in own]
    for row in global_library_display_rows(foreign, viewing_identity_id=identity_id):
        key = row["_library_ui_key"]
        if key in keys:
            continue
        keys.add(key)
        row["_consultation_source_key"] = row["key"]
        medium = support_by_owner_key.get((row["identity_id"], row["key"]))
        if type(medium) is str and medium in ("digital", "physical", "unknown"):
            row["medium"] = medium
        row["key"] = key
        row["_consultation_foreign"] = True
        # No implicit image/holdings I/O for a foreign owner.
        row["thumbnail_url"] = None
        rows.append((row, documents.get((row["identity_id"], row["_consultation_source_key"]))))
    return group_occurrences(rows)


def invalidate_consultation_search(window):
    """Retire loaded and queued local Search results without starting a query."""
    if getattr(window, "_search_mode", None) != "local":
        return
    if (getattr(window, "_online_pending_key", None) is not None
            and getattr(window, "_online_pending_generation", None)
                == getattr(window, "_search_generation", -1)):
        return
    window._search_generation += 1
    # Retire coalesced work as well as the visible snapshot. Its late
    # completion must not schedule an automatic read of the new scope.
    window._search_snapshot_pending = None
    window._search_snapshot_again = False
    window._search_consultation_witness = None
    from .consultation_search_batch import retire_search_batch
    retire_search_batch(window)
    window._loaded_search_context = None
    window._search_local_objects = {}
    cancel = getattr(window, "_cancel_cached_book_details", None)
    if callable(cancel):
        cancel()
    reset = getattr(window, "_reset_search_enter", None)
    if callable(reset):
        reset()
    populate = getattr(window, "_populate_local_search", None)
    if callable(populate):
        populate([])
    select = getattr(window, "_search_selected", None)
    if callable(select):
        select(None)
