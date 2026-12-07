"""Shared passive CoreUI statistics for Settings TXT and the agents dossier.

Only existing snapshot owners are read. No collection, provider access,
capture transition, GTK operation or additional cache is introduced.
"""
from __future__ import annotations


def passive_statistics(covers, history, monitor):
    """Read each existing producer once, preserving its exact values.

    Missing producers are represented by None, never invented zero counters.
    Each result is detached by its producer; callers own the resulting dict.
    """
    result = {}
    for key, owner, method in (
        ("cover_pipeline", covers, "stats"),
        ("history_cover_search", history, "stats"),
        ("ui_performance", monitor, "snapshot"),
    ):
        read = getattr(owner, method, None)
        try:
            value = read() if callable(read) else None
        except Exception:
            value = None
        result[key] = value if type(value) is dict else None
    return result
