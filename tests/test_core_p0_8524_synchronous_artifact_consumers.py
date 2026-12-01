from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.artifact_runtime import ArtifactExecutionBrokerImpl, ArtifactRoutingBrokerImpl
from cifereca.locking import InterProcessLock, LockBusyError
from cifereca.paths import acquisition_lock_file
from cifereca.plugin_api import ArtifactRouteRequest, Conflict, TransformRequest
from tests.test_core041_artifact_authority import (
    Control, FakeManager, FakeStorageTarget, FakeTransformer, make_service,
)


@pytest.mark.parametrize("operation", ["transform", "transfer"])
@pytest.mark.parametrize("other_thread", [False, True])
def test_synchronous_consumer_holds_ordinary_lease(tmp_path, monkeypatch, operation, other_thread):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    service, source, pid = make_service(tmp_path)
    lock = acquisition_lock_file()
    with InterProcessLock(lock):
        pass
    probes = []

    def probe(phase):
        # The real native strict admission must be busy while the plugin
        # consumes the pathname, not just at final SQLite publication.
        def contend():
            with pytest.raises(LockBusyError):
                with InterProcessLock(lock, existing_nofollow=True):
                    pytest.fail("strict writer admitted during synchronous read")
        contend()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(contend).result(timeout=5)
        probes.append(phase)

    class Transformer(FakeTransformer):
        def plan(self, *args, **kwargs):
            probe("plan")
            return super().plan(*args, **kwargs)

        def transform(self, *args, **kwargs):
            probe("transform")
            return super().transform(*args, **kwargs)

    class Target(FakeStorageTarget):
        def import_artifact(self, *args, **kwargs):
            probe("transfer")
            return super().import_artifact(*args, **kwargs)

    service.plugin_manager = FakeManager(
        transformer=Transformer(), target=Target(tmp_path / "reader"))
    execution = ArtifactExecutionBrokerImpl(service)
    routing = ArtifactRoutingBrokerImpl(service, execution)
    if operation == "transform":
        run = lambda: execution.execute_transform(TransformRequest(source, "optimize"), control=Control())
        code = "artifact_variant_publication_busy"
    else:
        plan = routing.plan(ArtifactRouteRequest(source, target_id="reader"))
        run = lambda: routing.transfer(plan, Control())
        code = "artifact_route_source_busy"
    try:
        baseline = (service.storage.placements(), service.storage.catalog_entries())
        lock_bytes = lock.read_bytes()
        with InterProcessLock(lock, existing_nofollow=True) as strict:
            with pytest.raises(Conflict) as caught:
                if other_thread:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(run).result(timeout=5)
                else:
                    run()
            assert caught.value.code == code
            assert not probes
            assert strict.strict_current() and lock.read_bytes() == lock_bytes
            assert (service.storage.placements(), service.storage.catalog_entries()) == baseline
        result = run()
        assert probes == (["plan", "transform"] if operation == "transform" else ["transfer"])
        assert result is not None
        assert service.storage.placement_get(pid)["path"] == str(tmp_path / "library/Book.epub")
        assert (tmp_path / "library/Book.epub").read_bytes() == b"book-data"
        with InterProcessLock(lock, existing_nofollow=True) as strict:
            assert strict.strict_current()
    finally:
        service.storage.close()
