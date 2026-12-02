"""Published Search occurrences for explicit local copy preparation (#4325)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(eq=False)
class SearchBatchReceipt:
    scope: tuple
    generation: int
    query: tuple
    source: dict
    visible: dict = field(default_factory=dict)


def _query(window):
    state = window.search_controls.state()
    return state.text, state.field, state.scope


def retire_search_batch(window):
    window._consultation_search_batch_receipt = None
    button = getattr(window, "_consultation_search_batch_button", None)
    if button is not None:
        button.set_sensitive(False)


def publish_search_batch(window):
    from .consultation_search import aggregate_scope, consultation_search_current
    retire_search_batch(window)
    scope = getattr(window, "_search_consultation_witness", None)
    source = getattr(window, "_search_local_objects", None)
    if (getattr(window, "_search_mode", None) == "local"
            and aggregate_scope(scope) and consultation_search_current(window, scope)
            and type(source) is dict):
        window._consultation_search_batch_receipt = SearchBatchReceipt(
            scope, window._search_generation, _query(window), source,
        )


def current_search_batch(window, scope):
    from .library_refresh import _same_library_scope
    receipt = getattr(window, "_consultation_search_batch_receipt", None)
    if (type(receipt) is SearchBatchReceipt
            and getattr(window, "_search_mode", None) == "local"
            and getattr(window, "_search_generation", None) == receipt.generation
            and getattr(window, "_search_local_objects", None) is receipt.source
            and _same_library_scope(scope, receipt.scope)
            and _query(window) == receipt.query):
        return receipt
    return None


def render_search_batch(window, rows):
    from .consultation_search import capture_consultation_search
    receipt = current_search_batch(window, capture_consultation_search(window))
    button = getattr(window, "_consultation_search_batch_button", None)
    if receipt is None:
        if button is not None:
            button.set_sensitive(False)
        return
    from collections import Counter
    counts = Counter(getattr(row, "key", None) for row in rows)
    receipt.visible = {
        key: receipt.source[key] for key, count in counts.items()
        if type(key) is str and count == 1 and key in receipt.source
    }
    if button is not None:
        button.set_sensitive(any(
            type(row) is dict and row.get("_consultation_foreign") is True
            and row.get("local") is True and row.get("placement_id")
            for row in receipt.visible.values()
        ))
