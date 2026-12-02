"""#8543: fresh multi-reference enumeration and exact runtime readmission."""
from types import SimpleNamespace as NS

import pytest
from cifereca.core import adept_profiles
from cifereca.plugin_api import AttentionRequired
from cifereca.services import LibraryService


def test_multi_reference_resolution_uses_one_fresh_profile_list():
    calls = []
    inventory = [{"profile_id": "id-a", "name": "a"},
                 {"profile_id": "id-b", "name": "b"}]

    def list_profiles():
        calls.append("profile list")
        return [dict(p) for p in inventory]

    core = NS(identity_by_id=lambda iid: object(), kobo_profiles=list_profiles,
              _adept_profile_row=lambda ref, profiles=None: adept_profiles.profile_row(
                  ref, profiles, list_profiles=list_profiles),
              _adept_inventory_candidates=lambda row, profiles, refs: profiles)
    row = {"identity_id": "alice", "provider_id": "provider", "credential_id": "card"}
    resolve = LibraryService.adept_inventory_candidates_for_acquisition
    assert resolve(core, row, profile_references=("id-a", "id-b")) == inventory
    assert calls == ["profile list"]
    inventory[1]["profile_id"] = "id-c"
    with pytest.raises(AttentionRequired) as exc:
        resolve(core, row, profile_references=("id-a", "id-b"))
    assert exc.value.code == "adept_origin_profile_missing"
    assert calls == ["profile list", "profile list"]


@pytest.mark.parametrize("phase", ["before", "during"])
@pytest.mark.parametrize("change", ["manager", "generation", "same_name_new_id"])
def test_lease_rejects_rebinding_even_when_profile_name_is_unchanged(phase, change):
    calls = []
    profile = {"profile_id": "id-a", "name": "a"}
    descriptor = NS(id="runtime.synthetic", type="runtime.adapter",
                    capabilities=("loan.inventory.readonly",))
    status = NS(descriptor=descriptor, enabled=True, state="ready")

    def mutate():
        if change == "manager":
            core._plugin_manager = NS(**vars(manager))
        elif change == "generation":
            manager.registry_generation += 1
        else:
            profile["profile_id"] = "id-b"

    def inventory(names):
        calls.append(names)
        if phase == "during":
            mutate()
        return {"complete": True, "profiles": []}

    runtime = NS(loan_inventories=inventory)
    manager = NS(registry_generation=1, candidates=lambda *a, **k: [status],
                 status=lambda pid: status, service=lambda pid: runtime)
    core = NS(_plugin_manager=manager, identity_by_id=lambda iid: object(),
              adept_inventory_candidates_for_acquisition=lambda *a, **k: [dict(profile)],
              _adept_profile_name=adept_profiles.profile_name)
    row = {"identity_id": "alice", "provider_id": "provider", "credential_id": "card"}
    read = LibraryService.adept_inventory_reader_for_acquisition(core, row)
    if phase == "before":
        mutate()
    with pytest.raises(AttentionRequired) as exc:
        read(["a"])
    assert exc.value.code == "adept_inventory_unavailable"
    assert len(calls) == (0 if phase == "before" else 1)
