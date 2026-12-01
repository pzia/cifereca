"""#2433: bounded startup connection of two independent native clients.

Only a class that explicitly declares the v1 contract may participate.
Construction, config/SQLite admission and publication stay on the sweep
coordinator. Workers execute only a fresh unpublished session's connect,
with its existing network budgets and a copied diagnostics context.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from dataclasses import dataclass
import time
from typing import Any

from ..models import Account
from ..providers import ProviderConfigurationError, ProviderSession
from . import provider_activation
from .diagnostic_provider_connection_attempt import new_attempt
from .source_context import source_context_epoch, source_context_mutation


@dataclass(frozen=True, repr=False)
class _Candidate:
    row: dict
    provider_id: str
    credential_id: str
    identity_id: str
    key: str
    plugin: Any
    token: Any
    epoch: int


@dataclass(repr=False)
class _Prepared:
    candidate: _Candidate
    attempt: Any
    started: float
    session: Any = None
    accounts: Any = None
    invoked: bool = False
    error: Exception | None = None


def _opted_in(value):
    # No inherited marker or instance property can opt a different
    # implementation in. Both the exact plugin and session must attest.
    return type(value).__dict__.get("startup_parallel_connect_v1") is True


def publication_current(service, candidate):
    """Memory-only publication check; safe inside the existing short fence."""
    try:
        return (not getattr(service, "_virtual_collection_closed", False)
                and source_context_epoch(service) == candidate.epoch
                and candidate.key not in service._sessions
                and provider_activation.full_publication_current(
                    service, candidate.token, candidate.provider_id, candidate.plugin))
    except Exception:
        return False


def current(service, candidate):
    """Exact persisted row/owner proof, deliberately OUTSIDE the short fence."""
    try:
        if not publication_current(service, candidate):
            return False
        matches = [row for row in service.config.provider_accounts(enabled_only=False)
                   if type(row) is dict
                   and str(row.get("provider") or "").strip().lower() == candidate.provider_id
                   and str(row.get("id") or "").strip() == candidate.credential_id]
        owner = service.identity_by_id(candidate.identity_id)
        return (len(matches) == 1 and matches[0] == candidate.row
                and candidate.row.get("enabled") is True
                and getattr(owner, "identity_id", None) == candidate.identity_id
                and service._provider_enabled_for_identity(
                    candidate.provider_id, candidate.identity_id) is True
                and provider_activation.configured_row_current(
                    service, candidate.row, candidate.plugin)
                and publication_current(service, candidate))
    except Exception:
        return False


def _candidates(service, rows):
    """One pair of distinct providers; their other exact credentials stay serial."""
    selected = {}
    counts = {}
    keys = set()
    try:
        epoch = source_context_epoch(service)
        for index, row in enumerate(rows):
            if type(row) is not dict:
                continue
            provider, credential, owner = (row.get(k) for k in ("provider", "id", "identity_id"))
            if (any(type(v) is not str or not v or v != v.strip()
                    or len(v) > 256 or any(c in v for c in ("\x00", "\r", "\n"))
                    for v in (provider, credential, owner))
                    or row.get("enabled") is not True
                    or row.get("anonymous") is True
                    or provider in service._virtual_parent_by_provider):
                continue
            plugin = service.registry.maybe_get(provider)
            if (not _opted_in(plugin) or plugin.descriptor.id != provider
                    or plugin.descriptor.state != "ready"
                    or not plugin.descriptor.credential_fields
                    or getattr(plugin.descriptor, "interactive_authentication", False)):
                continue
            token = provider_activation.capture_full_publication(service, provider)
            if (token is None or token[1] is None or token[1][1] is not plugin
                    or token[1][2] != "multiple"):
                return {}
            candidate = _Candidate(deepcopy(row), provider, credential, owner,
                                   service._session_key(provider, credential),
                                   plugin, token, epoch)
            if candidate.key in keys or not current(service, candidate):
                return {}
            keys.add(candidate.key)
            # Elect the first admitted credential per provider, never two
            # simultaneous clients of the same provider. The joined pair is
            # complete before configured_rows advances to any remaining row.
            if provider not in counts:
                selected[index] = candidate
            counts[provider] = counts.get(provider, 0) + 1
        # Any malformed/legacy/ambiguous sibling still vetoes the pair.
        for provider, count in counts.items():
            if count != sum(type(r) is dict
                            and str(r.get("provider") or "").strip().lower() == provider
                            for r in rows):
                return {}
        if (len(selected) != 2 or len({c.provider_id for c in selected.values()}) != 2
                or len({c.key for c in selected.values()}) != 2):
            return {}
        return selected
    except Exception:
        return {}


def roster_valid(prepared):
    """Exact returned roster; Paris's historical empty primary ID is valid."""
    try:
        c, session, accounts = prepared.candidate, prepared.session, prepared.accounts
        if (type(accounts) not in (list, tuple) or not accounts
                or session.connected is not True
                or session.provider_id != c.provider_id
                or session.credential_id != c.credential_id):
            return False
        live = session.accounts
        if len(live) != len(accounts) or any(a is not b for a, b in zip(live, accounts)):
            return False
        if not all(type(a) is Account and a.provider_id == c.provider_id
                   and a.credential_id == c.credential_id
                   and a.identity_id in {c.identity_id, "default"}
                   and type(a.unique_id) is str and type(a.is_primary) is bool
                   and (a.unique_id != "" or (
                       a.is_primary is True and getattr(
                           c.plugin.descriptor, "existing_primary_loan_account_alias", None) == "primary"))
                   for a in accounts):
            return False
        return (sum(a.is_primary is True for a in accounts) == 1
                and len({a.unique_id for a in accounts}) == len(accounts))
    except Exception:
        return False


def _close(session):
    if session is not None:
        try:
            session.close()
        except Exception:
            pass


def _connect(service, item, logger, record_phase):
    # The coordinator made the durable admission immediately before submit.
    # No Storage, config or Core mutation here. Recheck the memory fence
    # immediately before invoking the bounded, unpublished native login.
    with source_context_mutation(service):
        if not publication_current(service, item.candidate):
            raise ProviderConfigurationError("startup_parallel_scope_changed")
    logger.info("TRACE provider connect begin kind=configured")
    item.invoked = True
    item.attempt.emit(service.diagnostics, "connect_invoked", "unknown", "connect_invoked")
    started = time.monotonic()
    returned = False
    try:
        accounts = item.session.connect()
        returned = True
        return accounts
    finally:
        record_phase(logger, item.attempt, "session_connect", started,
                     "returned" if returned else "raised")


def _prepare_pair(service, candidates, logger, record_phase):
    prepared = {}
    try:
        for index, c in candidates.items():
            attempt = new_attempt(service.registry, c.provider_id,
                                  diagnostics=service.diagnostics,
                                  identity_id=c.identity_id, credential_id=c.credential_id,
                                  source_kind="configured", caller_category="startup/connect_configured")
            item = prepared[index] = _Prepared(c, attempt, time.monotonic())
            try:
                if not current(service, c):
                    raise ProviderConfigurationError("startup_parallel_scope_changed")
                started = time.monotonic()
                returned = False
                try:
                    item.session = c.plugin.create_session(
                        credential_id=c.credential_id,
                        label=str(c.row.get("label") or c.plugin.descriptor.display_name),
                        credentials=dict(c.row.get("credentials") or {}),
                        options=dict(c.row.get("options") or {}),
                        config=service.config, storage=service.storage,
                        diagnostics=service.diagnostics,
                    )
                    returned = True
                finally:
                    record_phase(logger, attempt, "create_session", started,
                                 "returned" if returned else "raised")
                session = item.session
                if (not isinstance(session, ProviderSession) or not _opted_in(session)
                        or session.provider_id != c.provider_id
                        or session.credential_id != c.credential_id
                        or session.connected is not False
                        or getattr(session, "client", None) is None):
                    raise ProviderConfigurationError("startup_parallel_session_invalid")
            except Exception as exc:
                item.error = exc
        first, second = prepared.values()
        if (first.session is not None and second.session is not None
                and (first.session is second.session or
                     getattr(first.session, "client", None) is getattr(second.session, "client", None))):
            first.error = second.error = ProviderConfigurationError("startup_parallel_client_shared")
            if first.session is second.session:
                second.session = None  # only one owner closes the rejected object
        futures = []
        # The pool is scoped to this one pair, never reused for search/sync.
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="startup-connect") as pool:
            for item in prepared.values():
                if item.error is not None:
                    continue
                try:
                    if not current(service, item.candidate):
                        raise ProviderConfigurationError("startup_parallel_scope_changed")
                    future = pool.submit(copy_context().run, _connect,
                                         service, item, logger, record_phase)
                    futures.append((item, future))
                except Exception as exc:
                    item.error = exc
            for item, future in futures:
                try:
                    item.accounts = future.result()
                except Exception as exc:
                    item.error = exc
        return prepared
    except BaseException:
        for item in prepared.values():
            _close(item.session)
        raise


def configured_rows(service, rows, *, enabled, logger, record_phase):
    """Retain the original registration/primary-account order, including errors.

    Intervening non-opted-in rows remain serial and are never run concurrently.
    Once a pair is admitted, no failed or revoked member is retried.
    """
    selected = _candidates(service, rows) if enabled else {}
    first = min(selected) if selected else None
    pending = {}
    try:
        for index, row in enumerate(rows):
            if index == first:
                pending = _prepare_pair(service, selected, logger, record_phase)
            item = pending.pop(index, None)
            yield (item.candidate.row if item is not None else row), item
    finally:
        for item in pending.values():
            _close(item.session)
