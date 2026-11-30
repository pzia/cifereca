"""Importing one ACSM must never replace another local document."""
from pathlib import Path

import pytest
import cifereca.services as facade
from tests.test_core043_progress_cache_stats import _service


@pytest.fixture
def importer(tmp_path, monkeypatch):
    service = _service(tmp_path)
    monkeypatch.setattr(facade, 'data_dir', lambda: tmp_path / 'data')
    monkeypatch.setattr(service, 'resolve_adept_profile_for_identity', lambda identity: ('synthetic', 'identity'))
    monkeypatch.setattr(service, '_originating_adept_profile_id', lambda *a: None)
    requests = []
    def fulfill(request):
        requests.append(request)
        path = Path(request['destination'])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'%PDF-1.4\n% synthetic document ' + str(len(requests)).encode() + b'\n%%EOF\n')
        return {'ok': True, 'artifact': {'path': str(path)}}
    monkeypatch.setattr(service, 'execute_acquisition_request', fulfill)
    yield service, requests
    service.close()


def test_distinct_homonymous_acsms_preserve_both_artifacts(tmp_path, importer):
    service, requests = importer
    first_source = tmp_path / 'first.acsm'
    second_source = tmp_path / 'second.acsm'
    first_source.write_text('<fulfillment><id>one</id><format>application/pdf</format></fulfillment>')
    second_source.write_text('<fulfillment><id>two</id><format>application/pdf</format></fulfillment>')
    first = service.import_acsm(first_source, identity_id="alice", title='Même titre')
    original = Path(first['path']).read_bytes()
    second = service.import_acsm(second_source, identity_id="alice", title='Même titre')
    assert Path(first['path']).read_bytes() == original
    assert first['path'] != second['path']
    assert len(service.storage.artifacts()) == 2
    assert service.import_acsm(first_source, identity_id="alice", title='Même titre')['status'] == 'unchanged'
    assert len(requests) == 2
    assert first_source.is_file() and second_source.is_file()


def test_inferred_extension_correction_preserves_existing_pdf(tmp_path, importer):
    service, requests = importer
    source = tmp_path / 'unknown-format.acsm'
    source.write_text('<fulfillment><id>unknown</id></fulfillment>')
    root = service.library_identity_provider_dir(service.current_identity.identity_id, 'manual')
    existing = root / 'Même titre.pdf'
    existing.write_bytes(b'%PDF-1.4\n% already present\n%%EOF\n')
    original = existing.read_bytes()
    imported = service.import_acsm(source, identity_id="alice", title='Même titre')
    assert existing.read_bytes() == original
    assert Path(imported['path']) != existing
    assert Path(imported['path']).suffix == '.pdf'


def test_unindexed_residue_blocks_before_another_drm_call(tmp_path, importer):
    service, requests = importer
    source = tmp_path / 'residue.acsm'
    source.write_text('<fulfillment><id>residue</id></fulfillment>')
    from cifereca.library_files import sha256_file
    root = service.library_identity_provider_dir(service.current_identity.identity_id, 'manual')
    area = root / ('acsm-' + sha256_file(source))
    area.mkdir()
    residue = area / 'Titre.pdf'
    residue.write_bytes(b'preserved partial output')
    from cifereca.providers import ProviderConfigurationError
    with pytest.raises(ProviderConfigurationError, match='réconciliation'):
        service.import_acsm(source, identity_id="alice", title='Titre')
    assert residue.read_bytes() == b'preserved partial output'
    assert not requests


def test_existing_corrected_target_created_during_runtime_is_never_deleted(tmp_path, importer, monkeypatch):
    service, requests = importer
    source = tmp_path / 'race.acsm'
    source.write_text('<fulfillment><id>race</id></fulfillment>')
    original_runtime = service.execute_acquisition_request
    def runtime(request):
        result = original_runtime(request)
        Path(request['destination']).with_suffix('.pdf').write_bytes(b'preserve competing artifact')
        return result
    monkeypatch.setattr(service, 'execute_acquisition_request', runtime)
    with pytest.raises(FileExistsError):
        service.import_acsm(source, identity_id="alice", title='Titre')
    destination = Path(requests[0]['destination'])
    assert destination.with_suffix('.pdf').read_bytes() == b'preserve competing artifact'
    assert destination.is_file() and source.is_file()


def test_same_acsm_concurrent_import_is_rejected_without_second_runtime(tmp_path, importer, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from cifereca.providers import ProviderConfigurationError
    service, requests = importer
    source = tmp_path / 'concurrent.acsm'
    source.write_text('<fulfillment><id>concurrent</id></fulfillment>')
    entered, release = Event(), Event()
    original_runtime = service.execute_acquisition_request
    def runtime(request):
        entered.set()
        assert release.wait(5)
        return original_runtime(request)
    monkeypatch.setattr(service, 'execute_acquisition_request', runtime)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.import_acsm, source, identity_id="alice", title='Titre')
        try:
            assert entered.wait(5)
            with pytest.raises(ProviderConfigurationError, match='déjà en cours'):
                service.import_acsm(source, identity_id="alice", title='Titre')
        finally:
            release.set()
        result = future.result(timeout=5)
    assert result['status'] == 'complete' and len(requests) == 1
    assert service.import_acsm(source, identity_id="alice", title='Titre')['status'] == 'unchanged'


def test_symlinked_import_namespace_is_rejected_before_runtime(tmp_path, importer):
    from cifereca.library_files import sha256_file
    from cifereca.providers import ProviderConfigurationError
    service, requests = importer
    source = tmp_path / 'symlink.acsm'
    source.write_text('<fulfillment><id>symlink</id></fulfillment>')
    root = service.library_identity_provider_dir(service.current_identity.identity_id, 'manual')
    outside = tmp_path / 'other-books'
    outside.mkdir()
    (root / ('acsm-' + sha256_file(source))).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProviderConfigurationError, match='ambigu'):
        service.import_acsm(source, identity_id="alice", title='Titre')
    assert list(outside.iterdir()) == [] and not requests


def test_runtime_output_symlink_is_not_indexed_or_removed(tmp_path, importer, monkeypatch):
    from cifereca.providers import ProviderConfigurationError
    service, requests = importer
    source = tmp_path / 'output-symlink.acsm'
    source.write_text('<fulfillment><id>output-symlink</id></fulfillment>')
    existing = tmp_path / 'other.pdf'
    existing.write_bytes(b'%PDF-1.4\n% other book\n%%EOF\n')
    def runtime(request):
        requests.append(request)
        destination = Path(request['destination'])
        destination.symlink_to(existing)
        return {'ok': True, 'artifact': {'path': str(destination)}}
    monkeypatch.setattr(service, 'execute_acquisition_request', runtime)
    with pytest.raises(ProviderConfigurationError, match='inattendu'):
        service.import_acsm(source, identity_id="alice", title='Titre')
    assert existing.read_bytes() == b'%PDF-1.4\n% other book\n%%EOF\n'
    assert Path(requests[0]['destination']).is_symlink()
    assert not service.storage.artifacts()


def test_source_changed_while_staging_never_starts_drm(tmp_path, importer, monkeypatch):
    from cifereca.providers import ProviderConfigurationError
    service, requests = importer
    source = tmp_path / 'changing.acsm'
    source.write_text('<fulfillment><id>before</id></fulfillment>')
    original_copy = facade.shutil.copy2
    def changed(source_path, target):
        source.write_text('<fulfillment><id>after</id></fulfillment>')
        return original_copy(source_path, target)
    monkeypatch.setattr(facade.shutil, 'copy2', changed)
    with pytest.raises(ProviderConfigurationError, match='changé'):
        service.import_acsm(source, identity_id="alice")
    assert not requests and not service.storage.artifacts()


def test_staging_symlink_never_overwrites_another_file(tmp_path, importer):
    from cifereca.library_files import sha256_file
    from cifereca.providers import ProviderConfigurationError
    service, requests = importer
    source = tmp_path / 'staging-link.acsm'
    source.write_text('<fulfillment><id>staging-link</id></fulfillment>')
    work = tmp_path / 'data' / 'acquisition-work' / 'alice' / 'manual' / sha256_file(source)[:16]
    work.mkdir(parents=True)
    existing = tmp_path / 'kept.acsm'
    existing.write_bytes(b'keep original foreign file')
    (work / 'source.acsm').symlink_to(existing)
    with pytest.raises(ProviderConfigurationError, match='ambigu'):
        service.import_acsm(source, identity_id="alice")
    assert existing.read_bytes() == b'keep original foreign file'
    assert not requests


def test_acsm_import_is_visible_to_local_library_without_rescan(importer, tmp_path, monkeypatch):
    """An indexed ADEPT artifact is immediately present in the SQL projection."""
    service, requests = importer
    source = tmp_path / "newly-delivered.acsm"
    source.write_text(
        "<fulfillment><id>synthetic-refresh</id>"
        "<format>application/pdf</format></fulfillment>"
    )
    identity_id = service.current_identity.identity_id
    before = service.library_entries(identity_id=identity_id, scan=False)
    monkeypatch.setattr(
        service, "catalog_scan",
        lambda **_kwargs: pytest.fail("local refresh must not scan the filesystem"),
    )

    result = service.import_acsm(source, identity_id="alice", provider_id="numilog", title="Fictional fresh book")
    assert result["status"] == "complete"
    assert len(requests) == 1
    after = service.library_entries(identity_id=identity_id, scan=False)
    matching = [
        row for row in after
        if row.get("local_path") == result["path"] and row.get("local") is True
    ]
    assert len(matching) == 1
    assert matching[0]["title"] == "Fictional fresh book"
    assert matching[0]["provider_id"] == "numilog"
    assert len(after) == len(before) + 1


@pytest.mark.parametrize("nested", [False, True])
def test_import_excludes_maintenance_until_complete_receipt(
    tmp_path, importer, monkeypatch, nested,
):
    """#8462: real facade, local SQLite/FS, only the DRM runtime is synthetic."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    from cifereca.locking import InterProcessLock, LockBusyError
    from cifereca.paths import acquisition_lock_file
    from cifereca.providers import ProviderConfigurationError

    service, requests = importer
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "isolated-state"))
    source = tmp_path / "maintenance-contention.acsm"
    original = b"<fulfillment><id>maintenance</id><format>application/pdf</format></fulfillment>"
    source.write_bytes(original)
    lock_path = acquisition_lock_file()
    before = service.storage.acquisitions()
    with InterProcessLock(lock_path):
        pass

    def contend():
        with InterProcessLock(lock_path, existing_nofollow=True):
            return True

    probes = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        with InterProcessLock(lock_path, existing_nofollow=True) as maintenance:
            with pytest.raises(ProviderConfigurationError, match="Bibliothèque occupée"):
                pool.submit(service.import_acsm, source, identity_id="alice").result(timeout=5)
            assert maintenance.strict_current()
            assert service.storage.acquisitions() == before
            assert not requests
            assert source.read_bytes() == original

        def excluded(phase):
            with pytest.raises(LockBusyError):
                pool.submit(contend).result(timeout=5)
            probes.append(phase)

        original_runtime = service.execute_acquisition_request
        def runtime(request):
            excluded("runtime")
            return original_runtime(request)
        monkeypatch.setattr(service, "execute_acquisition_request", runtime)

        original_update = service.storage.acquisition_update_state
        def update(acquisition_id, status, **kwargs):
            if status == "complete":
                path = Path(kwargs["metadata"]["path"])
                assert service.storage.placement_for_path(path) is not None
                excluded("indexed_before_receipt")
                result = original_update(acquisition_id, status, **kwargs)
                excluded("receipt_committed")
                return result
            return original_update(acquisition_id, status, **kwargs)
        monkeypatch.setattr(service.storage, "acquisition_update_state", update)

        # The positive nested import belongs to ordinary acquisition,
        # never to a native strict Organizer lease.
        outer = (InterProcessLock(lock_path) if nested else nullcontext())
        with outer as lease:
            result = service.import_acsm(source, identity_id="alice")
            assert result["status"] == "complete"
            assert len(requests) == 1
            if nested:
                assert lease.consumer_current()
                excluded("nested_return")
        assert pool.submit(contend).result(timeout=5) is True

    assert probes == ["runtime", "indexed_before_receipt", "receipt_committed"] + (
        ["nested_return"] if nested else [])
    receipt = service.storage.acquisition_get(result["acquisition_id"])
    assert receipt["status"] == "complete"
    assert receipt["metadata"]["path"] == result["path"]
    assert Path(result["path"]).is_file()
    assert source.read_bytes() == original
    assert service.import_acsm(source, identity_id="alice")["status"] == "unchanged"
    assert len(requests) == 1
