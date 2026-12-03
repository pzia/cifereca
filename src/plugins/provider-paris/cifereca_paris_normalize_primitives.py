"""Shared pure text/date primitives for Paris response normalization."""
from __future__ import annotations
import html
import re
from datetime import datetime, timezone
from typing import Any

DATE_RE = re.compile(r"^/Date\((-?\d+)(?:[+-]\d{4})?\)/$")
TAG_RE = re.compile(r"<[^>]+>")
IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)


def microsoft_date_to_iso(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    m = DATE_RE.match(value)
    if not m:
        return None
    try:
        ms = int(m.group(1))
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()
    except Exception:
        return None


def strip_html(value: Any) -> str | None:
    if value is None:
        return None
    text = html.unescape(TAG_RE.sub(" ", str(value)))
    return re.sub(r"\s+", " ", text).strip() or None


def first_image_url(*values: Any) -> str | None:
    for value in values:
        if not value:
            continue
        m = IMG_RE.search(str(value))
        if m:
            return html.unescape(m.group(1))
    return None
