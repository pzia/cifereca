"""Core-owned, scoped reconciliation of a published provider activation.

No plugin activation, credential discovery, Sync dispatch or second scheduler
lives here. The existing connection sweep consumes a verified direct-provider
delta; collection children retain their separate inventory subscription.
"""
from __future__ import annotations

from threading import RLock

from .source_context import source_context_epoch, source_context_mutation


def sweep_lock(service):
    """Serialize connection sweeps on workers, never across GTK attachment."""
    with source_context_mutation(service):
        lock = getattr(service, "_connection_sweep_lock", None)
        if lock is None:
            lock = service._connection_sweep_lock = RLock()
        return lock


def _matches_key(service, key, providers):
    return isinstance(key, str) and any(
        key.startswith(service._session_key(provider, "")) for provider in providers
    )


def _account_scope(account):
    return (account.identity_id, account.provider_id, account.credential_id, account.unique_id)


def _same_entry(old, new):
    return (old is not None and new is not None and old[0] == new[0]
            and old[1] is new[1] and old[2:] == new[2:])


def direct_publication(service, manager, candidates):
    """Publish only proven direct adapters, detach stale sessions without I/O.

    candidates are already validated by attach_plugin_manager. The manager
    identity, actual adapter identity and instantiation are significant.
    Priority alone cannot invalidate an otherwise identical session.
    """
    new = {adapter.descriptor.id.strip().lower(): (plugin_id, adapter, instantiation)
           for plugin_id, adapter, instantiation in candidates}
    with source_context_mutation(service):
        old = getattr(service, "_attached_direct_providers", {})
        same_manager = getattr(service, "_direct_provider_manager", None) is manager
        changed = {key for key in old.keys() | new.keys()
                   if not same_manager or not _same_entry(old.get(key), new.get(key))}
        service.registry.replace_direct_publication(
            {key: entry[1] for key, entry in old.items()},
            {key: entry[1] for key, entry in new.items()},
        )
        # Keep retired manager IDs as visibility tombstones. An absent
        # plugin is not implicitly enabled for an existing private row.
        for provider_id, (plugin_id, _, _) in new.items():
            service._provider_plugin_ids[provider_id] = plugin_id
        # Unchanged entries retain their publication identity. A full
        # refresh racing an unrelated activation can still publish them.
        service._attached_direct_providers = {
            key: old[key] if key not in changed else entry
            for key, entry in new.items()
        }
        service._direct_provider_manager = manager
        if not changed:
            return
        service._source_context_epoch = source_context_epoch(service) + 1
        pending = set(getattr(service, "_activation_pending_providers", ()))
        pending.update(changed)
        service._activation_pending_providers = pending
        retired = list(getattr(service, "_activation_retired_sessions", ()))
        for key in tuple(service._sessions):
            if _matches_key(service, key, changed):
                retired.append(service._sessions.pop(key))
        service._activation_retired_sessions = retired
        _retire_projection(service, changed)


def _retire_projection(service, providers):
    # The GUI selection may change independently. Do not select another
    # identity when its current source disappears.
    with service._search_generation_lock:
        accounts = [row for row in service.accounts if row.provider_id not in providers]
        owner = getattr(service.current_identity, "identity_id", None)
        current = service.current_account
        if current.provider_id in providers:
            service._activation_previous_account = _account_scope(current)
            current = next((row for row in accounts if row.identity_id == owner), None)
            if current is None:
                current = service._local_account()
                accounts.append(current)
            service.current_account = current
        service._account_context_epoch += 1
        if service.primary.provider_id in providers:
            service.primary = current
        service.accounts = accounts
        service._active_session_key = (
            service._session_key(current.provider_id, current.credential_id)
            if service._session_key(current.provider_id, current.credential_id) in service._sessions
            else None
        )
        for field in ("last_loans", "last_history", "last_bookings"):
            rows = getattr(service, field)
            setattr(service, field, [row for row in rows
                                     if getattr(row, "source_provider", None) not in providers])
        service._search_generation += 1
        service.last_search = [row for row in service.last_search
                               if getattr(row, "source_provider", None) not in providers]
    for key in tuple(service._session_errors):
        if _matches_key(service, key, providers):
            service._session_errors.pop(key, None)
    failures = getattr(service, "_connection_failures_by_key", {})
    service._connection_failures_by_key = {
        key: value for key, value in failures.items()
        if not _matches_key(service, key, providers)
    }
    service._connect_failures_public = tuple(service._connection_failures_by_key.values())


def take_retired(service, *, clear_pending=False):
    with source_context_mutation(service):
        retired = tuple(getattr(service, "_activation_retired_sessions", ()))
        service._activation_retired_sessions = []
        if clear_pending:
            service._activation_pending_providers = set()
            service._activation_previous_account = None
    seen = set()
    for session in retired:
        if id(session) in seen or any(session is live for live in service._sessions.values()):
            continue
        seen.add(id(session))
        try:
            session.close()
        except Exception:
            pass


def begin(service):
    with source_context_mutation(service):
        affected = frozenset(getattr(service, "_activation_pending_providers", ()))
        service._activation_pending_providers = set()
        publication = dict(getattr(service, "_attached_direct_providers", {}))
        manager = getattr(service, "_direct_provider_manager", None)
        epoch = source_context_epoch(service)
    take_retired(service)
    return affected, publication, manager, epoch


def capture_full_publication(service, provider_id):
    """Pin one adapter for a startup/explicit sweep, without global widening."""
    with source_context_mutation(service):
        if not hasattr(service, "_attached_direct_providers"):
            return None  # Legacy host without an attached PluginManager.
        return (getattr(service, "_direct_provider_manager", None),
                service._attached_direct_providers.get(provider_id))


def full_publication_current(service, token, provider_id, plugin):
    if token is None:
        return True
    manager, entry = token
    if (getattr(service, "_virtual_collection_closed", False)
            or service.registry.maybe_get(provider_id) is not plugin
            or getattr(service, "_direct_provider_manager", None) is not manager
            or service._attached_direct_providers.get(provider_id) is not entry):
        return False
    if entry is None:
        return True
    try:
        if entry[1] is not plugin or manager.service(entry[0]) is not plugin:
            return False
        read = getattr(manager, "status", None)
        if callable(read):
            status = read(entry[0])
            return status.enabled is True and status.state == "ready"
        return True
    except Exception:
        return False


def current(service, activation, provider_id, plugin):
    if activation is None:
        return True
    affected, publication, manager, epoch = activation
    entry = publication.get(provider_id)
    if (provider_id not in affected or entry is None or entry[1] is not plugin
            or source_context_epoch(service) != epoch
            or getattr(service, "_direct_provider_manager", None) is not manager
            or not _same_entry(entry, getattr(service, "_attached_direct_providers", {}).get(provider_id))
            or service.registry.maybe_get(provider_id) is not plugin
            or getattr(service, "_virtual_collection_closed", False)):
        return False
    try:
        # A plugin may retire before its GTK callback has attached the new
        # publication. Require the exact live adapter, not merely its ID.
        if manager.service(entry[0]) is not plugin:
            return False
        read = getattr(manager, "status", None)
        if callable(read):
            status = read(entry[0])
            return status.enabled is True and status.state == "ready"
        return True
    except Exception:
        return False


def finish(service, activation, sessions, accounts, errors, failures):
    """Publish a scoped roster; never change the selected identity or run Sync."""
    affected, publication, manager, epoch = activation
    partial = False
    if not affected:
        return result(service)
    stale = False
    with source_context_mutation(service):
        if (source_context_epoch(service) != epoch
                or any(not current(service, activation, pid, publication[pid][1])
                       for pid in affected if pid in publication)):
            stale = True
            if getattr(service, "_activation_pending_providers", None):
                service._activation_pending_providers.update(affected)
        else:
            service._sessions.update(sessions)
            # A full sweep that raced the publication can have recorded an
            # old failure after detachment. Replace only this delta's errors.
            for key in tuple(service._session_errors):
                if _matches_key(service, key, affected):
                    service._session_errors.pop(key, None)
            service._session_errors.update(errors)
            service._connection_failures_by_key = {
                **{key: value for key, value in getattr(service, "_connection_failures_by_key", {}).items()
                   if not _matches_key(service, key, affected)},
                **failures,
            }
            service._connect_failures_public = tuple(service._connection_failures_by_key.values())
            with service._search_generation_lock:
                owner = getattr(service.current_identity, "identity_id", None)
                old_current = service.current_account
                old_primary = service.primary
                rows = list(service.accounts)
                rows.extend(accounts)
                previous = getattr(service, "_activation_previous_account", None)
                if previous is not None and previous[0] == owner and old_current.provider_id == "local":
                    replacement = next((row for row in accounts if _account_scope(row) == previous), None)
                else:
                    replacement = None
                if replacement is None and old_current.provider_id == "local":
                    replacement = next((row for row in accounts if row.identity_id == owner), None)
                if replacement is not None:
                    rows = [row for row in rows if row is not old_current]
                    service.current_account = replacement
                    if old_primary is old_current:
                        service.primary = replacement
                    service._account_context_epoch += 1
                    service._active_session_key = service._session_key(
                        replacement.provider_id, replacement.credential_id)
                service.accounts = rows
                service._activation_previous_account = None
                account_epoch = service._account_context_epoch
    if stale:
        for session in sessions.values():
            try:
                session.close()
            except Exception:
                pass
        return result(service, partial=True)

    # Read only newly connected borrowers of the still selected identity.
    # This is the existing typed loan display reader, not acquisition/Sync.
    # Other identities are left for their normal explicit/periodic workflows.
    observed = []
    for account in accounts:
        if account.identity_id != owner:
            continue
        plugin = publication[account.provider_id][1]
        if (not current(service, activation, account.provider_id, plugin)
                or service._account_context_epoch != account_epoch
                or getattr(service.current_identity, "identity_id", None) != owner):
            partial = True
            break
        try:
            session = service._session_for_account(account)
            if session.capabilities.loans:
                observed.extend(service._loans_for_account(
                    account, force=True, expected_source_epoch=epoch,
                ))
        except Exception:
            partial = True
    with service._search_generation_lock:
        if (source_context_epoch(service) == epoch
                and service._account_context_epoch == account_epoch
                and getattr(service.current_identity, "identity_id", None) == owner):
            service.last_loans = sorted(
                [*service.last_loans, *observed],
                key=lambda row: (str(row.due_at or "9999"), row.title.casefold()),
            )
        elif observed:
            partial = True
    return result(service, partial=partial)


def configured_row_current(service, row, plugin):
    """Check exact persisted owner and row before an automatic login."""
    try:
        provider = str(row.get("provider") or "").strip().lower()
        credential = str(row.get("id") or "").strip()
        if not provider or not credential:
            return False
        if row.get("anonymous") is True:
            return not any(
                str(candidate.get("provider") or "").strip().lower() == provider
                for candidate in service.config.provider_accounts(enabled_only=True)
                if isinstance(candidate, dict)
            ) and not plugin.descriptor.credential_fields
        owner = row.get("identity_id")
        if type(owner) is not str or not owner or service.identity_by_id(owner) is None:
            return False
        matches = [candidate for candidate in service.config.provider_accounts(enabled_only=True)
                   if isinstance(candidate, dict)
                   and str(candidate.get("provider") or "").strip().lower() == provider
                   and str(candidate.get("id") or "").strip() == credential]
        return (len(matches) == 1 and matches[0] == row
                and service.storage.identity_for_connection(provider, credential) == owner)
    except Exception:
        return False


def result(service, *, partial=False):
    from .public_provider_diagnostics import bounded_connection_failures
    return {
        "accounts": getattr(service, "accounts", []),
        "identities": getattr(service, "identities", []),
        "loans": getattr(service, "last_loans", []),
        "connected": [key for key, session in list(service._sessions.items())
                      if getattr(session, "connected", None) is True],
        "errors": dict(getattr(service, "_session_errors", {})),
        "connection_failures": bounded_connection_failures(
            getattr(service, "_connect_failures_public", ())),
        "inventory_partial": partial,
    }
