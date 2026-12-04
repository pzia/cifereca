"""Paris structured holdings and notice detail projection; no provider I/O."""
from __future__ import annotations
import uuid
from typing import Any
from cifereca.plugin_api import Holding, ItemDetail
from cifereca_paris_normalize_primitives import microsoft_date_to_iso, strip_html


def _holding_status(raw: dict[str, Any]) -> str:
    if raw.get("IsAvailable") and raw.get("IsLoanable") is not False:
        return "available"
    if not raw.get("IsAvailable") and raw.get("WhenBack"):
        return "borrowed"
    if raw.get("IsLoanable") is False:
        return "non-loanable"
    if raw.get("IsAvailable"):
        return "available"
    return "unavailable"


def normalize_holding(raw: dict[str, Any]) -> Holding:
    status = _holding_status(raw)
    labels = {"available": "Disponible", "borrowed": "Emprunté", "non-loanable": "Non empruntable", "unavailable": "Indisponible"}
    return Holding(
        id=str(raw.get("HoldingId") or raw.get("Barcode") or uuid.uuid4()),
        library=raw.get("HoldingPlace") or raw.get("Place") or raw.get("Site"),
        section=raw.get("Section"),
        location=raw.get("Localisation"),
        call_number=raw.get("Cote") or raw.get("AlternativeCote"),
        status=status,
        status_label=str(raw.get("Statut") or labels[status]),
        is_available=bool(raw.get("IsAvailable")),
        is_loanable=bool(raw.get("IsLoanable")),
        is_reservable=bool(raw.get("IsReservable")),
        reservations=int(raw.get("NbResa") or 0),
        due_at=microsoft_date_to_iso(raw.get("WhenBack")),
    )


def first_field(fields: dict[str, Any], key: str) -> str | None:
    value = fields.get(key)
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        for candidate in ("Value", "DisplayValue", "value"):
            if candidate in value:
                value = value[candidate]
                break
    return strip_html(value)


def normalize_item_detail(docbase: str, record_id: str, payload: dict[str, Any]) -> ItemDetail:
    d = payload.get("d") if isinstance(payload.get("d"), dict) else {}
    fields = d.get("fieldList") if isinstance(d.get("fieldList"), dict) else {}
    raw_holdings = d.get("Holdings") if isinstance(d.get("Holdings"), list) else []
    holdings = [normalize_holding(x) for x in raw_holdings if isinstance(x, dict)]
    item_holding = d.get("ItemHoldingsData") if isinstance(d.get("ItemHoldingsData"), dict) else {}
    display_holdings = holdings
    if docbase.upper() == "DILICOM":
        display_holdings = [h for h in holdings if h.library or h.location or h.call_number]
    basis = display_holdings or holdings
    # #4673: for digital Paris, catalogue stock/Availability=1 cannot
    # override a *negative* CanLoan from the same current holdings payload.
    # This is only an advisory snapshot, not permanent borrower entitlement.
    if docbase.upper() == "DILICOM" and item_holding.get("CanLoan") is False:
        status, label = "unavailable", "Prêt numérique non proposé dans cette réponse Paris"
    elif any(h.status == "available" for h in basis) or item_holding.get("Availability") == 1 or item_holding.get("CanLoan") is True:
        status, label = "available", item_holding.get("HoldingLabel") or "Disponible"
        # #8660: explicit PNB lending evidence is more precise than generic stock.
        # Preserve qualified supplier prose and never infer personal eligibility.
        if docbase.upper() == "DILICOM" and item_holding.get("CanLoan") is True and label == "Disponible":
            label = "Empruntable"
    elif any(h.status == "borrowed" for h in basis):
        status, label = "borrowed", item_holding.get("HoldingLabel") or "Emprunté"
    elif basis and all(h.status == "non-loanable" for h in basis):
        status, label = "non-loanable", item_holding.get("HoldingLabel") or "Non empruntable"
    else:
        status, label = "unavailable", item_holding.get("HoldingLabel") or "Indisponible"
    return ItemDetail(
        record_id=record_id,
        docbase=docbase,
        title=first_field(fields, "Title") or "Sans titre",
        author=first_field(fields, "Author_sort"),
        type=first_field(fields, "TypeOfDocument"),
        year=first_field(fields, "YearOfPublication"),
        thumbnail_url=first_field(fields, "ThumbMedium") or first_field(fields, "ThumbSmall"),
        availability_status=status,
        availability_label=str(label),
        holdings=display_holdings,
    )
