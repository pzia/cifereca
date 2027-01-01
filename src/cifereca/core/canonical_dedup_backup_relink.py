"""#3185/#3719/#8776: rebind only source-attested backup pointers.

backup_items is a compatibility projection. Exact published source proof is
required before changing a pointer. Terminal rows without that proof remain
unchanged as non-blocking history; active or unknown statuses still veto.
This prepares, but never authorizes, physical deletion.
"""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from .canonical_publication import _same_file
from .canonical_recovery import _lock_ok
from .convergence_verified_presence import _verified_copy
from .acquisition_history_policy import classify_backup_projection


def relink_canonical_duplicate_backup_paths(
    storage, *, library_root: Path, candidate_placement_id: str,
    keeper_placement_id: str, shared_lock,
) -> int:
    """Rebind complete, source-attested backup_items paths; SQL only.

    All candidate-path rows must have exact, separately published provenance.
    Unknown ownership, NULL account, uncertain status, inconsistent digest or
    an ambiguous credential vetoes the ENTIRE transaction. The legacy row's
    status, source, borrower and entitlement are never changed.
    """
    if (not isinstance(library_root, Path) or not _lock_ok(shared_lock)
            or type(candidate_placement_id) is not str
            or type(keeper_placement_id) is not str
            or not 0 < len(candidate_placement_id) <= 256
            or not 0 < len(keeper_placement_id) <= 256
            or candidate_placement_id == keeper_placement_id):
        raise ValueError("canonical_backup_relink_invalid_request")
    with storage._lock, storage._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        query = (
            "SELECT path,identity_id,artifact_id,state,provider_id,source_item_id "
            "FROM placements WHERE placement_id=?"
        )
        candidate = db.execute(query, (candidate_placement_id,)).fetchone()
        keeper = db.execute(query, (keeper_placement_id,)).fetchone()
        if (candidate is None or keeper is None
                or candidate[0] == keeper[0]
                or candidate[1:4] != keeper[1:4]
                or candidate[3] != "present"
                or candidate[4:] != (None, None)
                or keeper[4:] != (None, None)
                or type(candidate[1]) is not str or not candidate[1]
                or type(candidate[2]) is not str):
            raise ValueError("canonical_backup_relink_scope_changed")
        identity, artifact_id = candidate[1:3]
        artifact = db.execute(
            "SELECT sha256,size FROM artifacts WHERE artifact_id=?",
            (artifact_id,),
        ).fetchone()
        if (artifact is None or type(artifact[0]) is not str
                or len(artifact[0]) != 64
                or any(c not in "0123456789abcdef" for c in artifact[0])
                or artifact_id != "sha256:" + artifact[0]
                or type(artifact[1]) is not int or artifact[1] <= 0):
            raise ValueError("canonical_backup_relink_artifact_invalid")
        identities = db.execute(
            "SELECT identity_id,directory_name FROM identities"
        ).fetchall()
        folders = [folder for profile, folder in identities if profile == identity]
        if (len(folders) != 1 or type(folders[0]) is not str
                or not folders[0]
                or sum(folder == folders[0] for _, folder in identities) != 1):
            raise ValueError("canonical_backup_relink_identity_ambiguous")
        reserved = frozenset(
            folder for _, folder in identities if type(folder) is str and folder
        )
        snapshots = []
        for raw in (candidate[0], keeper[0]):
            if type(raw) is not str or not raw:
                raise ValueError("canonical_backup_relink_bytes_changed")
            path = Path(raw)
            try:
                before = os.stat(path, follow_symlinks=False)
            except OSError as exc:
                raise ValueError("canonical_backup_relink_bytes_changed") from exc
            if (not stat.S_ISREG(before.st_mode)
                    or not _verified_copy(
                        raw, root=library_root, owner_directory=folders[0],
                        registered_directories=reserved, size=artifact[1],
                        sha256=artifact[0],
                    ) or not _same_file(path, before)):
                raise ValueError("canonical_backup_relink_bytes_changed")
            snapshots.append((path, before))

        rows = db.execute(
            "SELECT provider_id,credential_id,item_id,identity_id,account_id,"
            "status,sha256,size FROM backup_items WHERE local_path=? "
            "ORDER BY provider_id,credential_id,item_id LIMIT 129",
            (candidate[0],),
        ).fetchall()
        if len(rows) > 128:
            raise ValueError("canonical_backup_relink_budget_exceeded")
        relink_rows = []
        for row in rows:
            classification = classify_backup_projection(
                db, row, identity_id=identity, artifact_id=artifact_id,
                sha256=artifact[0], size=artifact[1],
            )
            if classification == "blocked":
                raise ValueError("canonical_backup_relink_unattested_projection")
            if classification == "relink":
                relink_rows.append(row)
        if any(not _same_file(path, before) for path, before in snapshots):
            raise ValueError("canonical_backup_relink_bytes_changed")
        now = int(time.time())
        for provider, credential, item, *_ in relink_rows:
            result = db.execute(
                "UPDATE backup_items SET local_path=?,updated_at=? "
                "WHERE provider_id=? AND credential_id=? AND item_id=? "
                "AND local_path=?",
                (keeper[0], now, provider, credential, item, candidate[0]),
            )
            if result.rowcount != 1:
                raise ValueError("canonical_backup_relink_projection_changed")
        if any(not _same_file(path, before) for path, before in snapshots):
            raise ValueError("canonical_backup_relink_bytes_changed")
    return len(relink_rows)


__all__ = ["relink_canonical_duplicate_backup_paths"]
