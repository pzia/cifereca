"""#4520: exercise the private, default-off durable broker path."""
from dataclasses import replace
import os
from pathlib import Path

import pytest

from cifereca.artifact_runtime import ArtifactExecutionBrokerImpl
from cifereca.core import derived_variant_journal as journal
from cifereca.core import derived_variant_publication as publication
from cifereca.plugin_api import Conflict, TransformRequest
from tests.test_core041_artifact_authority import (
    Control, FakeManager, FakeTransformer, make_service,
)


def _broker(tmp_path, monkeypatch):
    service, source, pid = make_service(tmp_path)
    service.plugin_manager = FakeManager(transformer=FakeTransformer())
    broker = ArtifactExecutionBrokerImpl(service)
    from cifereca import paths
    monkeypatch.setattr(paths, "acquisition_lock_file", lambda: tmp_path / "acquisition.lock")
    assert broker._durable_variant_publication is False
    broker._durable_variant_publication = True
    request = TransformRequest(
        replace(source, identity_id="id1", placement_id=pid),
        "optimize", identity_id="id1", placement_id=pid,
    )
    return service, broker, request


def _operation(broker, request):
    return broker.admit_transform(request, transformer_plugin_id="document.transformer.test")(Control())


def test_full_broker_reservation_and_canonical_commit(tmp_path, monkeypatch):
    service, broker, request = _broker(tmp_path, monkeypatch)
    db = service.storage
    original = os.link

    def observed(*args, **kwargs):
        assert journal.summarize_derived_journal(db)["pending_count"] == 1
        return original(*args, **kwargs)

    monkeypatch.setattr(os, "link", observed)
    try:
        result = _operation(broker, request)
        assert result.sha256 != request.source.sha256
        summary = journal.summarize_derived_journal(db)
        assert (summary["pending_count"], summary["committed_count"]) == (0, 1)
        final = tmp_path / "library" / "Optimized.epub"
        stage, = (final.parent / ".cifereca-staging/variants").iterdir()
        assert stage.samefile(final)
        assert _operation(broker, request).artifact_id == result.artifact_id
        assert service.plugin_manager.transformer.transform_calls == 1
        assert journal.summarize_derived_journal(db) == summary
    finally:
        db.close()


def test_sql_failure_retains_stage_and_exact_pending_receipt(tmp_path, monkeypatch):
    service, broker, request = _broker(tmp_path, monkeypatch)
    db = service.storage

    def fail(*args, **kwargs):
        assert kwargs["journal_reservation"] is not None
        raise publication.DerivedPublicationConflict("synthetic_sql_failure")

    monkeypatch.setattr(publication, "publish_derived_variant", fail)
    try:
        with pytest.raises(Conflict, match="Publication canonique"):
            _operation(broker, request)
        assert journal.summarize_derived_journal(db)["pending_count"] == 1
        final = tmp_path / "library" / "Optimized.epub"
        stage, = (final.parent / ".cifereca-staging/variants").iterdir()
        assert stage.samefile(final)
        assert len(db.placements()) == 1
        assert not db.artifact_variants()
    finally:
        db.close()


def test_late_collision_preserves_the_other_writer_and_receipt(tmp_path, monkeypatch):
    service, broker, request = _broker(tmp_path, monkeypatch)
    db = service.storage
    target = tmp_path / "library" / "Optimized.epub"
    original = os.link

    def collide(*args, **kwargs):
        target.write_bytes(b"independent")
        return original(*args, **kwargs)

    monkeypatch.setattr(os, "link", collide)
    try:
        with pytest.raises(Conflict) as exc:
            _operation(broker, request)
        assert exc.value.code == "artifact_variant_filename_conflict"
        assert target.read_bytes() == b"independent"
        stage, = (target.parent / ".cifereca-staging/variants").iterdir()
        assert stage.read_bytes() == b"book-data-optimized"
        assert journal.summarize_derived_journal(db)["pending_count"] == 1
        assert len(db.placements()) == 1
    finally:
        db.close()


def test_known_capacity_refusal_precedes_link(tmp_path, monkeypatch):
    service, broker, request = _broker(tmp_path, monkeypatch)
    db = service.storage
    monkeypatch.setattr(journal, "_MAX_RECORDS", 0)
    monkeypatch.setattr(os, "link", lambda *a, **k: pytest.fail("no link at capacity"))
    try:
        with pytest.raises(Conflict) as exc:
            _operation(broker, request)
        assert exc.value.code == "derived_journal_capacity_exceeded"
        assert not (tmp_path / "library" / "Optimized.epub").exists()
        assert journal.summarize_derived_journal(db)["count"] == 0
        assert len(db.placements()) == 1
    finally:
        db.close()


def test_durable_mode_requires_admission_before_transform(tmp_path, monkeypatch):
    service, broker, request = _broker(tmp_path, monkeypatch)
    try:
        with pytest.raises(Conflict) as exc:
            broker.execute_transform(request, control=Control())
        assert exc.value.code == "artifact_transform_scope_unverified"
        assert service.plugin_manager.transformer.plan_calls == 0
        assert service.plugin_manager.transformer.transform_calls == 0
        assert journal.summarize_derived_journal(service.storage)["count"] == 0
    finally:
        service.storage.close()


@pytest.mark.parametrize("durable", [False, True])
def test_both_variant_publication_modes_contend_with_organizer(tmp_path, monkeypatch, durable):
    """Actual broker and storage, synthetic transformer; no positive Organizer grant."""
    from concurrent.futures import ThreadPoolExecutor
    from cifereca.locking import InterProcessLock

    service, broker, request = _broker(tmp_path, monkeypatch)
    broker._durable_variant_publication = durable
    db = service.storage
    original = tmp_path / "library" / "Book.epub"
    final = original.with_name("Optimized.epub")
    lock_path = tmp_path / "acquisition.lock"
    with InterProcessLock(lock_path):
        pass
    baseline = (db.placements(), db.catalog_entries(), db.acquisitions(),
                db.entitlements(), db.artifact_variants(), journal.summarize_derived_journal(db))
    try:
        with InterProcessLock(lock_path, existing_nofollow=True) as lease:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with pytest.raises(Conflict) as exc:
                    pool.submit(_operation, broker, request).result(timeout=5)
                assert exc.value.code == "artifact_variant_publication_busy"
            assert lease.strict_current()
            assert (db.placements(), db.catalog_entries(), db.acquisitions(),
                    db.entitlements(), db.artifact_variants(),
                    journal.summarize_derived_journal(db)) == baseline
            assert original.read_bytes() == b"book-data" and not final.exists()
            stage = original.parent / ".cifereca-staging/variants"
            assert not stage.exists() or not list(stage.iterdir())
        result = _operation(broker, request)
        assert result.sha256 != request.source.sha256
        assert original.read_bytes() == b"book-data"
        assert final.read_bytes() == b"book-data-optimized"
        assert db.acquisitions() == baseline[2] and db.entitlements() == baseline[3]
        assert journal.summarize_derived_journal(db)["committed_count"] == int(durable)
    finally:
        db.close()


@pytest.mark.parametrize("durable", [False, True])
def test_variant_transform_rejects_source_relocated_during_transform(tmp_path, monkeypatch, durable):
    """A non-cooperating FS/SQLite change still cannot publish a stale variant."""
    from concurrent.futures import ThreadPoolExecutor
    from cifereca.locking import InterProcessLock

    service, broker, request = _broker(tmp_path, monkeypatch)
    broker._durable_variant_publication = durable
    db = service.storage
    original = tmp_path / "library" / "Book.epub"
    relocated = original.with_name("Author - Book.epub")
    lock_path = tmp_path / "acquisition.lock"
    # Both modules resolve the same isolated acquisition lock.
    monkeypatch.setattr("cifereca.core.canonical_recovery.acquisition_lock_file", lambda: lock_path)
    with InterProcessLock(lock_path):
        pass
    transformer = service.plugin_manager.transformer
    transform = transformer.transform

    def move_source():
        # Deliberately model a non-cooperating writer in the test only.
        # Neither the production maintenance broker nor its guard is patched.
        import os
        os.link(original, relocated)
        row = db.placement_get(request.placement_id)
        db.relocate_local_path(original, relocated, identity_id=row["identity_id"],
                               provider_id=row["provider_id"])
        original.unlink()

    def move_after_staging(*args, **kwargs):
        result = transform(*args, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(move_source).result(timeout=5)
        return result

    monkeypatch.setattr(transformer, "transform", move_after_staging)
    try:
        with pytest.raises(Conflict) as exc:
            _operation(broker, request)
        assert exc.value.code == "artifact_transform_scope_changed"
        assert not original.exists() and relocated.read_bytes() == b"book-data"
        assert db.placement_get(request.placement_id)["path"] == str(relocated)
        assert len(db.placements()) == 1 and not db.artifact_variants()
        assert journal.summarize_derived_journal(db)["count"] == 0
        assert not relocated.with_name("Optimized.epub").exists()
        stage = relocated.parent / ".cifereca-staging/variants"
        assert not stage.exists() or not list(stage.iterdir())
    finally:
        db.close()


@pytest.mark.parametrize("durable", [False, True])
def test_variant_transform_excludes_cooperative_relocation_during_transform(tmp_path, monkeypatch, durable):
    """Ordinary naming writer must refuse while the host consumer owns the lease."""
    from concurrent.futures import ThreadPoolExecutor
    from cifereca.artifact_runtime import LibraryMaintenanceBrokerImpl
    from cifereca.locking import InterProcessLock, LockBusyError
    from cifereca.plugin_api import LibraryMutationRequest

    service, broker, request = _broker(tmp_path, monkeypatch)
    broker._durable_variant_publication = durable
    db = service.storage
    original = tmp_path / "library" / "Book.epub"
    relocated = original.with_name("Author - Book.epub")
    lock_path = tmp_path / "acquisition.lock"
    # Both modules resolve the same isolated acquisition lock.
    monkeypatch.setattr("cifereca.core.canonical_recovery.acquisition_lock_file", lambda: lock_path)
    with InterProcessLock(lock_path):
        pass
    transformer = service.plugin_manager.transformer
    transform = transformer.transform

    def move_source():
        # This is an ordinary concurrent naming writer, not a native
        # Organizer command. The new strict lineage cannot be borrowed.
        with pytest.raises(LockBusyError):
            with InterProcessLock(lock_path):
                pytest.fail("ordinary writer admitted during transform")
        maintenance = LibraryMaintenanceBrokerImpl(service)
        plan = maintenance.plan(LibraryMutationRequest(
            "normalize_filename", placement_id=request.placement_id))
        with pytest.raises(Conflict):
            maintenance.run(plan, Control())

    def move_after_staging(*args, **kwargs):
        result = transform(*args, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(move_source).result(timeout=5)
        return result

    monkeypatch.setattr(transformer, "transform", move_after_staging)
    try:
        result = _operation(broker, request)
        assert result.sha256 != request.source.sha256
        assert original.read_bytes() == b"book-data" and not relocated.exists()
        assert db.placement_get(request.placement_id)["path"] == str(original)
        assert relocated.with_name("Optimized.epub").read_bytes() == b"book-data-optimized"
        assert len(db.placements()) == 2 and len(db.artifact_variants()) == 1
        assert journal.summarize_derived_journal(db)["committed_count"] == int(durable)
        stage = relocated.parent / ".cifereca-staging/variants"
        if durable:
            # Durable publication intentionally retains the journal-owned
            # staging hardlink until the separate supervised cleanup.
            retained, = stage.iterdir()
            assert retained.samefile(relocated.with_name("Optimized.epub"))
            assert retained.read_bytes() == b"book-data-optimized"
        else:
            assert not stage.exists() or not list(stage.iterdir())
    finally:
        db.close()
