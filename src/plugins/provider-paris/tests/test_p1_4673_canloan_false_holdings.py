"""#4673: catalogue stock is not personal PNB loan eligibility.

Pure normalization fixture, no HTTP, loan POST, catalogue GET or session.
"""
from cifereca_paris_normalize import normalize_item_detail


def payload(*, can_loan=None, availability=1, explicit=True):
    holdings = {"Availability": availability, "HoldingLabel": "Disponible"}
    if explicit:
        holdings["CanLoan"] = can_loan
    return {"d": {"ItemHoldingsData": holdings, "fieldList": {"Title": ["Essai"]}}}


def test_explicit_negative_digital_canloan_beats_available_catalogue_stock():
    detail = normalize_item_detail("DILICOM", "same-edition", payload(can_loan=False))
    assert detail.availability_status == "unavailable"
    assert "non proposé" in detail.availability_label
    assert detail.availability_label != "Disponible"


def test_positive_and_missing_digital_canloan_are_not_automatically_denied():
    positive = normalize_item_detail("DILICOM", "same-edition", payload(can_loan=True))
    missing = normalize_item_detail("DILICOM", "same-edition", payload(explicit=False))
    for detail in (positive, missing):
        assert detail.availability_status == "available"
        # Supplier stock still cannot grant a personal borrow right.


def test_non_digital_stock_not_conflated_with_pnb_personal_canloan():
    physical = normalize_item_detail("CATALOGUE", "same-edition", payload(can_loan=False))
    assert physical.availability_status == "available"


def test_no_positive_stock_is_not_promoted_without_canloan():
    detail = normalize_item_detail(
        "DILICOM", "same-edition", payload(can_loan=None, availability=0)
    )
    assert detail.availability_status != "available"


def test_8660_explicit_pnb_offer_is_not_masked_by_generic_holding_label():
    # Minimal synthetic replay of the field combination observed on 04/12.
    from types import SimpleNamespace
    from cifereca.models import SearchResult
    from cifereca.core.search_orchestration import availability_display_label
    from cifereca.gui.detail_model import (
        catalogue_availability_label, compact_availability_label,
        search_detail_borrow_action_candidate,
    )

    raw = payload(can_loan=True)
    raw["d"]["Holdings"] = [{"IsAvailable": True, "IsLoanable": False}]
    detail = normalize_item_detail("DILICOM", "same-edition", raw)
    row = SearchResult(
        id="DILICOM:same-edition", record_id="same-edition", docbase="DILICOM",
        medium="digital", title="Essai", author=None, type="Livre numérique",
        format=None, publisher=None, published_at=None, description=None,
        thumbnail_url=None, friendly_url=None, scenario="EBOOKS",
        source_provider="paris", source_credential="synthetic", metadata={},
    )
    host = SimpleNamespace(can_direct_download=lambda _: False)
    label = compact_availability_label(availability_display_label(host, row, detail))
    assert detail.availability_status == "available"
    assert label == "Empruntable"
    assert search_detail_borrow_action_candidate(row, label) is True
    assert catalogue_availability_label(row, label) == (
        "Empruntable selon le catalogue · compte non vérifié"
    )
    # A public read-only projection must not become a private borrow candidate.
    row.metadata = {"catalogue_access": "shared_read_only"}
    public_label = compact_availability_label(availability_display_label(host, row, detail))
    assert not search_detail_borrow_action_candidate(row, public_label)


def test_8660_only_explicit_positive_digital_evidence_changes_generic_label():
    for value in (None, False, 1, "true"):
        detail = normalize_item_detail("DILICOM", "same-edition", payload(can_loan=value))
        assert detail.availability_label != "Empruntable"
    missing = normalize_item_detail("DILICOM", "same-edition", payload(explicit=False))
    assert missing.availability_label == "Disponible"
    physical = normalize_item_detail("SYRACUSE", "same-edition", payload(can_loan=True))
    assert physical.availability_label == "Disponible"
    qualified = payload(can_loan=True)
    qualified["d"]["ItemHoldingsData"]["HoldingLabel"] = "Disponible sous condition"
    detail = normalize_item_detail("DILICOM", "same-edition", qualified)
    assert detail.availability_label == "Disponible sous condition"
