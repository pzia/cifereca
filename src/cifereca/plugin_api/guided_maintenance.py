"""Optional additive guided maintenance UI contract.

A maintenance.tool can implement build_guided(host) instead of the standard
plan dialog. The generic host owns worker admission, the exact selected view
and delivery on the UI thread; the contribution returns a widget and disposer.
No window, Storage, provider session or private execution handle crosses it.
"""
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable


# Semantic UI destination; no dependency on a maintenance implementation.
LOCAL_FILE_INTEGRITY_REVIEW = "local-file-integrity-review"


@runtime_checkable
class GuidedMaintenanceHost(Protocol):
    @property
    def identity_id(self) -> str: ...
    def is_current(self) -> bool:
        """Inert thread-safe scope check, including activation and view epoch."""
        ...
    def submit(self, label: str, work: Callable[[], Any],
               done: Callable[[Any], None]) -> bool:
        """Admit worker; deliver once on UI thread or discard after revocation."""
        ...


@runtime_checkable
class GuidedMaintenanceNavigationHost(GuidedMaintenanceHost, Protocol):
    """Optional UI-thread-only navigation, not a maintenance action.

    The host resolves a semantic destination to a unique, mounted, current
    read-only preview. Unknown destinations and missing/held tools fail closed.
    Hosts may omit this extension. No plugin identity, package dependency,
    preview, run, broker, or worker is exposed by this navigation contract.
    """
    def navigation_available(self, destination: str) -> bool: ...
    def navigate_to(self, destination: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class GuidedMaintenanceView:
    widget: object
    dispose: Callable[[], None]


@runtime_checkable
class GuidedMaintenanceTool(Protocol):
    def build_guided(self, host: GuidedMaintenanceHost) -> GuidedMaintenanceView: ...
