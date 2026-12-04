"""#4325 final receipt: real local publication, four rights, and Sync delivery.

All provider observations are synthetic. SQLite, canonical publication,
LibraryService projections and the opening-sync callback are production code.
No provider transport, new cover authority or GTK timing claim.
"""
from types import SimpleNamespace as NS

from cifereca.core.notice_c_cover_index import persist_consolidated_cover_source
from cifereca.gui.consultation_document_groups import documentary_cards
from cifereca.gui.library_global_projection import global_library_display_rows
from tests.test_core_library_placement_identity_scope import _service
from tests.test_core_p0_3171_atomic_publication_v14 import (
    BYTES, new_source, publish, register,
)
from tests.test_core_p0_6366_library_recent_public_c import _source, A_URL, B_URL
from tests.test_core_ui_1132_opening_sync_close_gate import _method
from tests.test_core_ui_identity_async_recent import _harness


OWNERS = ("alice", "bob")
PROVIDERS = ("seller-a", "seller-b")
COORDINATES = tuple((owner, provider) for owner in OWNERS for provider in PROVIDERS)


def _publish_possession(service, tmp_path, owner, provider):
    db = service.storage
    credential = f"card-{owner}-{provider}"
    account = f"buyer-{owner}-{provider}"
    edition = f"edition-{provider}"
    key, observation = new_source(
        owner, provider=provider, credential=credential, account=account,
        edition=edition, right=f"right-{owner}-{provider}",
    )
    register(db, owner, provider, credential, account=account)
    root = tmp_path / "library"
    path = root / owner / "book.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(BYTES)
    result = publish(db, root, path, key, observation)
    # A completed delivery is not itself an entitlement. Exercise the
    # separately persisted positive provider right, as the Library does.
    db.entitlement_put({
        "identity_id": owner, "provider_id": provider,
        "credential_id": credential, "account_id": account,
        "item_id": edition, "entitlement_type": "owned", "state": "active",
        "metadata": {"title": "Un ouvrage commun"},
    })
    return result


def _seed(service, tmp_path, *, complete):
    canonical = None
    for provider, url in zip(PROVIDERS, (A_URL, B_URL)):
        source = _source(service.storage, provider, f"edition-{provider}", url)
        canonical = persist_consolidated_cover_source(
            service.storage, canonical_edition_id="edition:4325-two-sources",
            source=source, relation_proof_id=f"strong:fixture:{provider}",
        )
    published = [
        _publish_possession(service, tmp_path, owner, provider)
        for owner, provider in (COORDINATES if complete else COORDINATES[:-1])
    ]
    assert len({p.artifact_id for p in published}) == 1
    assert len({p.source_reference_id for p in published}) == len(published)
    assert len({p.placement_id for p in published}) == 2
    assert len(canonical.sources) == 2
    return canonical


def _assert_complete_card(rows):
    assert len(rows) == 2
    card, = documentary_cards(rows)
    assert len(card) == 2
    assert {row["identity_id"] for row in card} == set(OWNERS)
    assert all(row["local"] for row in card)
    assert len({row["placement_id"] for row in card}) == 2
    rights = []
    references = set()
    for row in card:
        owner = row["identity_id"]
        assert all(p["identity_id"] == owner for p in row["placements"])
        assert len(row["possessions"]) == 2
        for right in row["possessions"]:
            assert right["identity_id"] == owner
            assert right["state"] == "active"
            rights.append(right)
        references.update(
            (ref["identity_id"], ref["provider_id"])
            for ref in row["source_refs"] if ref["provider_id"] in PROVIDERS
        )
    assert references == set(COORDINATES)
    assert {(p["identity_id"], p["provider_id"]) for p in rights} == set(COORDINATES)
    assert all(p["entitlement_id"] for p in rights)
    assert len({p["entitlement_id"] for p in rights}) == 4


def test_canonical_two_profiles_two_providers_four_possessions(tmp_path):
    service = _service(tmp_path)
    try:
        canonical = _seed(service, tmp_path, complete=True)
        wrappers = service.library_entries_all_profiles()
        assert len(wrappers) == 2
        for wrapper in wrappers:
            row = wrapper["entry"]
            proof = row.get("_public_canonical_document_link") or row.get(
                "_public_canonical_cover_link"
            )
            assert proof is not None
            assert proof.identity_id == wrapper["identity_id"]
            assert proof.document == canonical.document
            assert proof.epoch == canonical.epoch
            assert len(proof.source_refs) == 2
        before = service.storage.entitlements()
        shown = global_library_display_rows(wrappers, viewing_identity_id="alice")
        _assert_complete_card(shown)
        assert service.storage.entitlements() == before
    finally:
        service.close()


def test_opening_sync_commit_refreshes_ensemble_and_retires_old_snapshot(tmp_path):
    service = _service(tmp_path)
    try:
        _seed(service, tmp_path, complete=False)
        host = _harness()
        host._library_all_profiles = True
        host.service.current_identity = NS(identity_id="alice")
        host.service.identities = [NS(identity_id=owner) for owner in OWNERS]
        host.service.library_entries_all_profiles = service.library_entries_all_profiles
        host.service.last_loans = []
        host._render_dashboard = lambda: None
        host._populate_loans = lambda _: None
        host._activity_result = lambda *args, **kwargs: None
        calls = []

        def opening_sync(**_kwargs):
            calls.append("commit")
            _publish_possession(service, tmp_path, *COORDINATES[-1])
            return {
                "identities": [{"status": "success", "new_acquisitions": 1}],
                "catalog_mirror": {"status": "inventory_only"},
            }

        host.service.opening_sync = opening_sync
        host.refresh_library()
        old = host.runner.requests[-1]
        old_rows = old.work()
        assert sum(len(row["possessions"]) for row in old_rows) == 3
        assert len(documentary_cards(old_rows)) == 2

        # Run the actual opening Sync worker and completion, with only the
        # transport replaced by a durable local publication.
        start, _scheduled = _method()
        start(host)
        opening = host.runner.requests[-1]
        assert opening is not old
        opening.ok(opening.work(lambda _: None))
        assert calls == ["commit"]
        assert host.library_shown == []
        old.ok(old_rows)
        assert host.library_shown == []
        fresh = host.runner.requests[-1]
        assert fresh is not old and fresh is not opening
        fresh.ok(fresh.work())
        assert len(host.library_shown) == 1
        _assert_complete_card(host.library_shown[0])
        assert host._library_all_profiles is True
        assert host.service.current_identity.identity_id == "alice"
        assert not host._library_refresh_pending
        assert calls == ["commit"]
    finally:
        service.close()
