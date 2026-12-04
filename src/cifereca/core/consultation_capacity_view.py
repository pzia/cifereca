"""#4747: public, inert display projection of the canonical local read."""
from __future__ import annotations

from ..plugin_api.consultation_capacity import ConsultationCapacityView, DigitalCapacityAccountView
from ..plugin_api.digital_loan_availability import _public_label
from ..models import Account
from .consultation_scope import ConsultationKind, ConsultationScope
from .consultation_capacity_read import read_consultation_loan_capacity
from .source_context import source_context_epoch


def _label(value, fallback):
    return value if _public_label(value) and value else fallback


def consultation_capacity_view(service, *, kind, key=None):
    if type(kind) is not str:
        return None
    try:
        scope = ConsultationScope(ConsultationKind(kind), key)
        epoch = source_context_epoch(service)
        result = read_consultation_loan_capacity(service, scope)
        if result is None:
            return None
        roster = {p.identity_id: p for p in service.identities}
        profiles = {owner: _label(getattr(roster[owner], "label", None), f"Profil {i}")
                    for i, owner in enumerate(sorted(result.members), 1)}
        groups = service.config.consultation_groups() if scope.kind is ConsultationKind.GROUP else {}
        if scope.kind is ConsultationKind.ALL:
            title = "Ensemble"
        elif scope.kind is ConsultationKind.GROUP:
            title = "Groupe : " + _label(groups[key].name, "Groupe")
        else:
            title = profiles[key]
        descriptors = service.provider_descriptors()
        names = {d.id.lower(): _label(d.display_name, "Fournisseur")
                 for d in descriptors if type(getattr(d, "id", None)) is str}
        accounts = []
        connection_numbers = {}
        borrower_numbers = {}
        for row in result.accounts:
            coords = (row.provider, row.credential)
            if coords not in connection_numbers:
                connection_numbers[coords] = 1 + sum(p == row.provider for p, _ in connection_numbers)
            borrower_numbers[coords] = borrower_numbers.get(coords, 0) + 1
            matching = [
                account for account in service.accounts
                if type(account) is Account and account.identity_id in row.owners
                and account.provider_id.lower() == row.provider
                and account.credential_id == row.credential and account.unique_id == row.borrower
            ]
            borrower = ("Compte principal" if matching and all(a.is_primary is True for a in matching)
                        else f"Compte {borrower_numbers[coords]}")
            if len(matching) == 1:
                name = _label(matching[0].display_name, "")
                if name:
                    borrower += " · " + name
            label = (" / ".join(profiles[o] for o in sorted(row.owners))
                     + " · " + names.get(row.provider, "Fournisseur")
                     + f" · Connexion {connection_numbers[coords]} · " + borrower)
            accounts.append(DigitalCapacityAccountView(label, row.personal_ceiling, row.observed_loans, row.cached_at))
        if source_context_epoch(service) != epoch:
            return None
        # The UI host additionally fences scope generations, including ABA.
        return ConsultationCapacityView(
            title, len(result.members), len(result.unavailable_profiles),
            result.unresolved_connections, tuple(accounts), result.personal_ceiling,
            result.ceiling_accounts, result.observed_loans, result.observation_accounts,
        )
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None
