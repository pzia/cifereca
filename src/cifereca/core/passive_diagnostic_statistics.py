"""Closed serialization of the existing passive UI statistics (#3201).

No GUI import or knowledge of a live window; the trusted CoreUI caller
supplies only its three admitted snapshots. Reject unexpected fields, labels,
non-finite numbers and non-numeric data rather than widening export scope.
"""
from __future__ import annotations

import json
import math


_COVER_KEYS = frozenset({
    "preview_created", "preview_hit", "preview_fallback", "requested",
    "cache_hit_valid", "cache_invalid", "download_ok", "download_failed",
    "n3_url_published_bytes", "decode_failed", "ui_applied", "ui_stale",
    "ui_failed", "ui_decode_count", "ui_decode_slow", "deduplicated",
    "cancelled_callbacks", "data_url_ok", "data_url_invalid", "queue",
    "inflight_urls", "workers", "ui_decode_avg_ms", "ui_decode_max_ms",
    "ui_decode_recent_count", "ui_decode_recent_p50_ms", "ui_decode_recent_p95_ms",
    "n3_epub_hit", "n3_epub_miss", "n3_epub_singleflight", "n3_epub_cooldown",
    "n3_epub_overflow", "n3_epub_failed",
} | {
    "n3_url_http_failure_" + bucket for bucket in
    ("401", "403", "404", "429", "other_4xx", "5xx", "other", "unknown")
} | {
    "n3_url_" + outcome + "_" + suffix
    for outcome in ("ok", "failed")
    for suffix in ("avg_ms", "max_ms", "recent_count", "recent_p50_ms", "recent_p95_ms")
} | {
    prefix + outcome + "_" + suffix
    for prefix, outcomes in (("preview_worker_", ("hit", "created", "fallback")),
                             ("n3_epub_", ("ok", "failed")))
    for outcome in outcomes
    for suffix in ("recent_count", "recent_p50_ms", "recent_p95_ms")
})
_HISTORY_KEYS = frozenset({
    "requested", "memory_hit", "matched", "ambiguous", "not_found",
    "no_cover", "error", "completed", "pending", "workers",
})
_UI_KEYS = frozenset({
    "render", "render_library", "render_recent", "startup.window_presented",
    "startup.plugins_activation", "startup.shell_interactive",
    "list.append", "list.append-fast", "list.replace", "other",
})
_GROUPS = ("cover_pipeline", "history_cover_search", "ui_performance")


def _number(value):
    return (type(value) in (int, float)
            and 0 <= value <= 2**63 - 1
            and math.isfinite(value))


def passive_statistics_bytes(snapshot):
    """Return exact numeric observations and explicit omissions, or None.

    Only closed producer vocabularies and the current fixed cache schema
    may enter the reviewed dossier. A malformed group is unavailable, not
    partially projected into a misleading set of counters.
    """
    if type(snapshot) is not dict or set(snapshot) != set(_GROUPS):
        return None
    groups = {}
    for name in _GROUPS:
        value = snapshot[name]
        if type(value) is not dict:
            continue
        if name == "cover_pipeline":
            if not set(value) <= _COVER_KEYS | {"cache_schema"}:
                continue
            if any(not (item == "v2" if key == "cache_schema" else _number(item))
                   for key, item in value.items()):
                continue
        elif name == "history_cover_search":
            if not set(value) <= _HISTORY_KEYS or not all(_number(v) for v in value.values()):
                continue
        else:
            if not set(value) <= _UI_KEYS or any(
                    type(row) is not dict
                    or set(row) != {"count", "p50_ms", "p95_ms", "max_ms"}
                    or not all(_number(v) for v in row.values())
                    for row in value.values()):
                continue
        groups[name] = value
    if not groups:
        return None
    data = json.dumps({
        "schema": "cifereca.passive-statistics/1",
        "scope": "current_process_and_existing_installation_media_observations",
        "coverage": "partial",
        "groups": groups,
        "unavailable": [name for name in _GROUPS if name not in groups],
    }, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2).encode("utf-8")
    return data if len(data) <= 64 * 1024 else None
