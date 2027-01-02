import json
from types import SimpleNamespace

import pytest

from cifereca.artifact_runtime import LibraryMaintenanceBrokerImpl
from cifereca.config import Config
from cifereca.core.destructive_cleanup_policy import DESTRUCTIVE_CLEANUP_KEY as KEY
from cifereca.gui import maintenance_tools as host
from cifereca.locking import InterProcessLock
from cifereca.plugin_api import MaintenanceContext, MaintenancePlan
from cifereca_library_audits import DuplicateCleanupTool
from cifereca_legacy_adoption import LegacyAdoptionTool
from tests.test_p0_3185_supervised_cleanup_e2e import (
    BYTES,
    SHA,
    backup,
    rig,
    rows,
)


def _mark_legacy(rig):
    storage, _root, _paths, publications, _lock = rig
    with storage._lock, storage._connect() as db:
        db.execute(
            "UPDATE placements SET provider_id='seller-b',source_item_id='book' "
            "WHERE placement_id=?",
            (publications[1].placement_id,),
        )


def _catalogue(rig):
    storage, _root, paths, publications, _lock = rig
    storage.catalog_entry_put({
        "catalog_entry_id": "catalogue:legacy-adoption",
        "artifact_id": publications[1].artifact_id,
        "placement_id": publications[1].placement_id,
        "identity_id": "A",
        "provider_id": "seller-b",
        "item_id": "book",
        "title": "Synthetic legacy adoption",
        "metadata": {"path": str(paths[1]), "source": "seller-b"},
    })


def _journal(rig):
    storage, _root, paths, publications, _lock = rig
    with storage._lock, storage._connect() as db:
        db.execute(
            "INSERT INTO acquisition_ledger("
            "acquisition_id,provider_id,credential_id,account_id,item_id,"
            "identity_id,status,artifact_id,metadata_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "synthetic-legacy-adoption-history",
                "seller-b",
                "card-b",
                "buyer-b",
                "book",
                "A",
                "complete",
                publications[1].artifact_id,
                json.dumps({
                    "path": str(paths[1]),
                    "sha256": SHA,
                    "legacy_status": "complete",
                }),
                1,
                1,
            ),
        )


def _snapshot(storage):
    queries = {
        "artifacts": "SELECT * FROM artifacts ORDER BY artifact_id",
        "placements": (
            "SELECT placement_id,path,identity_id,artifact_id,state "
            "FROM placements ORDER BY placement_id"
        ),
        "source_references": (
            "SELECT * FROM source_references ORDER BY source_reference_id"
        ),
        "origin_links": "SELECT * FROM origin_links ORDER BY origin_link_id",
        "catalog_entries": (
            "SELECT * FROM catalog_entries ORDER BY catalog_entry_id"
        ),
        "backup_items": (
            "SELECT * FROM backup_items "
            "ORDER BY credential_id,item_id,local_path"
        ),
        "acquisition_ledger": (
            "SELECT * FROM acquisition_ledger ORDER BY acquisition_id"
        ),
    }
    with storage._lock, storage._connect() as db:
        return {
            name: tuple(db.execute(query).fetchall())
            for name, query in queries.items()
        }


def _labels(storage):
    with storage._lock, storage._connect() as db:
        return {
            placement_id: (provider_id, source_item_id)
            for placement_id, provider_id, source_item_id in db.execute(
                "SELECT placement_id,provider_id,source_item_id FROM placements"
            )
        }


def _file_states(paths):
    states = {}
    for path in paths:
        stat = path.stat()
        states[path] = (
            path.read_bytes(),
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )
    return states


class _Context:
    def __init__(self, broker):
        self.target = broker

    def broker(self, name):
        assert name == "library.maintenance"
        return self.target


def _tool(rig, monkeypatch):
    storage, root, _paths, _publications, lock_path = rig
    monkeypatch.setattr("cifereca.paths.acquisition_lock_file", lambda: lock_path)
    monkeypatch.setattr(host, "acquisition_lock_file", lambda: lock_path)
    config = Config(root.parent / "legacy-adoption-config.json")
    config.set("library.directory", str(root))
    config.save()
    broker = LibraryMaintenanceBrokerImpl(
        SimpleNamespace(storage=storage, config=config)
    )
    return LegacyAdoptionTool().activate(_Context(broker))


def _context():
    return MaintenanceContext(scope="identity", identity_id="A")


def test_real_host_lock_and_core_adoption_preserve_files_and_all_history(
    rig, monkeypatch,
):
    storage, _root, paths, publications, _lock_path = rig
    _mark_legacy(rig)
    _journal(rig)
    backup(rig)
    _catalogue(rig)
    tool = _tool(rig, monkeypatch)
    context = _context()
    control = host.MaintenanceCancelControl()
    before = _snapshot(storage)
    before_labels = _labels(storage)
    before_files = _file_states(paths)
    before_counts = rows(storage)

    reviewed = host.preview_maintenance_tool(
        tool, context, destructive=True, control=control,
    )
    candidate = publications[1].placement_id
    keeper = publications[0].placement_id
    assert reviewed.facts["pairs"] == ((candidate, keeper),)
    assert reviewed.facts["read_failures"] == 0
    assert "review_token" not in reviewed.facts
    assert _snapshot(storage) == before
    assert _labels(storage) == before_labels
    assert _file_states(paths) == before_files

    result = host.execute_maintenance_tool(
        tool, context, reviewed, control, destructive=True,
    )
    assert result.ok and result.changed == 1
    assert result.facts["planned"] == 1
    assert result.facts["completed"] == 1
    assert result.facts["failures"] == 0
    assert _snapshot(storage) == before
    expected_labels = dict(before_labels)
    expected_labels[candidate] = (None, None)
    assert _labels(storage) == expected_labels
    assert _file_states(paths) == before_files
    assert rows(storage) == before_counts == (1, 3, 3, 3)
    assert storage.placement_get(candidate)["state"] == "present"
    assert storage.placement_get(keeper)["state"] == "present"
    assert storage.catalog_entry_get(
        "catalogue:legacy-adoption"
    )["placement_id"] == candidate
    assert all(path.read_bytes() == BYTES for path in paths)


def test_adopted_pair_dedups_through_real_host_with_legacy_optin_false(
    rig, monkeypatch,
):
    storage, _root, paths, publications, _lock_path = rig
    _mark_legacy(rig)
    _journal(rig)
    backup(rig)
    _catalogue(rig)
    adoption = _tool(rig, monkeypatch)
    context = _context()
    control = host.MaintenanceCancelControl()
    reviewed = host.preview_maintenance_tool(
        adoption, context, destructive=True, control=control,
    )
    adopted = host.execute_maintenance_tool(
        adoption, context, reviewed, control, destructive=True,
    )
    assert adopted.ok and adopted.changed == 1

    broker = adoption.context.target
    assert broker.service.config.get(KEY, False) is False
    candidate = publications[1].placement_id
    keeper = publications[0].placement_id
    before = _snapshot(storage)
    cleanup = DuplicateCleanupTool().activate(_Context(broker))
    notice = "Chaque suppression est revérifiée par Core comme doublon du même artefact."
    plan = MaintenancePlan(
        tool_id=cleanup.info.id,
        summary="Synthetic post-adoption cleanup",
        changes=("Supprimer le doublon n°1",),
        warnings=(notice,),
        facts={"pairs": ((candidate, keeper),), "read_failures": 0},
    )
    cleanup.plan = lambda _context: plan
    cleanup.plan_with_progress = lambda _context, _control: plan
    result = host.execute_maintenance_tool(
        cleanup, context, plan, control, destructive=True,
    )

    assert result.ok and result.changed == 1
    assert result.facts == {"planned": 1, "failures": 0}
    assert broker.service.config.get(KEY, False) is False
    after = _snapshot(storage)
    assert after["source_references"] == before["source_references"]
    assert after["origin_links"] == before["origin_links"]
    assert storage.catalog_entry_get(
        "catalogue:legacy-adoption"
    )["placement_id"] == keeper
    assert storage.placement_get(candidate) is None
    assert not paths[1].exists()
    assert paths[0].read_bytes() == paths[2].read_bytes() == BYTES
    assert rows(storage) == (1, 2, 3, 3)
    with storage._lock, storage._connect() as db:
        historical = db.execute(
            "SELECT metadata_json FROM acquisition_ledger "
            "WHERE acquisition_id='synthetic-legacy-adoption-history'"
        ).fetchone()
    assert json.loads(historical[0])["path"] == str(paths[1])


def test_real_host_rejects_stale_preview_before_commit(rig, monkeypatch):
    storage, _root, paths, publications, _lock_path = rig
    _mark_legacy(rig)
    tool = _tool(rig, monkeypatch)
    context = _context()
    control = host.MaintenanceCancelControl()
    reviewed = host.preview_maintenance_tool(
        tool, context, destructive=True, control=control,
    )
    assert reviewed.facts["pairs"]
    before_labels = _labels(storage)
    paths[1].write_bytes(BYTES[:-1] + b"X")
    with pytest.raises(host.MaintenancePlanChangedError):
        host.execute_maintenance_tool(
            tool, context, reviewed, control, destructive=True,
        )
    assert _labels(storage) == before_labels
    assert storage.placement_get(
        publications[1].placement_id
    )["provider_id"] == "seller-b"
    assert paths[0].read_bytes() == paths[2].read_bytes() == BYTES


def test_real_host_busy_lock_prevents_adoption(rig, monkeypatch):
    storage, _root, paths, _publications, lock_path = rig
    _mark_legacy(rig)
    tool = _tool(rig, monkeypatch)
    context = _context()
    control = host.MaintenanceCancelControl()
    reviewed = host.preview_maintenance_tool(
        tool, context, destructive=True, control=control,
    )
    before_labels = _labels(storage)
    before_files = _file_states(paths)
    with InterProcessLock(lock_path):
        with pytest.raises(host.MaintenanceBusyError):
            host.execute_maintenance_tool(
                tool, context, reviewed, control, destructive=True,
            )
    assert _labels(storage) == before_labels
    assert _file_states(paths) == before_files


@pytest.mark.parametrize("status", ["downloading", "future_status"])
def test_real_core_active_or_unknown_reference_is_not_adopted(
    rig, monkeypatch, status,
):
    storage, _root, paths, _publications, _lock_path = rig
    _mark_legacy(rig)
    backup(rig)
    with storage._lock, storage._connect() as db:
        db.execute(
            "UPDATE backup_items SET status=? WHERE credential_id='card-b'",
            (status,),
        )
    tool = _tool(rig, monkeypatch)
    context = _context()
    control = host.MaintenanceCancelControl()
    before = _snapshot(storage)
    before_labels = _labels(storage)
    before_files = _file_states(paths)
    reviewed = host.preview_maintenance_tool(
        tool, context, destructive=True, control=control,
    )
    assert reviewed.facts["pairs"] == ()
    assert reviewed.facts["blocked_pairs"] == 1
    assert reviewed.facts["read_failures"] == 0
    result = host.execute_maintenance_tool(
        tool, context, reviewed, control, destructive=True,
    )
    assert not result.ok and result.changed == 0
    assert result.facts["completed"] == 0
    assert result.facts["blocked_pairs"] == 1
    assert _snapshot(storage) == before
    assert _labels(storage) == before_labels
    assert _file_states(paths) == before_files
