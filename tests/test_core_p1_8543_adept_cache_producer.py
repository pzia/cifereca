"""#8543: batch cache never crosses an observed producer replacement."""
import pytest
from types import SimpleNamespace as NS
from cifereca.core.adept_inventory_reconciliation import _same_inventory_producer


@pytest.mark.parametrize("change,expected", [
    ("none", True), ("manager", False), ("generation", False),
    ("plugin", False), ("runtime", False), ("profile", False),
    ("unknown_generation", False), ("missing_witness", False),
])
def test_exact_inventory_producer_witness(change, expected):
    manager, runtime = NS(), NS()
    prior = (manager, 1, "runtime", runtime, (("id-a", "name"),))
    current = list(prior)
    if change == "manager":
        current[0] = NS()
    elif change == "generation":
        current[1] = 2
    elif change == "plugin":
        current[2] = "other"
    elif change == "runtime":
        current[3] = NS()
    elif change == "profile":
        current[4] = (("id-b", "name"),)
    elif change == "unknown_generation":
        current[1] = None
    elif change == "missing_witness":
        current = None
    assert _same_inventory_producer(prior, tuple(current) if current else None) is expected

@pytest.mark.parametrize("change,expected_reads", [
    ("none", 1), ("runtime", 2), ("generation", 2), ("unknown", 2),
    ("failed_replacement", 3),
])
def test_batch_cache_rechecks_real_lease_witness(tmp_path, change, expected_reads):
    from cifereca.core.adept_inventory_reconciliation import reconcile_adept_acquisition
    from cifereca.core import adept_profiles
    from cifereca.plugin_api import AttentionRequired
    from cifereca.services import LibraryService

    path = tmp_path / "synthetic.epub"
    path.write_bytes(b"synthetic")
    calls, writes = [], []
    profile = {"profile_id": "stable-id", "name": "profile"}
    status = NS(enabled=True, state="ready",
                descriptor=NS(id="runtime.synthetic", type="runtime.adapter",
                               capabilities=("loan.inventory.readonly",)))
    state = {"fail": False}

    def inventory(names):
        calls.append(tuple(names))
        if state["fail"]:
            raise RuntimeError("synthetic read failure")
        return {"complete": True, "profiles": []}

    runtime = NS(loan_inventories=inventory)
    state["runtime"] = runtime
    manager = NS(registry_generation=1, candidates=lambda *a, **k: [status],
                 status=lambda pid: status, service=lambda pid: state["runtime"])
    core = NS(_plugin_manager=manager, identity_by_id=lambda iid: object(),
              adept_inventory_candidates_for_acquisition=lambda *a, **k: [dict(profile)],
              _adept_profile_name=adept_profiles.profile_name,
              _adept_profile_ref=adept_profiles.profile_reference,
              _adept_acquisition_path=lambda row: path,
              storage=NS(acquisition_put=writes.append),
              diagnostics=NS(add=lambda *a, **k: None))
    core.adept_inventory_reader_for_acquisition = lambda row, **kw: (
        LibraryService.adept_inventory_reader_for_acquisition(core, row, **kw))
    row = {"acquisition_id": "a", "identity_id": "alice", "provider_id": "provider",
           "credential_id": "card", "account_id": "primary", "metadata": {}}
    cache = {}

    def reconcile():
        return reconcile_adept_acquisition(
            core, row, cache=cache, match_local_book=lambda *a: [],
            AttentionRequired=AttentionRequired, time=NS(time=lambda: 1))

    assert reconcile()["status"] == "unresolved"
    if change in ("runtime", "failed_replacement"):
        state["runtime"] = NS(loan_inventories=inventory)
    elif change == "generation":
        manager.registry_generation += 1
    elif change == "unknown":
        manager.registry_generation = None
    if change == "failed_replacement":
        state["fail"] = True
        with pytest.raises(RuntimeError, match="synthetic read failure"):
            reconcile()
        assert not any(key[0] == "adept_inventory" for key in cache)
        state["fail"] = False
    assert reconcile()["status"] == "unresolved"
    assert len(calls) == expected_reads
    assert path.read_bytes() == b"synthetic"
