"""Headless coordinator for deterministic GTK window teardown (#1132)."""
from __future__ import annotations
from typing import Any, Callable


def close_window_resources(window: Any, *, source_remove: Callable[[int], Any]) -> bool:
    """Release existing owner handles once; do not start network operations."""
    if window._closed:
        return False
    window._closed = True
    from cifereca.gui.guided_book_review_host import dispose_guided_book_reviews
    dispose_guided_book_reviews(window)
    # Revoke presentation leases and detach opt-in plugin pages before any
    # other window-owned resource is released. This is not Core cancellation.
    from cifereca.gui import page_lifecycle_controller
    page_lifecycle_controller.dispose(window)
    # #757: drop this window's scoped GTK4 overlay and StyleManager handler.
    # This is safe for headless windows with no theme installed.
    from cifereca.gui.modern_light_theme import release_modern_light
    release_modern_light(window)
    frame_probe = getattr(window, "_ui_perf_frame_probe", None)
    window._ui_perf_frame_probe = None
    if frame_probe is not None:
        try:
            frame_probe.dispose()
        except Exception:
            # No asynchronous GDK callback may survive window teardown.
            pass
    # Drop N0 subscriptions before the scoped cache and GTK window vanish.
    # This is observation-only: a failing trace cannot prevent teardown of
    # worker pool, service or plugin resources.
    loan_cover_trace = getattr(window, "_loan_cover_trace_observer", None)
    window._loan_cover_trace_observer = None
    if loan_cover_trace is not None:
        try:
            loan_cover_trace.dispose()
        except Exception:
            pass
    for name in ("_settings_main_lifetime", "_settings_standalone_lifetime"):
        lifetime = getattr(window, name, None)
        if lifetime is None:
            continue
        try:
            lifetime.dispose()
        except Exception:
            # A broken plugin callback during one page's teardown must not
            # prevent releasing the other lifetime, subscriptions, worker
            # pool or the backing service. The window is already closed.
            pass
        finally:
            setattr(window, name, None)
    window._diag_refresh = None
    try:
        window.config.set("ui.width", window.get_width())
        window.config.set("ui.height", window.get_height())
        window.config.save()
    except Exception:
        pass
    # Cancel periodic inventory heartbeat AND unsubscribe from broker
    # notifications before tearing down the worker pool and service. A queued
    # GTK idle callback additionally checks the already-closed owner.
    from cifereca.gui import source_inventory_timer
    source_inventory_timer.stop(window, source_remove=source_remove)
    try:
        # A notification timeout can already be queued when GTK is closed.
        # Remove the source as well as guarding its eventual callback.
        window._cancel_notification_hide()
    except Exception:
        pass
    try:
        window._cancel_activity_hide()
    except Exception:
        pass
    try:
        unsubscribe_virtual = getattr(window, "_virtual_source_unsubscribe", None)
        if callable(unsubscribe_virtual):
            unsubscribe_virtual()
    except Exception:
        pass
    finally:
        window._virtual_source_unsubscribe = None
    try:
        window._cached_book_unsubscribe()
    except Exception:
        pass
    finally:
        # Drop plugin/service references retained by stale callbacks.
        window._cached_book_unsubscribe = lambda: None
        window._cached_book_services = ()
        window._cached_book_context = None
    try:
        window.runner.close()
    except Exception:
        pass
    try:
        window.history_cover_resolver.close()
    except Exception:
        pass
    # Close documentary subscriptions before physical N3 worker pools.
    # Both caches are process/window-owned, not per-profile slices.
    try:
        adapter = getattr(window, "local_cover_adapter", None)
        if adapter is not None:
            adapter.close()
    except Exception:
        pass
    try:
        registry = getattr(window, "search_document_cover_registry", None)
        if registry is not None:
            registry.close()
    except Exception:
        pass
    try:
        service = getattr(window, "document_covers", None)
        if service is not None:
            service.close()
    except Exception:
        pass
    try:
        window.covers.close()
    except Exception:
        pass
    try:
        window.service.close()
    except Exception:
        pass
    return False
