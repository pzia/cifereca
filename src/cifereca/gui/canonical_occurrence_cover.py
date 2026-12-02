"""#8154: shared live-occurrence gateway for canonical local covers.

No I/O. The Library producer must publish the complete projection with
the epochs captured before its worker starts, not at consumer bind time.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core.local_cover_evidence import exact_canonical_local_cover, _row_facts
from ..models import HistoryItem, SearchResult
from .search_document_cover_bridge import _current
from .history_document_cover_bridge import _context


def projection_context(window):
    service = getattr(window, "service", None)
    identity = getattr(getattr(service, "current_identity", None),
                       "identity_id", None)
    epochs = (
        getattr(window, "_identity_context_generation", None),
        getattr(service, "_account_context_epoch", None),
        getattr(service, "_source_context_epoch", None),
    )
    if (getattr(window, "_closed", False)
            or type(identity) is not str or not identity
            or any(type(epoch) is not int or epoch < 0 for epoch in epochs)):
        return None
    return (identity, *epochs)


@dataclass(frozen=True, slots=True)
class CanonicalCoverProjection:
    context: tuple
    rows: tuple


def canonical_cover_for_occurrence(window, item, row_key=None):
    """Require the exact current occurrence and the current Library snapshot."""
    context = projection_context(window)
    projection = getattr(window, "_canonical_cover_projection", None)
    if (context is None or type(projection) is not CanonicalCoverProjection
            or projection.context != context or type(projection.rows) is not tuple):
        return None
    if type(item) is SearchResult:
        if _current(window, item, row_key) is None:
            return None
    elif type(item) is HistoryItem:
        if (_context(window, item) is None
                or item.identity_id != context[0]):
            return None
    else:
        return None
    # Physical/unknown media and anonymous catalogue credentials cannot
    # establish an exact private digital source association.
    if (item.medium != "digital"
            or item.source_credential in ("", "__public__", "legacy")
            or type(item.source_account_id) is not str):
        return None
    coordinates = (context[0], item.source_provider, item.source_credential,
                   item.source_account_id, item.record_id)
    return exact_canonical_local_cover(coordinates, projection.rows)


def private_documentary_rows(storage, rows, *, identity_id):
    """Worker-only enrichment of copies, never the displayed Library rows."""
    from ..core.notice_c_local_origin_projection import project_local_origin_public_c

    copies = tuple(dict(row) if type(row) is dict else row for row in rows)
    embedded = []
    for row in copies:
        if type(row) is not dict:
            continue
        row.pop("_public_canonical_document_link", None)
        facts = _row_facts(row, identity_id)
        if facts is not None and facts.embedded is not None:
            embedded.append(row)
    if storage is not None and embedded:
        project_local_origin_public_c(
            storage, embedded, identity_id=identity_id, documentary_only=True,
        )
    return copies


def canonical_cover_for_plugin(window, receipt):
    """Resolve a current opaque C binding inside CoreUI, never in the plugin."""
    from .plugin_public_c_guard import plugin_public_c_current
    from ..core.notice_c_local_origin_projection import valid_local_public_c_link

    context = projection_context(window)
    projection = getattr(window, "_canonical_cover_projection", None)
    if (context is None or type(projection) is not CanonicalCoverProjection
            or projection.context != context or type(projection.rows) is not tuple
            or len(projection.rows) > 10000
            or not plugin_public_c_current(receipt)
            or receipt.view._window is not window
            or receipt.identity_id != context[0]
            or receipt.binding is None
            or type(receipt.minimum_revision) is not int):
        return None
    selected = None
    for row in projection.rows:
        facts = _row_facts(row, context[0])
        if facts is None or facts.embedded is None:
            continue
        link = row.get("_public_canonical_document_link")
        if not valid_local_public_c_link(
            link, identity_id=context[0], artifact_id=facts.scope.artifact_id,
            placement_id=facts.scope.placement_id,
        ) or link.document != receipt.document:
            continue
        if link.epoch != receipt.minimum_revision or selected is not None:
            return None
        selected = facts
    return selected


def watch_canonical_cover(window, widget, callback):
    """Weak widget registry; only existing visible cover bindings are refreshed."""
    from weakref import WeakKeyDictionary
    registry = getattr(window, "_canonical_cover_widgets", None)
    if registry is None:
        registry = WeakKeyDictionary()
        window._canonical_cover_widgets = registry
    if widget not in registry:
        from weakref import ref
        window_ref = ref(window)
        def mapped(current):
            owner = window_ref()
            if owner is not None:
                refresh = getattr(owner, "_canonical_cover_widgets", {}).get(current)
                if refresh is not None:
                    refresh(current)
        widget.connect("map", mapped)
    registry[widget] = callback


def rebind_canonical_covers(window):
    for widget, callback in tuple(getattr(window, "_canonical_cover_widgets", {}).items()):
        if widget.get_mapped():
            callback(widget)
