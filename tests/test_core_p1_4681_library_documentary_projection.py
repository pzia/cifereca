"""#4681: exact local-origin C labels, no extra per-book query or rights."""
from types import SimpleNamespace as NS

import pytest

from cifereca.brokers import MetadataBrokerImpl
from cifereca.plugin_api import LibraryDocumentaryReadBroker
from cifereca.services import LibraryService
from cifereca.core import library_projection
from cifereca.core.notice_c_local_origin_projection import project_local_origin_public_c
from cifereca.core.notice_c_cover_index import (
    persist_exact_public_search_cover, persist_consolidated_cover_source,
)
from cifereca.storage import Storage
from tests.test_core_p0_6366_library_recent_public_c import (
    _real_origins, _views, A_URL, B_URL,
)
from tests.test_core_p0_6366_public_c_sqlite_source_search import persist, verified_public


def _source(db, provider, record, url, *, themes, series="Série commune"):
    row = verified_public(source_provider=provider, record_id=record,
                          title="Un ouvrage commun", thumbnail_url=url)
    row.metadata = {
        "keywords": themes, "awards": ["Prix hors affinité"],
        "series": [series], "bibliography_evidence": {
            "series": {"source": provider + ".fixture", "source_field": "Search.series",
                       "scope": row.scenario, "confidence": "linked_search_relation",
                       "freshness": "search_response"},
        },
    }
    return persist(db, row, at=100)


def test_same_existing_projector_concordant_labels_even_with_n1(tmp_path, monkeypatch):
    db = Storage(tmp_path / "labels.sqlite")
    try:
        a, _, path = _real_origins(db, tmp_path)
        first = _source(db, "seller-a", "edition-a", A_URL, themes=["Cosmos", "Astronomie"])
        second = _source(db, "seller-b", "edition-b", B_URL, themes=["Cosmos", "Cuisine"])
        persist_exact_public_search_cover(db, first)
        persist_exact_public_search_cover(db, second)
        for src, name in ((first, "a"), (second, "b")):
            persist_consolidated_cover_source(
                db, canonical_edition_id="edition:documentary-labels",
                source=src, relation_proof_id="strong:fixture:" + name,
            )
        row, _ = _views(db, a.artifact_id, a.placement_id, path)
        row["metadata"] = {"subjects": ["Natif"]}
        embedded = object()
        row["_exact_local_cover_evidence"] = embedded
        original = library_projection._read_provider_origin_coordinates
        reads = []

        def observed(*args, **kwargs):
            reads.append(kwargs)
            return original(*args, **kwargs)

        monkeypatch.setattr(library_projection, "_read_provider_origin_coordinates", observed)
        project_local_origin_public_c(db, [row], identity_id="A")
        assert "public_documentary" not in row
        assert reads == []
        project_local_origin_public_c(db, [row], identity_id="A",
                                      include_public_documentary=True)
        assert row["public_documentary"] == {
            "subjects": ("Cosmos",), "series": ("Série commune",),
        }
        assert row["metadata"] == {"subjects": ["Natif"]}
        assert row["_exact_local_cover_evidence"] is embedded
        assert "_public_canonical_cover_link" not in row
        assert "_public_canonical_document_link" not in row
        assert reads == [{"identity_id": "A", "with_kind": True}]
        assert db.entitlements() == [] and db.acquisitions() == []
        # Repeated projection must revoke stale public facts on a bad scope.
        row["_library_view_owner"] = "B"
        project_local_origin_public_c(db, [row], identity_id="A",
                                      include_public_documentary=True)
        assert "public_documentary" not in row
        assert row["_exact_local_cover_evidence"] is embedded
    finally:
        db.close()


def test_no_foreign_origin_or_absent_placement_can_supply_labels(tmp_path):
    db = Storage(tmp_path / "foreign-labels.sqlite")
    try:
        a, b, path = _real_origins(db, tmp_path, separate_owners=True)
        first = _source(db, "seller-a", "edition-a", A_URL, themes=["Cosmos"])
        second = _source(db, "seller-b", "edition-b", B_URL, themes=["Cuisine"])
        for src, name in ((first, "a"), (second, "b")):
            persist_consolidated_cover_source(
                db, canonical_edition_id="edition:foreign-labels",
                source=src, relation_proof_id="strong:fixture:" + name,
            )
        row, _ = _views(db, a.artifact_id, a.placement_id, path)
        project_local_origin_public_c(db, [row], identity_id="A",
                                      include_public_documentary=True)
        assert "public_documentary" not in row
        persist_exact_public_search_cover(db, first)
        project_local_origin_public_c(db, [row], identity_id="A",
                                      include_public_documentary=True)
        assert row["public_documentary"]["subjects"] == ("Cosmos",)
        row["placement_id"] = b.placement_id
        project_local_origin_public_c(db, [row], identity_id="A",
                                      include_public_documentary=True)
        assert "public_documentary" not in row
        assert db.entitlements() == [] and db.acquisitions() == []
    finally:
        db.close()


def test_public_optional_broker_pins_identity_and_preserves_legacy_call(monkeypatch):
    service = LibraryService.__new__(LibraryService)
    service.current_identity = NS(identity_id="B")
    calls = []

    def worker(host, *, identity_id, scan, logger, **options):
        assert host is service and scan is False
        calls.append((identity_id, options))
        return [{"identity_id": identity_id}]

    monkeypatch.setattr(library_projection, "library_entries", worker)
    broker = MetadataBrokerImpl(service)
    assert isinstance(broker, LibraryDocumentaryReadBroker)
    assert broker.library_entries(identity_id="A") == [{"identity_id": "A"}]
    assert broker.library_documentary_entries(identity_id="A") == [{"identity_id": "A"}]
    assert calls == [("A", {}), ("A", {"include_public_documentary": True})]
    assert service.current_identity.identity_id == "B"


@pytest.mark.parametrize("bad", [None, "", " A", "A\n", False, 1, "x" * 257])
def test_bad_public_scope_rejected_before_projection(bad):
    broker = MetadataBrokerImpl(NS(library_documentary_entries=lambda **kw: pytest.fail("read")))
    with pytest.raises(ValueError, match="identity_id_required"):
        broker.library_documentary_entries(identity_id=bad)


def test_documentary_facade_cannot_scan_or_infer_gtk_profile(monkeypatch):
    host = LibraryService.__new__(LibraryService)
    host.current_identity = NS(identity_id="B")
    monkeypatch.setattr(library_projection, "library_entries",
                        lambda *a, **kw: pytest.fail("unexpected worker"))
    for options in ({"identity_id": "A", "scan": True}, {},
                    {"identity_id": "A", "include_public_documentary": 1}):
        with pytest.raises(TypeError):
            host.library_documentary_entries(**options)
    for identity_id in (None, "", " A", "A\n", False, 1, "x" * 257):
        with pytest.raises(ValueError, match="identity_id_required"):
            host.library_documentary_entries(identity_id=identity_id)


def test_public_documentary_missing_vs_divergent_labels():
    # The helper consumes only already validated native source declarations.
    from cifereca.core.notice_c_local_origin_projection import _documentary_labels
    from cifereca.core.public_search_projection import PublicClassification

    def member(labels=None, series=None):
        return NS(visibility="public", public_bibliography=NS(
            classification=None if labels is None else PublicClassification(
                entries=(("themes", tuple(labels)),),
            ),
            series_relation=None if series is None else NS(label=series),
        ))

    first = member(["Cosmos"], "Série A")
    absent = member()
    divergent = member(["Cuisine"], "Série B")
    assert _documentary_labels(NS(sources=(first, absent))) == {
        "subjects": ("Cosmos",), "series": ("Série A",),
    }
    assert _documentary_labels(NS(sources=(first, divergent))) == {}
    assert _documentary_labels(NS(sources=(divergent, first))) == {}


def test_malformed_n1_row_cannot_interrupt_a_valid_documentary_projection(tmp_path):
    db = Storage(tmp_path / "malformed.sqlite")
    try:
        a, _, path = _real_origins(db, tmp_path)
        first = _source(db, "seller-a", "edition-a", A_URL, themes=["Cosmos"])
        persist_exact_public_search_cover(db, first)
        row, _ = _views(db, a.artifact_id, a.placement_id, path)
        malformed = {**row, "placement_id": [], "_exact_local_cover_evidence": object(),
                     "public_documentary": {"subjects": ("ancien",)}}
        project_local_origin_public_c(db, [malformed, row], identity_id="A",
                                      include_public_documentary=True)
        assert "public_documentary" not in malformed
        assert row["public_documentary"]["subjects"] == ("Cosmos",)
    finally:
        db.close()
