"""#8776: synthetic legacy/canonical pair through adoption and canonical dedup."""
import json

from cifereca.core.canonical_legacy_adoption import adopt_verified_legacy_placement
from cifereca.core.canonical_dedup_supervisor import supervise_canonical_duplicate
from cifereca.core.canonical_placement_inventory import read_canonical_placement_inventory
from cifereca.core.library_organizer_inventory import project_organizer_inventory
from cifereca.locking import InterProcessLock
from tests.test_core_p0_3171_atomic_publication_v14 import BYTES, store
from tests.test_core_p0_3185_canonical_backup_relink import rig, backup
from tests.test_core_p0_3185_legacy_scope_review import _mark_legacy
from tests.test_core_p0_3719_prepare_duplicate import _catalogue, _journal


def _adopt(rig, *, action="preview", confirmed=False, lock=None, token=""):
    storage, root, _paths, pubs, _lock_path = rig
    return adopt_verified_legacy_placement(
        storage, library_root=root,
        candidate_placement_id=pubs[1].placement_id,
        keeper_placement_id=pubs[0].placement_id,
        action=action, confirmed=confirmed, shared_lock=lock,
        expected_review_token=token,
    )


def _dedup(rig, *, action="commit"):
    storage, root, _paths, pubs, lock_path = rig
    with InterProcessLock(lock_path) as lock:
        return supervise_canonical_duplicate(
            storage, library_root=root,
            candidate_placement_id=pubs[1].placement_id,
            keeper_placement_id=pubs[0].placement_id,
            action=action, confirmed=True, shared_lock=lock,
        )


def _legacy_journal(rig):
    storage, _root, paths, pubs, _lock = rig
    raw = json.dumps({"legacy_status": "complete", "path": str(paths[1])})
    with storage._lock, storage._connect() as db:
        db.execute(
            "INSERT INTO acquisition_ledger("
            "acquisition_id,provider_id,credential_id,account_id,item_id,"
            "identity_id,status,artifact_id,metadata_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("legacy-history", "seller-b", "card-b", "historical-account",
             "book", "A", "complete", pubs[1].artifact_id, raw, 1, 1),
        )
    return raw


def test_historical_pair_is_counted_then_adopted_and_retired(rig):
    storage, root, paths, pubs, lock_path = rig
    _mark_legacy(rig)
    _catalogue(rig)
    backup(rig, account="historical-account")
    historical_raw = _legacy_journal(rig)

    inventory = read_canonical_placement_inventory(storage, identity_id="A")
    group = next(g for g in inventory.groups if g.artifact_id == pubs[1].artifact_id)
    assert (group.status, group.reason) == ("candidate_review", "legacy_adoption_required")
    summary, groups = project_organizer_inventory(
        inventory, view="keeper", local_rename=lambda _group: False, max_copies=8,
    )
    assert summary.keeper_candidates == 1
    assert summary.blocked_groups == 0
    assert groups == (group,)

    with storage._lock, storage._connect() as db:
        origins_before = db.execute(
            "SELECT origin_link_id,evidence_ref FROM origin_links ORDER BY origin_link_id"
        ).fetchall()
    preview = _adopt(rig)
    assert preview.status == "review_required"
    assert preview.reason == "verified_pair_source_scope"
    assert preview.completed_path_receipts == 0
    assert preview.backup_references == 1
    with InterProcessLock(lock_path) as lock:
        adopted = _adopt(rig, action="commit", confirmed=True, lock=lock,
                         token=preview.review_token)
    assert adopted.status == "migrated"
    assert storage.placement_get(pubs[1].placement_id)["provider_id"] is None
    assert storage.placement_get(pubs[1].placement_id)["source_item_id"] is None
    assert all(path.read_bytes() == BYTES for path in paths)

    retired = _dedup(rig)
    assert retired.status == "retired"
    assert retired.removed_file
    assert (retired.catalogue_relinked, retired.backup_relinked,
            retired.receipt_relinked) == (1, 0, 0)
    assert not paths[1].exists()
    assert paths[0].read_bytes() == BYTES
    assert storage.placement_get(pubs[1].placement_id) is None
    assert storage.catalog_entry_get("catalogue:seller-b")["placement_id"] == pubs[0].placement_id
    with storage._lock, storage._connect() as db:
        assert db.execute(
            "SELECT account_id,local_path FROM backup_items WHERE credential_id='card-b'"
        ).fetchone() == ("historical-account", str(paths[1]))
        assert db.execute(
            "SELECT metadata_json FROM acquisition_ledger WHERE acquisition_id='legacy-history'"
        ).fetchone()[0] == historical_raw
        assert db.execute(
            "SELECT origin_link_id,evidence_ref FROM origin_links ORDER BY origin_link_id"
        ).fetchall() == origins_before


def test_active_checkpoint_still_blocks_after_adoption(rig):
    storage, _root, paths, pubs, lock_path = rig
    _mark_legacy(rig)
    preview = _adopt(rig)
    with InterProcessLock(lock_path) as lock:
        adopted = _adopt(rig, action="commit", confirmed=True, lock=lock,
                         token=preview.review_token)
    assert adopted.status == "migrated"
    receipt = _journal(rig, status="canonical_receipt_staged")

    blocked = _dedup(rig)
    assert blocked.status == "blocked"
    assert blocked.reason == "relink_refused"
    assert storage.placement_get(pubs[1].placement_id)["state"] == "present"
    assert all(path.read_bytes() == BYTES for path in paths)
    with storage._lock, storage._connect() as db:
        payload = json.loads(db.execute(
            "SELECT metadata_json FROM acquisition_ledger WHERE acquisition_id=?",
            (receipt,),
        ).fetchone()[0])
    assert payload["path"] == str(paths[1])
