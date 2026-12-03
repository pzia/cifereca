"""Compatibility facade for Paris normalization; loans/history remain here."""
from __future__ import annotations
import uuid
from typing import Any
from cifereca.plugin_api import HistoryItem, Loan
from cifereca_paris_normalize_primitives import (
    DATE_RE, TAG_RE, IMG_RE, microsoft_date_to_iso, strip_html, first_image_url,
)
from cifereca_paris_scraping_catalogue import normalize_search_result
from cifereca_paris_scraping_details import _holding_status, normalize_holding, first_field, normalize_item_detail


def normalize_loan(raw: dict[str, Any], provider: str) -> Loan:
    additional = raw.get("AdditionalProperties") if isinstance(raw.get("AdditionalProperties"), dict) else {}
    ident = str(raw.get("Id") or raw.get("HoldingId") or f"{provider}:{raw.get('RecordId') or raw.get('Title') or uuid.uuid4()}")
    return Loan(
        id=ident,
        provider=provider,  # type: ignore[arg-type]
        medium="digital" if provider == "DILICOM" else "physical",
        record_id=str(raw["RecordId"]) if raw.get("RecordId") is not None else None,
        title=str(raw.get("Title") or "Sans titre"),
        thumbnail_url=raw.get("ThumbnailUrl") or raw.get("DefaultThumbnailUrl"),
        document_type=raw.get("TypeOfDocument"),
        due_at=microsoft_date_to_iso(raw.get("WhenBack")),
        library=raw.get("Location"),
        barcode=raw.get("Barcode") or additional.get("Barcode"),
        state=raw.get("State"),
        is_late=bool(raw.get("IsLate")),
        is_soon_late=bool(raw.get("IsSoonLate")),
        renewable=bool(raw.get("CanRenew")),
        cannot_renew_reason=raw.get("CannotRenewReason"),
        can_return=bool(additional.get("CanReturn")),
        access_medium=additional.get("AccessMedium"),
        has_been_renewed=bool(additional.get("HasBeenRenewed")),
        ebook_url=additional.get("EbookUrl"),
        raw=raw,
    )


def normalize_history(raw: dict[str, Any], provider: str) -> HistoryItem:
    additional = raw.get("AdditionalProperties") if isinstance(raw.get("AdditionalProperties"), dict) else {}
    borrowed = microsoft_date_to_iso(raw.get("LoanDate"))
    returned = microsoft_date_to_iso(raw.get("HandingDate"))
    stable = raw.get("HoldingId") or raw.get("RecordId") or raw.get("Title") or uuid.uuid4()
    return HistoryItem(
        id=f"{provider}:{stable}:{borrowed or returned or ''}",
        provider=provider,  # type: ignore[arg-type]
        medium="digital" if provider == "DILICOM" else "physical",
        record_id=str(raw["RecordId"]) if raw.get("RecordId") is not None else None,
        title=str(raw.get("Title") or "Sans titre"),
        author=str(additional.get("Auteur")) if additional.get("Auteur") is not None else None,
        year=str(additional.get("Annee")) if additional.get("Annee") is not None else None,
        # Keep Syracuse's generic document-type image separate so linked-account
        # history can try to resolve the real catalogue cover first.
        thumbnail_url=raw.get("ThumbnailUrl"),
        default_thumbnail_url=raw.get("DefaultThumbnailUrl"),
        document_type=raw.get("TypeOfDocument"),
        borrowed_at=borrowed,
        returned_at=returned,
    )
