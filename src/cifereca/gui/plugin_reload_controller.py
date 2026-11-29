"""Plugin shell refresh and detail-cache subscriptions, independent of GTK (#1130).

MainWindow retains lifetime, widget, plugin manager and identity ownership.
GLib dispatch and subscription helpers are supplied by the public facade.
"""
from __future__ import annotations


# These services can change the shell/registry, but only a direct provider
# publication can authorize a configured connection. Collection children
# have their own cache-only reconciliation subscription.
_CONNECTION_CATEGORIES = (
    "provider.library", "provider.collection", "provider.search.stream",
    "catalog.service", "transport", "runtime.adapter", "drm.handler", "sync",
)


def _provider_snapshot(manager):
    """Observe published connection-relevant services without provider I/O.

    Retain object references to compare identity (not plugin-defined equality,
    nor reusable object IDs). Ignore the global registry generation: it also
    advances for unrelated UI and maintenance contributions.
    """
    if not callable(getattr(manager, "candidates", None)) or not callable(
        getattr(manager, "service", None)
    ):
        return None
    try:
        rows = []
        for category in _CONNECTION_CATEGORIES:
            for status in manager.candidates(category):
                descriptor = status.descriptor
                service = manager.service(descriptor.id)
                if service is None:
                    continue
                key = (
                    category, descriptor.id, descriptor.version,
                    descriptor.package_id, descriptor.package_version,
                    tuple(descriptor.capabilities), status.state,
                    status.effective_priority,
                )
                rows.append((key, service))
        return manager, tuple(rows)
    except Exception:
        # Discovery failure is not proof of an unchanged provider set.
        return None


def _same_provider_snapshot(previous, current):
    if previous is None or current is None or previous[0] is not current[0]:
        return False
    old, new = previous[1], current[1]
    return len(old) == len(new) and all(
        old_key == new_key and old_service is new_service
        for (old_key, old_service), (new_key, new_service) in zip(old, new)
    )


def _direct_provider_snapshot(snapshot):
    if snapshot is None:
        return None
    manager, rows = snapshot
    # Effective priority changes selection order, not session identity.
    direct = [(key[:-1], service) for key, service in rows
              if key[0] == "provider.library"]
    return manager, tuple(sorted(direct, key=lambda row: row[0][1]))


def plugins_changed(window) -> None:
    # Plugin-manager callbacks may outlive the MainWindow that registered
    # them. Never reconstruct detached GTK shell widgets after teardown.
    if getattr(window, "_closed", False):
        return
    if window.plugin_manager is None:
        return
    from .guided_book_review_host import dispose_guided_book_reviews
    dispose_guided_book_reviews(window)
    if getattr(window, "_closed", False):
        return
    current = _provider_snapshot(window.plugin_manager)
    if getattr(window, "_closed", False):
        return
    previous = getattr(window, "_provider_reload_snapshot", None)
    provider_changed = not _same_provider_snapshot(previous, current)
    direct_changed = not _same_provider_snapshot(
        _direct_provider_snapshot(previous), _direct_provider_snapshot(current),
    )
    attached = True
    if provider_changed:
        # Only a successfully attached and dispatched change establishes a
        # new baseline. A failure must be retriable, even after a later
        # return to the previous set of services.
        window._provider_reload_snapshot = None
        try:
            window.service.attach_plugin_manager(window.plugin_manager)
        except Exception:
            attached = False
            window.diagnostics.add(
                "PLUGIN", "provider refresh after plugin change", "error",
                detail={"code": "provider_refresh_failed"}, level="detailed",
            )
    # A plugin hook may synchronously dispose the window while attaching or
    # rebuilding its pages. Do not resume touching detached GTK widgets.
    if getattr(window, "_closed", False):
        return
    old = window.shell_header
    window.shell_root.remove(old)
    window.shell_header = window._create_shell_header()
    if getattr(window, "_closed", False):
        return
    window.shell_root.prepend(window.shell_header)
    window._ensure_pages_menu_rightmost()
    window._rebuild_plugin_pages()
    if getattr(window, "_closed", False):
        return
    window._populate_accounts()
    if getattr(window, "_closed", False):
        return
    window._subscribe_cached_book_details()
    if getattr(window, "_closed", False):
        return
    # A shell-only change must not submit provider-connect or the opening
    # Sync chained to its completion. Startup owns its first connection.
    # A failed attachment must not start work against unaccepted services.
    if (direct_changed and attached
            and (getattr(window, "_source_inventory_startup_connection_seen", False)
                 or getattr(window, "_source_inventory_startup_connection_started", False))):
        reconnect = getattr(window, "_connect_sources_if_open", None)
        if callable(reconnect):
            # The plugin reload callback is the audited consumer. Capture its
            # origin synchronously while the GTK coordinator submits work;
            # never leave it set for a later unrelated/manual reconnect.
            previous_caller = getattr(window, "_provider_connect_caller_hint", None)
            window._provider_connect_caller_hint = "plugin_activation"
            try:
                reconnect()
            finally:
                window._provider_connect_caller_hint = previous_caller
    if attached and not getattr(window, "_closed", False):
        window._provider_reload_snapshot = current


def subscribe_cached_book_details(window, *, idle_add, subscribe_cached_book_detail_changes) -> None:
    """Replace observers atomically; old or queued callbacks cannot refresh new data."""
    if getattr(window, "_closed", False):
        return
    # Invalidate the previous observer *before* calling a plugin-owned
    # unsubscriber: unsubscribe itself may dispatch a final notification.
    token = object()
    window._cached_book_subscription_token = token
    window._cached_book_unsubscribe()
    if getattr(window, "_closed", False) or window._cached_book_subscription_token is not token:
        return
    try:
        services = tuple(window.plugin_manager.services("book.detail.enrichment"))
    except Exception:
        services = ()
    if getattr(window, "_closed", False) or window._cached_book_subscription_token is not token:
        return
    window._cached_book_services = services

    def is_current():
        return (
            not getattr(window, "_closed", False)
            and getattr(window, "_cached_book_subscription_token", None) is token
        )

    def deliver():
        # An idle posted for the old plugin may execute *after* replacement.
        # Guard at GTK delivery time as well as at the producer callback.
        if not is_current():
            return False
        return window._cached_book_cache_invalidated()

    def invalidated():
        if is_current():
            idle_add(deliver)

    # Callbacks can arrive off the GTK thread and only schedule idle delivery.
    unsubscribe = subscribe_cached_book_detail_changes(services, invalidated)
    if not is_current():
        # A plugin may synchronously close the window while registering.
        # Do not keep a new observer alive after teardown.
        try:
            unsubscribe()
        except Exception:
            pass
        return
    window._cached_book_unsubscribe = unsubscribe
    window._cached_book_cache_invalidated()
