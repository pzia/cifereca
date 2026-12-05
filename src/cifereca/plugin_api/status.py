"""Descriptive Core Status. Evidence carries no business or transfer authority."""
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Literal, Protocol, runtime_checkable

from .capture_vault import CaptureScope
from .page_lifecycle import PageViewContext

STATUS_CONTRACT = "cifereca.status/1"
StatusGeneration = tuple[str, int, int, int, int]
RecipeGeneration = tuple[int, int, str, int]


@dataclass(frozen=True, slots=True)
class StatusCapability:
    """Freshness describes evidence age. A provider outcome never grants rights."""

    capability: str
    authority: str
    scope: CaptureScope | None
    outcome: str
    coverage: Literal["unverified", "local", "scope"]
    observed_at: datetime | None = None
    freshness: Literal["unverified", "fresh", "stale"] = "unverified"


@dataclass(frozen=True, slots=True)
class StatusTransition:
    capability: str
    scope: CaptureScope | None
    previous: str | None
    outcome: str
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    identity_id: str
    generation: StatusGeneration
    capabilities: tuple[StatusCapability, ...]
    transitions: tuple[StatusTransition, ...]
    truncated: bool
    schema: str = STATUS_CONTRACT


@dataclass(frozen=True, slots=True)
class StatusRecipeOption:
    scope: CaptureScope
    generation: RecipeGeneration
    periodic: bool
    registry_generation: int


@runtime_checkable
class StatusBroker(Protocol):
    def snapshot(self, identity_id: str) -> StatusSnapshot | None: ...
    def check_local(self, identity_id: str) -> StatusSnapshot | None: ...
    def recipe_options(self) -> tuple[StatusRecipeOption, ...]: ...


@runtime_checkable
class UiStatusHost(Protocol):
    """Optional shell navigation and trusted user confirmation."""

    def has_route(self, route: str) -> bool: ...
    def confirm_status_recipe(self, option: StatusRecipeOption, view: PageViewContext,
                              completed: Callable[[str], None]) -> bool: ...


@runtime_checkable
class UiAgentDossierHost(Protocol):
    """Optional UI host extension; the shell owns all scope and ZIP consent.

    Older hosts need not implement it. A page may request the assistant only
    for its exact visible PageViewContext and dismiss it on invalidation.
    No producer, destination, selection or confirmation is supplied by plugins.
    """

    def open_agent_dossier(self, view: PageViewContext) -> bool: ...
    def dismiss_agent_dossier(self, view: PageViewContext) -> None: ...
