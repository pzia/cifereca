"""#4325: real public C across owners and documentary occurrence isolation."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.core.consultation_search import search_consultation_known
from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover
from cifereca.core.notice_c_local_origin_projection import VerifiedLocalPublicCLink
from cifereca.core import search_orchestration
from cifereca.gui.consultation_document_groups import (
    documentary_group_key, documentary_group_label, group_occurrences,
)
from cifereca.gui.consultation_search import consultation_search_current
from cifereca.gui.library_global_projection import global_library_display_rows
from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
from cifereca.storage import Storage
from tests.test_core_p0_6366_public_c_sqlite_source_search import persist, verified_public
from tests.test_core_p0_6366_real_search_notice_c_ingestion import public_row


def test_real_c_multi_owner_removes_only_exact_public_mirrors(tmp_path):
    db = Storage(tmp_path / "consultation.sqlite")
    try:
        public = verified_public(record_id="v1", revision_id="source-a", title="La forêt")
        admitted = persist(db, public)
        for owner in ("alice", "bob"):
            assert search_orchestration._mirror_remote_results(
                NS(storage=db), [public], identity_id=owner,
            ) == 1
        variant = public_row(record_id="v1", revision_id="source-b", title="La forêt")
        assert search_orchestration._mirror_remote_results(
            NS(storage=db), [variant], identity_id="bob",
        ) == 1
        def local(*, identity_id, scan):
            assert scan is False
            return [{"key": "artifact:local", "title": "La forêt",
                     "provider_id": "bnf", "item_id": "v1",
                     "identity_id": identity_id, "local": True, "state": "local",
                     "placement_id": "p-" + identity_id, "metadata": {}}]
        svc = NS(storage=db, catalog_entries=Mock(wraps=db.catalog_entries),
                 library_entries=Mock(side_effect=local),
                 identities=[NS(identity_id="alice"), NS(identity_id="bob")])
        own, foreign = search_consultation_known(
            svc, "forêt", "all", field="title",
            members=frozenset({"alice", "bob"}), viewer="alice",
        )
        public_rows = [row for row in own if row.get("source") == "notice_c_public"]
        assert len(public_rows) == 1
        assert public_rows[0]["_cover_document_ref"] == admitted.document
        assert public_rows[0]["identity_id"] == "alice"
        combined = own + [wrapper["entry"] for wrapper in foreign]
        assert {r.get("placement_id") for r in combined if r.get("local")} == {
            "p-alice", "p-bob",
        }
        mirrors = [r for r in combined if r.get("source") == "known_catalog" and not r.get("local")]
        assert len(mirrors) == 1
        assert mirrors[0]["identity_id"] == "bob"
        assert mirrors[0]["metadata"]["source_revision"] == "source-b"
        svc.catalog_entries.assert_called_once_with()
        assert db.entitlements() == [] and db.acquisitions() == []
    finally:
        db.close()


def _occurrence(owner, document, *, epoch=1, key="same", **extra):
    row = {"identity_id": owner, "key": key, "title": "Même titre",
           "artifact_id": "sha256:" + "a" * 64, "placement_id": "p-" + owner,
           "local": True, "state": "local", "metadata": {"secret": "private"},
           **extra}
    row["_public_canonical_document_link"] = VerifiedLocalPublicCLink(
        owner, row["artifact_id"], row["placement_id"], document, epoch,
        ("notice-c:v1:source",),
    )
    return row


def test_document_group_keeps_independent_placements_and_no_foreign_packet(tmp_path):
    db = Storage(tmp_path / "documents.sqlite")
    try:
        source = persist(db, verified_public(record_id="one", title="Même titre"))
        other = persist(db, verified_public(record_id="two", title="Même titre"))
        first = persist_exact_public_search_cover(db, source).document
        second = persist_exact_public_search_cover(db, other).document
        a = _occurrence("alice", first)
        noise = _occurrence("carol", second)
        b = _occurrence("bob", first)
        wrappers = [{"identity_id": row["identity_id"], "entry": row} for row in (a, noise, b)]
        shown = global_library_display_rows(wrappers, viewing_identity_id="alice")
        assert [row["identity_id"] for row in shown] == ["alice", "bob", "carol"]
        assert [row["placement_id"] for row in shown] == ["p-alice", "p-bob", "p-carol"]
        assert len({row["_library_ui_key"] for row in shown}) == 3
        assert documentary_group_label(shown[0]).endswith("1/2")
        assert documentary_group_label(shown[1]).endswith("2/2")
        assert not documentary_group_label(shown[2])
        assert "_public_canonical_document_link" not in shown[1]
        assert "secret" not in shown[1]["metadata"]
        assert "_consultation_document_group_size" not in a
        # Same title and SHA without the exact owner/placement proof cannot group.
        invalid = dict(b, placement_id="other-placement")
        assert documentary_group_key(invalid, owner="bob") is None
        # A newer epoch is not silently reconciled with an older receipt.
        newer = _occurrence("bob", first, epoch=2)
        assert not any(documentary_group_label(row) for row in group_occurrences([
            (a, documentary_group_key(a, owner="alice")),
            (newer, documentary_group_key(newer, owner="bob")),
        ]))
    finally:
        db.close()


def test_consultation_aba_rejects_same_members_with_new_generation():
    service = object()
    scope = ConsultationScope(ConsultationKind.ALL)
    before = (service, 0, "alice", 1, 7, scope, frozenset({"alice", "bob"}))
    after = (service, 0, "alice", 1, 9, scope, frozenset({"alice", "bob"}))
    window = NS(consultation_search_scope=after)
    assert not consultation_search_current(window, before)
    assert consultation_search_current(window, after)
