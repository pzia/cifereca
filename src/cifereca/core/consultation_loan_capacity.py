"""#4747: pure reduction of qualified local digital-loan observations.

This is not a producer of account identity, completeness, freshness, quota or
borrow eligibility. Callers must establish exact source coordinates first.
Unknown or ambiguous connections never contribute a numeric subtotal.
"""
from __future__ import annotations

from dataclasses import dataclass, field


def _token(value, *, empty=False):
    return (type(value) is str and len(value) <= 1024
            and (bool(value) or empty) and (not value or value.isprintable()))


@dataclass(frozen=True, slots=True)
class DigitalCapacityObservation:
    owner: str
    provider: str
    credential: str = field(repr=False)
    borrower: str | None = field(repr=False)
    personal_ceiling: int | None = None
    # Exact upstream backend, loan ID, record ID (not title/ISBN/SHA).
    # None = unavailable. Empty is not evidence of zero live loans.
    positive_keys: frozenset[tuple[str, str, str | None]] | None = field(default=None, repr=False)
    cached_at: int | None = None  # exact local payload storage time, NOT provider observation

    def __post_init__(self):
        if (not all(_token(x) for x in (self.owner, self.provider, self.credential))
                or (self.borrower is not None and not _token(self.borrower, empty=True))
                or (self.personal_ceiling is not None and
                    (type(self.personal_ceiling) is not int or not 0 <= self.personal_ceiling <= 99))
                or (self.positive_keys is not None and
                    (type(self.positive_keys) is not frozenset or len(self.positive_keys) > 10000
                     or any(type(key) is not tuple or len(key) != 3
                            or not _token(key[0]) or not _token(key[1])
                            or (key[2] is not None and not _token(key[2], empty=True))
                            for key in self.positive_keys)))
                or (self.cached_at is not None and (type(self.cached_at) is not int
                    or not 0 < self.cached_at <= 4102444800 or not self.positive_keys))
                or (self.borrower is None and
                    (self.personal_ceiling is not None or self.positive_keys is not None))):
            raise ValueError("invalid_digital_capacity_observation")


@dataclass(frozen=True, slots=True)
class DigitalAccountSubtotal:
    owners: frozenset[str]
    provider: str
    credential: str = field(repr=False)
    borrower: str = field(repr=False)
    personal_ceiling: int | None
    observed_loans: int | None
    cached_at: int | None = None


@dataclass(frozen=True, slots=True)
class DigitalCapacitySubtotal:
    members: frozenset[str]
    accounts: tuple[DigitalAccountSubtotal, ...]
    unresolved_connections: int
    unavailable_profiles: frozenset[str]
    personal_ceiling: int | None
    ceiling_accounts: int
    observed_loans: int | None
    observation_accounts: int
    # No producer of durable inventory or quota is assumed by this reducer.
    coverage: str = "unknown"
    attested_remaining: None = None
    theoretical_remaining: None = None


def aggregate_digital_capacity(*, members, observations, unavailable_profiles=frozenset()):
    """Reduce exact qualified facts; conflicting preferences remain unknown.

    A missing borrower marks the entire registry connection ambiguous. Never
    infer a shared account from a label or from different credentials. Owners
    are presentation provenance, not another dimension of an exact account.
    """
    if (type(members) is not frozenset or len(members) > 256
            or not all(_token(x) for x in members)
            or type(unavailable_profiles) is not frozenset
            or not unavailable_profiles <= members
            or type(observations) not in (tuple, list) or len(observations) > 4096):
        raise ValueError("invalid_digital_capacity_scope")
    unresolved = set()
    groups = {}
    for row in observations:
        if type(row) is not DigitalCapacityObservation:
            raise ValueError("invalid_digital_capacity_observation")
        row.__post_init__()
        if row.owner not in members or row.owner in unavailable_profiles:
            raise ValueError("foreign_digital_capacity_observation")
        connection = (row.provider.lower(), row.credential)
        if row.borrower is None:
            unresolved.add(connection)
            continue
        groups.setdefault((*connection, row.borrower), []).append(row)
    accounts = []
    for (provider, credential, borrower), rows in sorted(groups.items()):
        if (provider, credential) in unresolved:
            continue
        limits = {row.personal_ceiling for row in rows}
        # Conflicting or absent preferences do not become an arbitrary total.
        ceiling = next(iter(limits)) if len(limits) == 1 else None
        keys = set()
        for row in rows:
            if row.positive_keys:
                keys.update(row.positive_keys)
        dates = {row.cached_at for row in rows if row.positive_keys}
        accounts.append(DigitalAccountSubtotal(
            frozenset(row.owner for row in rows), provider, credential, borrower,
            ceiling, len(keys) if keys else None,
            next(iter(dates)) if len(dates) == 1 else None,
        ))
    ceilings = [row.personal_ceiling for row in accounts if row.personal_ceiling is not None]
    counts = [row.observed_loans for row in accounts if row.observed_loans is not None]
    return DigitalCapacitySubtotal(
        members, tuple(accounts), len(unresolved), unavailable_profiles,
        sum(ceilings) if ceilings else None, len(ceilings),
        sum(counts) if counts else None, len(counts),
        "partial" if counts else "unknown",
    )
