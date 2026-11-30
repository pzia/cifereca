"""Host-managed artifact consumers hold independent leases until completion.

The plugin endpoints are synthetic; their real host, FS, SQLite and flock
boundaries are exercised. The public path DTO is not a lifetime capability.
"""
from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.artifact_runtime import ArtifactExecutionBrokerImpl, ArtifactRoutingBrokerImpl
from cifereca.locking import InterProcessLock, LockBusyError
from cifereca.paths import acquisition_lock_file
from cifereca.plugin_api import ArtifactRouteRequest, Conflict, TransformRequest
from tests.test_core041_artifact_authority import (
    Control, FakeManager, FakeStorageTarget, FakeTransformer, make_service,
)


@pytest.mark.parametrize("operation", ["transform", "route"])
@pytest.mark.parametrize("other_thread", [False, True])
def test_host_consumer_refuses_strict_lease_and_excludes_native_through_callback(
        tmp_path, monkeypatch, operation, other_thread):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    service, source, pid = make_service(tmp_path)
    path = acquisition_lock_file()
    with InterProcessLock(path):
        pass
    lock_bytes = path.read_bytes()
    calls = []

    def assert_exclusion(phase):
        calls.append(phase)
        with pytest.raises(LockBusyError):
            with InterProcessLock(path, existing_nofollow=True):
                pytest.fail("native strict lease admitted during artifact read")
        with ThreadPoolExecutor(max_workers=1) as pool:
            def other():
                with pytest.raises(LockBusyError):
                    with InterProcessLock(path, existing_nofollow=True):
                        pytest.fail("foreign native writer admitted during artifact read")
            pool.submit(other).result(timeout=10)

    class Transformer(FakeTransformer):
        def plan(self, request, source, control=None):
            assert_exclusion("plan")
            return super().plan(request, source, control)

        def transform(self, request, source, destination, control):
            assert_exclusion("transform")
            return super().transform(request, source, destination, control)

    class Target(FakeStorageTarget):
        def import_artifact(self, artifact, target_id, *, filename=None):
            assert_exclusion("import")
            return super().import_artifact(artifact, target_id, filename=filename)

    target = Target(tmp_path / "reader")
    service.plugin_manager = FakeManager(transformer=Transformer(), target=target)
    execution = ArtifactExecutionBrokerImpl(service)
    routing = ArtifactRoutingBrokerImpl(service, execution)
    if operation == "transform":
        def run():
            return execution.execute_transform(TransformRequest(source, "optimize"), control=Control())
        code = "artifact_variant_publication_busy"
    else:
        plan = routing.plan(ArtifactRouteRequest(source, target_id="reader"))
        def run():
            return routing.transfer(plan, Control())
        code = "artifact_route_source_busy"

    before = service.storage.placements()
    original = tmp_path / "library" / "Book.epub"
    data = original.read_bytes()

    def refused():
        with pytest.raises(Conflict) as error:
            run()
        assert error.value.code == code

    with InterProcessLock(path, existing_nofollow=True) as strict:
        if other_thread:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(refused).result(timeout=10)
        else:
            refused()
        assert strict.strict_current()
        assert not calls and service.storage.placements() == before
        assert original.read_bytes() == data
        assert not target.mount.exists()
        assert not (original.parent / ".cifereca-staging").exists()
        assert path.read_bytes() == lock_bytes

    result = run()
    if operation == "transform":
        assert calls == ["plan", "transform"] and result.artifact_id != source.artifact_id
    else:
        assert calls == ["import"] and result.ok is True
        assert (target.mount / "Book.epub").read_bytes() == data
    assert original.read_bytes() == data
    assert service.storage.placement_get(pid)["path"] == str(original)
    with InterProcessLock(path, existing_nofollow=True) as strict:
        assert strict.strict_current()
