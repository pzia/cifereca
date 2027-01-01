"""#8776: canonical dedup independence from the legacy cleanup preference."""
from pathlib import Path

import pytest

from cifereca.config import Config
from cifereca.core import canonical_dedup_supervisor as core
from cifereca.core.destructive_cleanup_policy import DESTRUCTIVE_CLEANUP_KEY as KEY
from cifereca.locking import InterProcessLock
from tests.test_core_p0_3171_atomic_publication_v14 import BYTES, rows, store
from tests.test_core_p0_3185_canonical_backup_relink import rig


def _run(rig, action="commit", confirmed=True, lock=None, config=None):
    storage, root, _paths, pubs, lock_path = rig
    kwargs = dict(
        library_root=root, candidate_placement_id=pubs[1].placement_id,
        keeper_placement_id=pubs[0].placement_id, action=action,
        shared_lock=lock, confirmed=confirmed, config=config,
    )
    if action == "preview":
        kwargs.pop("shared_lock")
        kwargs.pop("confirmed")
        return core.supervise_canonical_duplicate(storage, **kwargs)
    if lock is not None:
        return core.supervise_canonical_duplicate(storage, **kwargs)
    with InterProcessLock(lock_path) as held:
        kwargs["shared_lock"] = held
        return core.supervise_canonical_duplicate(storage, **kwargs)


def test_legacy_false_setting_does_not_block_canonical_commit(rig, tmp_path):
    _storage, _root, paths, _pubs, _lock = rig
    config = Config(tmp_path / "cleanup-config.json")
    config.set(KEY, False)
    config.save()
    assert config.get(KEY) is False
    assert _run(rig, "preview", config=config).status == "preview_ready"
    outcome = _run(rig, config=config)
    assert outcome.status == "retired" and outcome.removed_file
    assert not paths[1].exists()
    assert paths[0].read_bytes() == paths[2].read_bytes() == BYTES
    assert rows(_storage) == (1, 2, 3, 3)


def test_confirmation_and_live_lock_remain_mandatory(rig):
    _storage, _root, paths, _pubs, lock_path = rig
    with pytest.raises(ValueError, match="confirmation_and_lock_required"):
        _run(rig, confirmed=True, lock=InterProcessLock(lock_path))
    with InterProcessLock(lock_path) as held:
        with pytest.raises(ValueError, match="confirmation_and_lock_required"):
            _run(rig, confirmed=False, lock=held)
    assert all(path.read_bytes() == BYTES for path in paths)


def test_failed_unlink_still_requires_explicit_recovery(rig, monkeypatch):
    storage, _root, paths, pubs, _lock = rig
    original_unlink = Path.unlink

    def refuse_candidate(path, *args, **kwargs):
        if path == paths[1]:
            raise PermissionError("synthetic-unlink-refused")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refuse_candidate)
        pending = _run(rig)
    assert pending.status == "cleanup_pending"
    assert storage.placement_get(pubs[1].placement_id)["state"] == "dedup_cleanup_pending"
    resumed = _run(rig, "recover")
    assert resumed.status == "retired" and resumed.removed_file
    assert not paths[1].exists()
