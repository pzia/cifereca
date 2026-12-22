"""#8753: exact aggregate cover source, shared N2/N3 and revocation."""
from __future__ import annotations

import hashlib
import struct
import zlib
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca import epub_metadata
from cifereca.core.consultation_cover import (
    SelectedConsultationCover, loan_consultation_sources, recent_selected_cover,
)
from cifereca.core.consultation_inventory import read_inventory_observations
from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
from cifereca.core.loan_cover_fallback import canonical_loan_document_proof
from cifereca.core.loan_source_identity import loan_source_key
from cifereca.core.source_context import source_context_epoch
from cifereca.gui.consultation_cover import (
    bind_consultation_cover, consultation_cover_source,
)
from cifereca.gui.consultation_recent import read_consultation_recent
from cifereca.gui.cover_loader import CoverLoader
from cifereca.gui.document_cover_service import CoverSourceSnapshot, DocumentCoverService
from cifereca.gui.library_refresh import _library_scope
from cifereca.gui.local_cover_adapter import LocalCoverEvidenceAdapter
from cifereca.gui.recent_rows import project_recent_rows
from tests.test_core_library_placement_identity_scope import _service
from tests.test_core_p1_4979_exact_loan_cover import loan
from tests import test_epub_cover_contract

URL = "https://covers.example.org/physical-edition.png"


def valid_png():
    def chunk(kind, value):
        return (struct.pack(">I", len(value)) + kind + value
                + struct.pack(">I", zlib.crc32(kind + value)))
    header = struct.pack(">IIBBBBB", 24, 36, 8, 2, 0, 0, 0)
    pixels = (b"\x00" + bytes((180, 70, 30)) * 24) * 36
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


@pytest.fixture
def consultation_book(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(test_epub_cover_contract, "PNG", valid_png())
    service = _service(tmp_path)
    path = tmp_path / "library" / "alice" / "exact.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = test_epub_cover_contract._write_epub(path, epub3=True)
    digest = hashlib.sha256(raw).hexdigest()
    artifact = "sha256:" + digest
    meta = epub_metadata.inspect_epub(path)
    assert meta["epub_cover_status"] == "extracted"
    service.storage.artifact_put({
        "artifact_id": artifact, "sha256": digest, "size": len(raw),
        "media_format": "epub", "metadata": meta,
    })
    placement = service.storage.placement_put({
        "artifact_id": artifact, "path": str(path),
        "identity_id": "alice", "state": "present", "provider_id": "local",
        "source_item_id": "book",
    })
    service.storage.catalog_entry_put({
        "artifact_id": artifact, "placement_id": placement,
        "identity_id": "alice", "provider_id": "local", "item_id": "book",
        "title": "Exact cover", "local_state": "local", "media_format": "epub",
        "metadata": {},
    })
    service.select_identity("bob")
    physical = epub_metadata.cover_cache_dir() / meta["epub_cover"]["cache_name"]
    try:
        yield service, path, physical
    finally:
        service.close()


class Row:
    def __init__(self, *args):
        self.args = args
        self.key = args[0]


class ConsultationWindow(NS):
    """Weak-referenceable host, like the native MainWindow."""


def consultation_window(service):
    return ConsultationWindow(service=service, config=service.config,
              _library_all_profiles=True, _library_consultation_group=None,
              _identity_context_generation=0, _library_scope_generation=0,
              _recent_refresh_generation=1, _route_display_token=object())


def recent_fixture(window, row_factory=Row):
    scope = _library_scope(window)
    sources = {}
    items = read_consultation_recent(window.service, identity_id="bob",
                                    witness=scope, cover_sources=sources)
    rows, objects = project_recent_rows(items, row_factory=row_factory)
    row, = rows
    window._recent_objects = objects
    window._recent_loaded_scope = scope
    window._consultation_recent_cover_sources = (
        scope, 1, window.service._account_context_epoch, sources,
    )
    return row, items[0], sources


def physical_loan():
    item = loan(identity="alice", record="physical-edition")
    item.medium = "physical"
    item.thumbnail_url = URL
    return item


def loan_fixture(window, monkeypatch, row_factory=Row):
    from cifereca.gui import consultation_inventory as gui
    original = physical_loan()
    monkeypatch.setattr("cifereca.core.consultation_inventory.loan_display_rows",
                        lambda _, owner: (original,) if owner == "alice" else ())
    scope = _library_scope(window)
    sources = {}
    rows = read_inventory_observations(
        window.service, members=scope[6], viewer="bob", kind="loans",
        cover_sources=sources,
    )
    item, = rows
    state = {"scope": scope, "rows": rows, "visible": {},
             "cover_account_epoch": window.service._account_context_epoch,
             "cover_sources": sources}
    window._consultation_inventory_states = {"loans": state}
    captured = []
    window.loan_page = NS(show_rows=lambda rows, **_: captured.extend(rows))
    gui.render_inventory(window, "loans", row_factory=row_factory)
    row, = captured
    return row, item, original


def _open_n2(window):
    loader = CoverLoader(max_workers=2)
    window.covers = loader
    window.document_covers = DocumentCoverService(loader)
    window.local_cover_adapter = LocalCoverEvidenceAdapter()
    return loader


def _close_n2(window):
    window.local_cover_adapter.close()
    window.document_covers.close()
    window.covers.close()


def test_recent_aggregate_uses_exact_owner_packet_outside_dto_and_rejects_aba(
        consultation_book):
    service, _, physical = consultation_book
    window = consultation_window(service)
    physical.unlink()
    row, item, sources = recent_fixture(window)
    source = consultation_cover_source(window, row)
    assert source is sources[row.key][1]
    assert sources[row.key][0] is item
    assert source.scope.identity_id == "alice"
    assert source.scope == service.recent_acquisitions(identity_id="alice")[0][
        "_exact_local_cover_evidence"].scope
    assert not {"path", "thumbnail_url", "_exact_local_cover_evidence"} & item.keys()
    assert row.args[5] is None
    assert not hasattr(row, "_cover_local_evidence")

    loader = _open_n2(window)
    try:
        cover = Mock()
        assert bind_consultation_cover(window, row, cover, variant="list",
                                       current=lambda: True)
        assert cover.bind_document.call_args.args[1] == source.scope
        assert cover.bind_document.call_args.kwargs["cache_only"] is True
        guard = cover.bind_document.call_args.kwargs["is_current"]
        assert guard()

        done = Event()
        result = []
        def delivered(path):
            result.append(path)
            done.set()
        handle = window.document_covers.get_cover(
            source.scope, "detail", delivered, cache_only=True,
        )
        assert done.wait(8)
        assert result == [physical]
        assert handle.source_uri == physical.resolve().as_uri()
        assert loader.stats()["download_ok"] == 0
        assert loader.stats()["download_failed"] == 0
        window._library_scope_generation += 1
        window._library_all_profiles = False
        assert not guard()
        window._library_all_profiles = True
        window._library_scope_generation += 1
        assert not guard()  # equal members and key do not revive the source
        assert not bind_consultation_cover(window, row, cover, variant="detail",
                                           current=lambda: True)
    finally:
        _close_n2(window)


def test_recent_rejects_duplicate_and_group_excluded_cover(consultation_book, monkeypatch):
    service, _, _ = consultation_book
    window = consultation_window(service)
    scope = _library_scope(window)
    raw = service.recent_acquisitions(identity_id="alice")[0]
    reader = Mock(side_effect=lambda *, identity_id, limit=100:
                  [raw, dict(raw)] if identity_id == "alice" else [])
    monkeypatch.setattr(service, "recent_acquisitions", reader)
    sources = {}
    assert read_consultation_recent(service, identity_id="bob", witness=scope,
                                    cover_sources=sources) == []
    assert sources == {}
    only_bob = (*scope[:5], ConsultationScope(ConsultationKind.GROUP, "test-group"),
                frozenset({"bob"}))
    assert read_consultation_recent(service, identity_id="bob", witness=only_bob,
                                    cover_sources=sources) == []
    assert sources == {}
    assert reader.call_args.kwargs["identity_id"] == "bob"


def test_recent_selected_source_refuses_signed_raw_and_embedded_downgrade(consultation_book):
    service, _, _ = consultation_book
    raw = service.recent_acquisitions(identity_id="alice")[0]
    facts = raw["_exact_local_cover_evidence"]
    candidate_row = {**raw, "_exact_local_cover_evidence": None,
                     "thumbnail_url": URL,
                     "metadata": {"cover_resolution": {
                         "status": "selected", "tier": "catalog", "url": URL,
                         "source": "catalogue",
                     }}}
    selected = recent_selected_cover(candidate_row, owner="alice")
    assert type(selected) is SelectedConsultationCover
    assert selected.scope == facts.scope
    signed = URL + "?token=secret"
    assert recent_selected_cover(
        {**candidate_row, "thumbnail_url": signed, "metadata": {
            "cover_resolution": {"status": "selected", "tier": "catalog", "url": signed}}},
        owner="alice",
    ) is None
    assert recent_selected_cover({**candidate_row, "metadata": {}}, owner="alice") is None
    assert recent_selected_cover(candidate_row, owner="bob") is None

    window = consultation_window(service)
    _open_n2(window)
    try:
        document = window.local_cover_adapter.register(window.document_covers, facts)
        assert document == selected.scope
        # The N2 service itself guards the stronger proof, including after
        # the adapter's separately bounded registry has lost the old entry.
        with pytest.raises(ValueError):
            window.document_covers.register_consultation_selected(
                CoverSourceSnapshot(document, revision=999, candidates=(selected.candidate,)),
            )
        assert window.local_cover_adapter.register_consultation_selected(
            window.document_covers, selected,
        ) is None
    finally:
        _close_n2(window)


def test_loan_aggregate_same_owner_document_warm_only_and_replacement(
        consultation_book, monkeypatch):
    service, _, _ = consultation_book
    window = consultation_window(service)
    row, observation, original = loan_fixture(window, monkeypatch)
    source = consultation_cover_source(window, row)
    assert type(source) is SelectedConsultationCover
    assert source.scope.identity_id == "alice"
    assert source.scope.source_key == loan_source_key(original)
    assert source.candidate.url == URL
    assert row.args[5] is None and not hasattr(observation, "thumbnail_url")
    loader = _open_n2(window)
    try:
        cover = Mock()
        assert bind_consultation_cover(window, row, cover, variant="detail",
                                       current=lambda: True)
        doc = cover.bind_document.call_args.args[1]
        assert doc == source.scope
        guard = cover.bind_document.call_args.kwargs["is_current"]
        assert guard()
        received = []
        window.document_covers.get_cover(doc, "detail", received.append, cache_only=True)
        assert received == [None]  # cold remote image is not fetched
        cached = loader._path(URL)
        cached.write_bytes(valid_png())
        received.clear()
        window.document_covers.get_cover(doc, "detail", received.append, cache_only=True)
        assert received == [cached]
        assert loader.stats()["download_ok"] == 0
        assert loader.stats()["download_failed"] == 0
        from dataclasses import replace
        state = window._consultation_inventory_states["loans"]
        state["visible"][row.key] = replace(observation)
        assert not guard()
    finally:
        _close_n2(window)


def test_digital_loan_uses_exact_embedded_proof_without_join_by_title(
        consultation_book, monkeypatch):
    service, _, _ = consultation_book
    item = loan(identity="alice")
    row = service.library_entries(identity_id="alice", scan=False)[0]
    proof = canonical_loan_document_proof((
        "alice", item.source_provider, item.source_credential,
        item.source_account_id, item.record_id, "loan",
    ), row)
    assert proof is not None
    source_row = {**row, "_exact_loan_cover_proofs": [proof]}
    reader = Mock(return_value=[source_row])
    monkeypatch.setattr(service, "library_entries", reader)
    epoch = source_context_epoch(service)
    sources = loan_consultation_sources(service, (item,), owner="alice", epoch=epoch)
    assert sources[loan_source_key(item)] == row["_exact_local_cover_evidence"]
    reader.assert_called_once_with(identity_id="alice", scan=False)
    from dataclasses import replace
    unrelated = replace(item, record_id="unrelated")
    assert loan_source_key(unrelated) not in loan_consultation_sources(
        service, (unrelated,), owner="alice", epoch=epoch,
    )
