"""#8776: unattested provider history is preserved without fabricating proof."""
import pytest

from cifereca.core.canonical_dedup_reference_plan import (
    plan_verified_canonical_reference_migration,
)
from tests.test_core_p0_3171_atomic_publication_v14 import BYTES, rows, store
from tests.test_core_p0_3185_canonical_backup_relink import (
    rig, backup, relink, saved,
)


@pytest.mark.parametrize("unattested_kind", ["unverified", "imported_legacy"])
def test_backup_relink_preserves_unattested_source_as_history(rig, unattested_kind):
    storage, root, paths, pubs, _lock_path = rig
    backup(rig)
    before = saved(rig)
    with storage._lock, storage._connect() as db:
        changed = db.execute(
            "UPDATE source_references SET evidence_kind=? "
            "WHERE provider_id='seller-b' AND credential_id='card-b' "
            "AND account_id='buyer-b' AND edition_id='book'",
            (unattested_kind,),
        )
        assert changed.rowcount == 1
        orig_links = db.execute(
            "SELECT origin_link_id,source_reference_id,artifact_id,evidence_ref "
            "FROM origin_links ORDER BY origin_link_id"
        ).fetchall()
    initial = rows(storage)
    preview = plan_verified_canonical_reference_migration(
        storage, library_root=root,
        candidate_placement_id=pubs[1].placement_id,
        keeper_placement_id=pubs[0].placement_id,
    )
    assert preview.status == "review_required"
    assert preview.backup_candidates == 0
    assert preview.unverified_references == 0

    assert relink(rig) == 0
    assert saved(rig) == before
    assert storage.placement_get(pubs[1].placement_id)["state"] == "present"
    assert rows(storage) == initial
    assert all(path.read_bytes() == BYTES for path in paths)
    with storage._lock, storage._connect() as db:
        assert db.execute(
            "SELECT origin_link_id,source_reference_id,artifact_id,evidence_ref "
            "FROM origin_links ORDER BY origin_link_id"
        ).fetchall() == orig_links
    assert saved(rig) == before
