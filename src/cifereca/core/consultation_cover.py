"""Read-only cover projection for aggregate consultation (#8753).

The cover packets stay in a separate worker-side projection, not in the
shared bibliography. Reuse the exact owner N1 decisions, never a title/ISBN
join or an N3 hit as evidence.
"""
from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from sqlite3 import Error as StorageReadError

from .book_cover_projection import CoverDocumentScope, ResolvedBookCover
from .covers import CoverCandidate, candidate


@dataclass(frozen=True, slots=True, repr=False)
class SelectedConsultationCover:
    scope: CoverDocumentScope
    candidate: CoverCandidate


@dataclass(frozen=True, slots=True, repr=False)
class ConsultationPublicLoanCover:
    owner: str
    source_key: str
    document: CoverDocumentScope
    epoch: int
    account_epoch: int
    source_epoch: int


def _selected(decision):
    if (type(decision) is not ResolvedBookCover or decision.status != "selected"
            or decision.tier not in ("origin", "catalog")):
        return None
    proof = candidate(decision.uri, tier=decision.tier,
                      source=decision.source, evidence_id=decision.evidence_id)
    return SelectedConsultationCover(decision.scope, proof) if proof is not None else None


def recent_selected_cover(row, *, owner):
    """Reuse the N1 resolution on an already verified Core Recent row.

    The caller must be the owner-scoped recent_acquisitions worker. Its
    canonical Artifact+Placement, not the Recent UI key, owns the source.
    """
    if (type(row) is not dict or type(owner) is not str or not owner
            or row.get("identity_id") != owner
            or row.get("_library_view_owner") not in (None, owner)
            or row.get("_exact_local_cover_evidence") is not None
            or row.get("_public_canonical_cover_link") is not None):
        return None
    artifact = row.get("artifact_id")
    if (type(artifact) is not str or not artifact.startswith("sha256:")
            or len(artifact) != 71
            or any(c not in "0123456789abcdef" for c in artifact[7:])):
        return None
    from .book_cover_source_projection import project_verified_local_library_cover
    return _selected(project_verified_local_library_cover(
        {**row, "local": True, "key": "artifact:" + artifact},
        expected_identity_id=owner, revision=0, snapshot_complete=True,
    ))


def loan_consultation_sources(service, rows, *, owner, epoch):
    """Bounded cache-only enrichment of the native owner's loan inventory."""
    from ..models import Loan
    from .book_cover_source_projection import project_exact_loan_cover
    from .loan_cover_evidence import exact_attested_loan_epub_cover
    from .loan_cover_fallback import materialized_loan_cover_rows
    from .loan_source_identity import loan_source_key
    from .notice_c_borrower_public_projection import (
        attach_borrower_public_c, borrower_public_c_descriptors,
        borrower_public_c_receipt,
    )
    from .source_context import source_context_epoch

    if (type(rows) is not tuple or len(rows) > 2048
            or source_context_epoch(service) != epoch):
        return {}
    # C receipts may enrich the worker copy, never the source/action object.
    loans = [copy(row) for row in rows
             if type(row) is Loan and row.identity_id == owner]
    if not loans:
        return {}
    account_epoch = getattr(service, "_account_context_epoch", None)
    library = ()
    library_complete = False
    try:
        reader = getattr(service, "library_entries", None)
        if callable(reader):
            raw = reader(identity_id=owner, scan=False)
            if type(raw) in (list, tuple) and len(raw) <= 10000:
                library = materialized_loan_cover_rows(raw)
                library_complete = (len(library) == len(raw)
                                    and all(type(row) is dict for row in library))
                if not library_complete:
                    library = ()
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError, StorageReadError):
        pass
    storage = getattr(service, "storage", None)
    if storage is not None and type(account_epoch) is int and account_epoch >= 0:
        try:
            attach_borrower_public_c(
                storage, loans, identity_id=owner, account_epoch=account_epoch,
                source_epoch=epoch, descriptors=borrower_public_c_descriptors(
                    service, source_epoch=epoch,
                ),
            )
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError, StorageReadError):
            pass
    out = {}
    for loan in loans:
        # The original direct supplier image is independently attested.
        # An unavailable Library read is NOT a negative local proof; do not
        # replace a potentially stronger digital source in that case.
        if not library_complete and loan.medium == "digital":
            continue
        decision = project_exact_loan_cover(
            loan, library, revision=0, snapshot_complete=True,
        )
        if decision is None:
            continue
        key = loan_source_key(loan)
        # Follow the same priority as loan_embedded_cover_for_host: the
        # exact Core Placement packet can establish the embedded source even
        # when the older URL-based N1 decision has no cached embedded image.
        if decision.status == "ambiguous" and decision.tier == "embedded":
            continue
        source = exact_attested_loan_epub_cover(loan, library)
        if source is not None:
            out[key] = source
            continue
        if decision.status == "selected":
            source = _selected(decision)
        elif decision.status == "missing":
            receipt = borrower_public_c_receipt(
                loan, identity_id=owner, account_epoch=account_epoch,
                source_epoch=epoch,
            ) if type(account_epoch) is int else None
            # Retain only the validated public document and exact occurrence,
            # not the receipt's original private Loan or any provider URL.
            source = ConsultationPublicLoanCover(
                owner, key, receipt.document, receipt.epoch,
                receipt.account_epoch, receipt.source_epoch,
            ) if receipt is not None else None
        else:
            source = None
        if source is not None:
            out[key] = source
    if (source_context_epoch(service) != epoch
            or getattr(service, "_account_context_epoch", None) != account_epoch):
        return {}
    return out
