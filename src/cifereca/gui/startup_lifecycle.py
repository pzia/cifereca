"""Safe one-shot startup callbacks independent of GTK (#1132)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Any


def once_while_open(window: Any, operation: Callable[[], Any]) -> Callable[[], bool]:
    """Return an idle callback that does not run after window teardown.

    Always return False so GLib cannot reschedule the callback.
    """
    def dispatch() -> bool:
        if not getattr(window, "_closed", False):
            operation()
        return False

    return dispatch


@contextmanager
def explicit_opening_request(window: Any):
    """Carry a proven explicit UI action through the existing window facade.

    A control-less action is still explicit. The marker is synchronous and
    never survives submission, GTK idle delivery, or an exceptional callback.
    """
    previous = getattr(window, "_opening_sync_explicit_request", False)
    window._opening_sync_explicit_request = True
    try:
        yield
    finally:
        window._opening_sync_explicit_request = previous


@contextmanager
def connection_caller(window: Any, category: str):
    """Mark a known synchronous CoreUI entry point, not plugin-supplied prose."""
    previous = getattr(window, "_provider_connect_caller_hint", None)
    window._provider_connect_caller_hint = category
    try:
        yield
    finally:
        window._provider_connect_caller_hint = previous
