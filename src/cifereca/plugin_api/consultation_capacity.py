"""#4747: additive presentation-only public consultation capacity facet."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class DigitalCapacityAccountView:
    label: str
    personal_ceiling: int | None
    observed_loans: int | None
    cached_at: int | None = None


@dataclass(frozen=True, slots=True)
class ConsultationCapacityView:
    scope_label: str
    profiles: int
    unavailable_profiles: int
    unresolved_connections: int
    accounts: tuple[DigitalCapacityAccountView, ...]
    personal_ceiling: int | None
    ceiling_accounts: int
    observed_loans: int | None
    observation_accounts: int


@runtime_checkable
class ConsultationCapacityReadBroker(Protocol):
    def consultation_loan_capacity(self, *, kind: str, key: str | None = None) -> ConsultationCapacityView | None: ...


@runtime_checkable
class UiConsultationCapacityHost(Protocol):
    def consultation_loan_capacity(self) -> ConsultationCapacityView | None: ...


def consultation_capacity_lines(view: ConsultationCapacityView | None) -> tuple[str, tuple[str, ...]]:
    """One shared presentation; no quota/eligibility inference from counts."""
    if type(view) is not ConsultationCapacityView:
        return ("Capacité numérique · données indisponibles · reste inconnu", ())
    prefix = "Capacité numérique · " + view.scope_label
    if not view.profiles:
        return (prefix + " · aucun profil dans cette vue", ())
    if not view.accounts and not view.unresolved_connections and not view.unavailable_profiles:
        return (prefix + " · aucun compte de prêt configuré", ())
    ceiling = "inconnus" if view.personal_ceiling is None else str(view.personal_ceiling)
    observed = "inconnus" if view.observed_loans is None else str(view.observed_loans)
    summary = (
        f"{prefix} · plafonds personnels indicatifs : {ceiling} "
        f"({view.ceiling_accounts}/{len(view.accounts)} comptes) · "
        f"prêts actifs observés : {observed} · reste inconnu"
    )
    if (view.unavailable_profiles or view.unresolved_connections
            or view.ceiling_accounts != len(view.accounts)
            or view.observation_accounts != len(view.accounts)):
        summary += " · sous-totaux, couverture incomplète"
    else:
        summary += " · exhaustivité non attestée"
    detail = [
        f"Couverture {'partielle' if view.observation_accounts else 'inconnue'} : "
        f"{view.observation_accounts}/{len(view.accounts)} comptes résolus avec prêts observés ; "
        f"{view.unresolved_connections} connexion(s) non résolue(s), "
        f"{view.unavailable_profiles} profil(s) indisponible(s). "
        "Date d'observation non attestée.",
        "Quota serveur : inconnu · reste théorique : non calculable · éligibilité non vérifiée.",
    ]
    for row in view.accounts:
        limit = "inconnu" if row.personal_ceiling is None else str(row.personal_ceiling)
        loans = "inconnus" if row.observed_loans is None else str(row.observed_loans)
        date = "date non attestée"
        if type(row.cached_at) is int and 0 < row.cached_at <= 4102444800:
            saved = datetime.fromtimestamp(row.cached_at, timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
            date = f"cache local enregistré le {saved} · date fournisseur non attestée"
        detail.append(f"{row.label} · plafond personnel : {limit} · prêts numériques observés : {loans} · couverture {'partielle' if row.observed_loans is not None else 'inconnue'} · {date} · reste inconnu")
    return summary, tuple(detail)
