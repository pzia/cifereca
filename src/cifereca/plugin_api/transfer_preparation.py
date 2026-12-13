"""Optional read-only contribution to reader transfer preparation, owned by Core."""
from dataclasses import dataclass
from typing import Protocol

TRANSFER_PREPARATION = "reader.transfer.prepare.v1"


@dataclass(frozen=True, slots=True)
class TransferFacts:
    media_format: str
    size_bytes: int
    profile_plugin_id: str
    deadline_monotonic: float


@dataclass(frozen=True, slots=True)
class TransferProposal:
    """An offer to use the contributor's own transform capability, never a command."""
    capability_id: str


class TransferPreparer(Protocol):
    def prepare_transfer(self, facts: TransferFacts) -> TransferProposal | None: ...
