"""#8524: real cross-thread consumers compete with the strict native lease.

This is disposable Core evidence, not a production authority or a claim that
every reader participates. No supplier, network, or real library is involved.
"""
from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.config import Config
from cifereca.core.canonical_relink import (
    CanonicalRelinkRejected, relink_verified_canonical,
)
from cifereca.core.runtime import CiferecaCore
from cifereca.locking import InterProcessLock, LockBusyError
from cifereca.paths import acquisition_lock_file
from cifereca.providers import ProviderConfigurationError
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_8507_isolated_organizer_authority import _durable_authority


@pytest.fixture
def pilot_core(tmp_path, monkeypatch):
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv("XDG_" + name + "_HOME", str(tmp_path / name.lower()))
    root = tmp_path / "library"
    root.mkdir()
    config_path = tmp_path / "config.json"
    config = Config(config_path)
    config.set("library.directory", str(root))
    config.set("providers.accounts", [])
    config.set("identities", [
        {"id": "A", "label": "A", "directory_name": "A"},
        {"id": "B", "label": "B", "directory_name": "B"},
    ])
    config.save()
    with CiferecaCore.open(
        config_path=config_path, database_path=tmp_path / "state.sqlite",
        builtin_ui=False, no_plugins=True, activate_plugins=False,
        diagnostics_enabled=False,
    ) as core:
        service = core.library
        source = root / "A" / "Acquisitions" / "opaque.epub"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(_book(TYPED).getvalue())
        assert service.catalog_index_path(
            source, title="Roman commun", item_id="pilot-local",
            identity_id="A", provider_id="local")["status"] == "indexed"
        pending = source.with_name("pending.epub")
        pending.write_bytes(source.read_bytes())
        lock_path = acquisition_lock_file()
        with InterProcessLock(lock_path):
            pass
        yield core, root, source, pending, lock_path


def _snapshot(core, root):
    files = {path.relative_to(root): path.read_bytes()
             for path in root.rglob("*") if path.is_file()}
    return (files, core.storage.placements(), core.storage.catalog_entries(),
            _durable_authority(core.storage))


@pytest.mark.parametrize("consumer", [
    "scan", "index", "transfer", "import", "relink",
])
@pytest.mark.parametrize("other_thread", [False, True])
def test_consumer_refuses_while_strict_worker_owns_common_lease(pilot_core, consumer, other_thread):
    core, root, source, pending, lock_path = pilot_core
    service = core.library
    placement = core.storage.placement_for_path(source)["placement_id"]
    before = _snapshot(core, root)
    lock_bytes = lock_path.read_bytes()

    def contend():
        # Real consumers must refuse both foreign-thread contention and
        # same-thread borrowing of the native strict lease.
        if consumer == "scan":
            with pytest.raises(LockBusyError):
                service.catalog_scan()
        elif consumer == "index":
            with pytest.raises(LockBusyError):
                service.catalog_index_path(
                    pending, title="Pending", item_id="pending",
                    identity_id="A", provider_id="local")
        elif consumer == "transfer":
            with pytest.raises(LockBusyError):
                service.materialize_to_identity(placement, "B")
        elif consumer == "import":
            # Deliberately nonexistent ACSM: this asserts the public busy
            # boundary before parsing or any provider work, not import success.
            with pytest.raises(ProviderConfigurationError, match="Bibliothèque occupée"):
                service.import_acsm(root / "absent.acsm", identity_id="A")
        else:
            # Syntactically valid but deliberately ungranted relink request.
            # The busy refusal must precede SQL/right/path inspection.
            with pytest.raises(CanonicalRelinkRejected, match="canonical_relink_busy"):
                relink_verified_canonical(
                    core.storage, provider_id="local", library_root=root,
                    identity_id="A", credential_id="local", account_id="local",
                    edition_id="edition", right_id="right", branch_id="branch",
                    placement_id=placement, new_path=pending,
                    confirmation="0" * 64)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with InterProcessLock(lock_path, existing_nofollow=True) as lease:
            assert lease.strict_current()
            if other_thread:
                pool.submit(contend).result(timeout=10)
            else:
                contend()
            assert lease.strict_current()
            assert lock_path.read_bytes() == lock_bytes
            # Failed import may record diagnostic telemetry; compare actual
            # library bytes, placements, catalogue and durable authority.
            assert _snapshot(core, root) == before
            assert core.storage.placement_for_path(pending) is None
        # Real positive control: a valid targeted catalogue writer can
        # acquire the released lease in the very same competing worker.
        result = pool.submit(
            service.catalog_index_path, pending, title="Pending",
            item_id="pending", identity_id="A", provider_id="local",
        ).result(timeout=10)
        assert result["status"] == "indexed"
        assert core.storage.placement_for_path(pending) is not None
        assert source.read_bytes() == before[0][source.relative_to(root)]


def test_public_normalize_does_not_borrow_native_lease(pilot_core):
    from cifereca.artifact_runtime import LibraryMaintenanceBrokerImpl, _LibraryFilenameConflict
    from cifereca.plugin_api import LibraryMutationRequest

    core, root, source, _, lock_path = pilot_core
    row = core.storage.placement_for_path(source)
    entry, = core.storage.catalog_entries(placement_id=row["placement_id"])
    core.storage.catalog_entry_put({**entry, "title": "Roman commun", "author": "Autrice"})
    writer = LibraryMaintenanceBrokerImpl(core.library)
    plan = writer.plan(LibraryMutationRequest(
        "normalize_filename", placement_id=row["placement_id"]))
    before = _snapshot(core, root)
    lock_bytes = lock_path.read_bytes()
    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        with pytest.raises(_LibraryFilenameConflict, match="Bibliothèque occupée"):
            writer.run(plan)
        assert _snapshot(core, root) == before
        assert strict.strict_current() and lock_path.read_bytes() == lock_bytes
    with InterProcessLock(lock_path) as ordinary:
        assert ordinary.consumer_current()
        result = writer.run(plan)
        assert result.ok is True
        assert ordinary.consumer_current()
