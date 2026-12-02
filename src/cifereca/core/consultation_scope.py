"""#4325: local read selection, never a business identity or action authority.

The caller supplies the current real-profile roster and configured groups.
No persistence, account activation, provider calls or rights inference belongs
here. Existing owner-scoped projections remain the source of the rows.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from collections.abc import Iterable, Mapping


class ConsultationKind(Enum):
    PROFILE = "profile"
    ALL = "ensemble"
    GROUP = "group"


def _identifier(value: object) -> bool:
    return type(value) is str and bool(value) and value.isprintable()


@dataclass(frozen=True)
class ConsultationScope:
    """A tagged UI selection; intentionally not convertible to identity_id."""

    kind: ConsultationKind
    key: str | None = None

    def __post_init__(self) -> None:
        if type(self.kind) is not ConsultationKind:
            raise ValueError("invalid consultation kind")
        if self.kind is ConsultationKind.ALL:
            if self.key is not None:
                raise ValueError("ensemble has no identity or group key")
        elif not _identifier(self.key):
            raise ValueError("profile or group key required")


@dataclass(frozen=True)
class ConsultationGroup:
    """A named, flat configuration of real-profile references."""

    name: str
    members: frozenset[str]

    def __post_init__(self) -> None:
        if not _identifier(self.name) or not self.name.strip():
            raise ValueError("group name required")
        if type(self.members) is not frozenset or not all(
            _identifier(member) for member in self.members
        ):
            raise ValueError("group requires a flat set of profile identifiers")


def resolve_consultation_members(
    scope: ConsultationScope,
    *,
    real_profile_ids: Iterable[str],
    groups: Mapping[str, ConsultationGroup],
) -> frozenset[str]:
    """Resolve against the current roster, not stale or synthetic identities.

    Removed profiles disappear from every scope immediately upon resolution.
    A removed group or profile resolves to empty, never to Ensemble.
    A group key may equal a real profile key: the tag disambiguates it.
    """
    if type(scope) is not ConsultationScope:
        raise ValueError("typed consultation scope required")
    roster = frozenset(real_profile_ids)
    if not all(_identifier(member) for member in roster):
        raise ValueError("invalid real-profile roster")
    if scope.kind is ConsultationKind.ALL:
        return roster
    if scope.kind is ConsultationKind.PROFILE:
        return frozenset((scope.key,)) & roster
    group = groups.get(scope.key)
    if group is None:
        return frozenset()
    if type(group) is not ConsultationGroup:
        raise ValueError("invalid group configuration")
    return group.members & roster


def scoped_library_wrappers(
    rows: Iterable[dict],
    scope: ConsultationScope,
    *,
    real_profile_ids: Iterable[str],
    groups: Mapping[str, ConsultationGroup],
) -> list[dict]:
    """Filter existing global Library wrappers before the canonical UI adapter.

    Keep the original owner/entry coordinates and do not deduplicate, alter,
    or authorize any entry. The existing display adapter still validates rows,
    duplicate owner keys and foreign presentation fields.
    """
    members = resolve_consultation_members(
        scope, real_profile_ids=real_profile_ids, groups=groups,
    )
    return [
        row for row in rows
        if type(row) is dict
        and set(row) == {"identity_id", "entry"}
        and _identifier(row["identity_id"])
        and row["identity_id"] in members
        and type(row["entry"]) is dict
        and row["entry"].get("identity_id") in (None, row["identity_id"])
    ]
