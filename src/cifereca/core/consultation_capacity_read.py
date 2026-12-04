"""#4747: read-only bridge from existing Core account/loan evidence.

No new provider request, session activation, database write or completeness
authority. The legacy Home producer deliberately does not attest a quota.
"""
from __future__ import annotations

from ..models import Account, Loan
from ..plugin_api.loan_inventory import LoanInventoryScope, _loan_matches_scope
from ..providers.base import ProviderDescriptor
from .consultation_scope import ConsultationKind, ConsultationScope, resolve_consultation_members
from .consultation_loan_capacity import DigitalCapacityObservation, aggregate_digital_capacity
from .digital_loan_availability import digital_loan_availability
from .loan_display_cache import loan_display_observations
from .source_context import source_context_epoch


def _members(service, scope):
    roster = tuple(profile.identity_id for profile in service.identities)
    groups = service.config.consultation_groups() if scope.kind is ConsultationKind.GROUP else {}
    if scope.kind is ConsultationKind.GROUP and scope.key not in groups:
        return None
    if scope.kind is ConsultationKind.PROFILE and scope.key not in roster:
        return None
    return resolve_consultation_members(scope, real_profile_ids=roster, groups=groups)


def _no_lender_configured(service, owner, descriptors):
    """Absence only from a valid configuration and exact non-lender descriptors."""
    configured = service.config.provider_accounts()
    if type(configured) is not list or len(configured) > 128:
        return False
    for entry in configured:
        if type(entry) is not dict or type(entry.get("identity_id")) is not str:
            return False
        if entry["identity_id"] != owner:
            continue
        provider = entry.get("provider")
        if type(provider) is not str or not provider:
            return False
        found = [d for d in descriptors if type(d) is ProviderDescriptor and d.id == provider]
        if len(found) != 1 or found[0].capabilities.loans is not False:
            return False
    return True


def read_consultation_loan_capacity(service, scope: ConsultationScope):
    """Return a subtotal for a pinned local scope, or None on invalidation.

    Use canonical descriptor/borrower matching, not the legacy count-only
    DTO as a loan identity. A primary alias overlapping a linked borrower
    is ambiguous and contributes no positive observation.
    """
    if type(scope) is not ConsultationScope:
        raise ValueError("typed_consultation_scope_required")
    try:
        epoch = source_context_epoch(service)
        members = _members(service, scope)
        if members is None or len(members) > 256:
            return None
        if not members:
            return aggregate_digital_capacity(members=members, observations=())
        descriptors = service.provider_descriptors()
        accounts = getattr(service, "accounts", ())
        loans = getattr(service, "last_loans", ())
        if (type(descriptors) not in (list, tuple) or len(descriptors) > 256
                or type(accounts) not in (list, tuple) or len(accounts) > 256
                or type(loans) not in (list, tuple) or len(loans) > 10000):
            return None
        descriptors, accounts, loans = tuple(descriptors), tuple(accounts), tuple(loans)
        # last_loans is a navigation-dependent projection, not the global
        # inventory. Other owners must use the existing exact, local cache.
        active_owner = getattr(getattr(service, "current_identity", None), "identity_id", None)
        observations = []
        unavailable = set()
        for owner in sorted(members):
            rows = digital_loan_availability(service, owner, include_observed=False)
            if not rows:
                # The old producer cannot distinguish empty configuration
                # from unavailable configuration. Do not invent a zero.
                if not _no_lender_configured(service, owner, descriptors):
                    unavailable.add(owner)
                continue
            scoped = []
            for row in rows:
                candidates = [
                    a for a in accounts if type(a) is Account
                    and a.identity_id == owner and a.provider_id == row.provider_id
                    and a.credential_id == row.credential_id and a.unique_id == row.borrower_id
                ]
                declared = [
                    d for d in descriptors if type(d) is ProviderDescriptor and d.id == row.provider_id
                ]
                if (row.borrower_id is None or row.reason in ("scope_ambiguous", "provider_unverified")
                        or len(candidates) != 1 or len(declared) != 1):
                    observations.append(DigitalCapacityObservation(
                        owner, row.provider_id, row.credential_id, None,
                    ))
                    continue
                try:
                    bound = LoanInventoryScope.for_account(candidates[0], descriptor=declared[0])
                except ValueError:
                    observations.append(DigitalCapacityObservation(
                        owner, row.provider_id, row.credential_id, None,
                    ))
                    continue
                scoped.append((row, bound))
            keys = [set() for _ in scoped]
            stamps = [set() for _ in scoped]
            # Index only exact candidate coordinates; the canonical matcher
            # still validates every selected row and overlapping aliases veto.
            by_scope = {}
            for i, (_, bound) in enumerate(scoped):
                for borrower in {bound.account_id, bound.primary_account_alias} - {None}:
                    coords = (bound.identity_id, bound.provider_id, bound.credential_id, borrower)
                    by_scope.setdefault(coords, []).append(i)
            # Foreign owners use the exact non-mutating cache reader. The
            # active snapshot is not replaced or given an invented date.
            owner_loans = (loan_display_observations(service, owner)
                           if active_owner is not None and owner != active_owner and scoped
                           else tuple((loan, None) for loan in loans))
            if type(owner_loans) not in (tuple, list) or len(owner_loans) > 10000:
                owner_loans = ()
            for loan, stamp in owner_loans:
                if (type(loan) is not Loan or loan.medium != "digital" or loan.state != "active"
                        or type(loan.provider) is not str or not loan.provider
                        or type(loan.record_id) not in (str, type(None))):
                    continue
                coords = (loan.identity_id, loan.source_provider, loan.source_credential, loan.source_account_id)
                if any(type(part) is not str for part in coords):
                    continue
                matches = [i for i in by_scope.get(coords, ()) if _loan_matches_scope(loan, scoped[i][1])]
                if len(matches) == 1:
                    keys[matches[0]].add((loan.provider, loan.id, loan.record_id))
                    stamps[matches[0]].add(stamp)
            for (row, _), positive, dates in zip(scoped, keys, stamps):
                observations.append(DigitalCapacityObservation(
                    owner, row.provider_id, row.credential_id, row.borrower_id,
                    row.personal_ceiling, frozenset(positive) if positive else None,
                    next(iter(dates)) if len(dates) == 1 else None,
                ))
            if source_context_epoch(service) != epoch:
                return None
        if (_members(service, scope) != members or source_context_epoch(service) != epoch
                or getattr(getattr(service, "current_identity", None), "identity_id", None) != active_owner):
            return None
        return aggregate_digital_capacity(
            members=members, observations=observations,
            unavailable_profiles=frozenset(unavailable),
        )
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None
