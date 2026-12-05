"""Optional descriptive replay ABI, independent of provider sessions.

The active provider class declares an ordered tuple of flat installed Python
module names (no paths); the final module defines parse_projection. Core
snapshots only those sources and executes them after worker confinement.
Imports are restricted to reviewed pure standard-library modules and the
declared modules. No session, broker, network or filesystem is available.
Rows for loans: (loan_id, resource_id, title, author or empty string).
An empty tuple attests empty only after the parser validates completeness.
Optional literal class flag health_replay_loan_inventory_v1 selects a separate
versioned archived inventory digest for loans (loan_id, resource_id, title,
medium); a parser receives projection_kind="loan_inventory_v1" only then.
The result is inventory_equal/inventory_different, never business equality.
An optional inert tuple health_replay_capabilities lists supported capabilities.
An absent declaration preserves the legacy parser ABI; an explicit declaration
excludes other capabilities without admitting any new scope or capture.
Historical archives retain their original contract. Optional exact recorded
coordinates and producer declarations are independently admitted by Core.
"""
from typing import Protocol, Callable, Mapping


class RecordedResponse(Protocol):
    status_code: int
    content: bytes
    headers: Mapping[str, str]
    encoding: str


class ProviderHealthReplay(Protocol):
    health_replay_modules: tuple[str, ...]


class HealthReplayParser(Protocol):
    def __call__(self, capability: str,
                 read: Callable[[str, str], RecordedResponse]
                 ) -> tuple[tuple[str, str, str, str], ...] | None: ...
