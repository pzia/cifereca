"""Cache-only multi-profile inventory observations, never action admission (#4325)."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json

from ..models import Account, HistoryItem, Loan
from .loan_display_cache import loan_display_rows
from .loan_source_identity import loan_source_key, unambiguous_loan_rows
from .source_context import source_context_epoch


@dataclass(frozen=True)
class InventoryObservation:
    key: str
    owner: str
    provider: str
    title: str
    author: str
    medium: str
    date: str
    returned: str = ""
    languages: frozenset[str] = frozenset()


def _text(value, limit=512):
    return value if type(value) is str and len(value) <= limit and value.isprintable() else ""


def _history_rows(service, owner):
    # v4 binds the exact account. A missing/malformed cache is unknown,
    # never permission to call refresh_history or reconnect a provider.
    from .library_projection import _history_cache_key
    accounts = tuple(service.accounts_for_identity(owner))
    seen = set()
    for account in accounts:
        if type(account) is not Account or account.identity_id != owner:
            continue
        coords = (owner, account.provider_id, account.credential_id, account.unique_id)
        if (any(type(x) is not str for x in coords)
                or not account.provider_id or not account.credential_id
                or coords in seen
                or sum(type(a) is Account and (
                    a.identity_id, a.provider_id, a.credential_id, a.unique_id,
                ) == coords for a in accounts) != 1):
            continue
        seen.add(coords)
        try:
            cached = service.storage.cache_get("account", _history_cache_key(account))
        except (ValueError, TypeError):
            continue
        if type(cached) is not list or len(cached) > 10000:
            continue
        rows = []
        for raw in cached:
            if type(raw) is not dict:
                break
            try:
                item = HistoryItem(**raw)
            except (TypeError, ValueError):
                break
            # Legacy rows without an explicit owner/account are excluded:
            # no reclassification of a historical DTO into another scope.
            if (type(item.id) is not str or not item.id
                    or type(item.identity_id) is not str or item.identity_id != owner
                    or type(item.source_provider) is not str or item.source_provider != account.provider_id
                    or type(item.source_credential) is not str or item.source_credential != account.credential_id
                    or type(item.source_account_id) is not str or item.source_account_id != account.unique_id
                    or type(item.medium) is not str or item.medium not in ("physical", "digital", "unknown")):
                break
            rows.append(item)
        else:
            yield from rows


def read_inventory_observations(service, *, members, viewer, kind, cover_sources=None):
    """Project only native, owner-qualified cache rows; retain independent keys."""
    if cover_sources is not None:
        cover_sources.clear()
    if (kind not in ("loans", "history") or type(members) is not frozenset
            or type(viewer) is not str or not viewer
            or any(type(owner) is not str or not owner for owner in members)):
        return ()
    roster = {p.identity_id for p in service.identities if type(p.identity_id) is str}
    if viewer not in roster:
        return ()
    epoch = source_context_epoch(service)
    observations = {}
    pending_covers = {}
    conflicts = set()
    for owner in sorted(members & roster):
        identity = service.identity_by_id(owner)
        if identity is None:
            continue
        if kind == "loans":
            rows = unambiguous_loan_rows(loan_display_rows(service, owner))
        else:
            rows = tuple(_history_rows(service, owner))
        if service.identity_by_id(owner) is not identity or source_context_epoch(service) != epoch:
            return ()
        owner_covers = {}
        if kind == "loans" and cover_sources is not None:
            from .consultation_cover import loan_consultation_sources
            owner_covers = loan_consultation_sources(service, rows, owner=owner, epoch=epoch)
        if service.identity_by_id(owner) is not identity or source_context_epoch(service) != epoch:
            return ()
        for row in rows:
            if row.identity_id != owner:
                continue
            if kind == "loans":
                key = "consultation:" + loan_source_key(row)
                date, returned = row.due_at, ""
                from ..language import normalize_language_tag
                raw = row.raw if type(row.raw) is dict else {}
                meta = raw.get("_cifereca", raw)
                values = meta.get("languages") or meta.get("language") or () if type(meta) is dict else ()
                values = values if type(values) in (list, tuple) else (values,)
                languages = frozenset(tag for value in values if type(value) is str
                                      if (tag := normalize_language_tag(value)))
            else:
                coords = (owner, row.source_provider, row.source_credential,
                          row.source_account_id, row.id, row.record_id, row.medium)
                key = "consultation:history:" + sha256(json.dumps(coords, ensure_ascii=True).encode()).hexdigest()
                date, returned = row.borrowed_at, row.returned_at
                languages = frozenset()
            view = InventoryObservation(
                key, owner, _text(row.source_provider), _text(row.title) or "Sans titre",
                _text(row.author), _text(row.medium), _text(date), _text(returned), languages,
            )
            # No raw DTO/credentials, URLs, paths or renewal/download flags.
            if key in observations:
                conflicts.add(key)
            observations[key] = view
            if kind == "loans" and (source := owner_covers.get(loan_source_key(row))) is not None:
                pending_covers[key] = (view, source)
            if len(observations) > 20000:
                # A truncated cohort cannot prove key uniqueness.
                return ()
    if source_context_epoch(service) != epoch:
        return ()
    if cover_sources is not None:
        cover_sources.update({
            key: pair for key, pair in pending_covers.items()
            if key not in conflicts and observations.get(key) is pair[0]
        })
    return tuple(value for key, value in observations.items() if key not in conflicts)
