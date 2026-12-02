"""#2433: the common single-placement replay avoids owner/path work.

Real SQLite query semantics; physical verification seams are instrumented.
The existing canonical publication and cleanup tests own physical integrity.
"""
import sqlite3
from threading import RLock
from types import SimpleNamespace as NS

import pytest

from cifereca.core import canonical_post_placement as post


@pytest.mark.parametrize("case,expected,owner_reads,path_checks,hashes", [
    ("single", (), 0, 0, 0),
    ("foreign", (), 0, 0, 0),
    ("missing", (), 0, 0, 0),
    ("duplicate", ("candidate",), 2, 2, 2),
    ("ambiguous_owner", (), 2, 0, 0),
    ("excluded", (), 2, 2, 0),
])
def test_empty_same_artifact_candidates_skip_only_advisory_work(
    tmp_path, monkeypatch, case, expected, owner_reads, path_checks, hashes,
):
    digest = "a" * 64
    artifact = "sha256:" + digest
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE placements (placement_id TEXT, identity_id TEXT,
            path TEXT, artifact_id TEXT, state TEXT);
        CREATE TABLE artifacts (artifact_id TEXT, sha256 TEXT, size INTEGER);
        CREATE TABLE identities (identity_id TEXT, directory_name TEXT);
    """)
    keeper = str(tmp_path / "owner" / "keeper.epub")
    candidate = str(tmp_path / "owner" / "candidate.epub")
    db.execute("INSERT INTO artifacts VALUES (?,?,?)", (artifact, digest, 1))
    db.execute("INSERT INTO identities VALUES (?,?)", ("identity", "owner"))
    db.execute("INSERT INTO placements VALUES (?,?,?,?,?)",
               ("keeper", "identity", keeper, artifact, "present"))
    if case != "single":
        db.execute("INSERT INTO placements VALUES (?,?,?,?,?)",
                   ("candidate", "other" if case == "foreign" else "identity",
                    candidate, artifact, "missing" if case == "missing" else "present"))
    if case == "ambiguous_owner":
        db.execute("INSERT INTO identities VALUES (?,?)", ("other", "owner"))
    db.commit()
    queries, excluded, verified = [], [], []
    db.set_trace_callback(queries.append)

    def exclusion(path, **kwargs):
        excluded.append(path)
        return case == "excluded" and path == candidate

    def verify(path, **kwargs):
        verified.append(path)
        assert kwargs["size"] == 1 and kwargs["sha256"] == digest
        return True

    monkeypatch.setattr(post, "ordinary_dedup_path_excluded", exclusion)
    monkeypatch.setattr(post, "_verified_copy", verify)
    storage = NS(_lock=RLock(), _connect=lambda: db, schema_version=lambda: 14)
    try:
        assert post.verified_post_placement_duplicates(
            storage, library_root=tmp_path, placement_id="keeper") == expected
        assert sum("FROM identities" in query for query in queries) == owner_reads
        assert len(excluded) == path_checks
        assert len(verified) == hashes
        assert not db.in_transaction
        assert not any(query.startswith(("UPDATE", "DELETE", "INSERT")) for query in queries)
    finally:
        db.close()


def test_empty_probe_does_not_skip_independent_advisory_expiry(tmp_path, monkeypatch):
    from cifereca.core.convergence_execution import _check_post_placement_duplicates

    calls = []
    monkeypatch.setattr(post, "verified_post_placement_duplicates",
                        lambda *a, **k: calls.append("probe") or ())
    monkeypatch.setattr(post, "clear_checkpoint_if_no_duplicates",
                        lambda *a, **k: calls.append("guarded_expiry") or False)
    _check_post_placement_duplicates(object(), library_root=tmp_path, placement_id="keeper")
    assert calls == ["probe", "guarded_expiry"]
