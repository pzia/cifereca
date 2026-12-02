"""#2433: short-circuit only existential preflight; B stays exhaustive."""
import json
import logging
from types import SimpleNamespace as NS

import pytest

from cifereca.core import canonical_presence_timing as timing
from cifereca.core import convergence_verified_presence as presence
from tests.test_core_p0_3171_atomic_publication_v14 import (
    BYTES, new_source, publish, register, target,
)
from tests.test_core_p0_3171_verified_presence_v14 import store


@pytest.mark.parametrize("validity", [(True, True), (False, True), (True, False), (False, False)])
def test_first_witness_only_in_offer_preflight(store, tmp_path, monkeypatch, caplog, validity):
    source, snapshot = new_source()
    register(store, "A", "seller", "card-A")
    root = tmp_path / "EBooks"
    path = target(tmp_path, "A")
    publish(store, root, path, source, snapshot)
    other = path.with_name("other-copy.pdf")
    other.write_bytes(BYTES)
    store.placement_put({"path": str(other), "identity_id": "A", "state": "present",
                         "artifact_id": store.placement_for_path(path)["artifact_id"]})
    paths = sorted((path, other), key=lambda p: store.placement_for_path(p)["placement_id"])
    for p, valid in zip(paths, validity):
        if not valid:
            p.write_bytes(bytes([BYTES[0] ^ 1]) + BYTES[1:])
    original = presence._verified_copy
    checked = []
    def counted(path_text, **kwargs):
        checked.append(path_text)
        return original(path_text, **kwargs)
    monkeypatch.setattr(presence, "_verified_copy", counted)
    service = NS(registry=NS(maybe_get=lambda provider: NS(descriptor=NS(id=provider))))
    with caplog.at_level(logging.INFO, logger="cifereca"):
        with timing.presence_phase(service, NS(provider_id="seller"), "offer_preflight"):
            satisfied = presence._verified_sources_for_offer_preflight(store, snapshot, library_root=root)
    expected_checked = 1 if validity[0] else 2
    assert len(checked) == expected_checked
    prefix = "TRACE canonical presence timing "
    event, = [json.loads(row.message[len(prefix):]) for row in caplog.records
              if row.message.startswith(prefix)]
    assert event["checked_placements"] == expected_checked
    assert event["unexamined_placements"] == 2 - expected_checked
    assert event["verified_placements"] == int(any(validity))
    checked.clear()
    full = presence.plan_existing_verified_presence(store, snapshot, library_root=root)
    assert len(checked) == 2
    assert satisfied == frozenset(d.source for d in full.decisions if d.provider_satisfied)
    assert len(full.decisions[0].placement_ids) == sum(validity)
    # Mutations after preflight cannot be hidden by a cross-phase cache.
    for p in paths:
        p.write_bytes(bytes([BYTES[0] ^ 1]) + BYTES[1:])
    assert not presence.plan_existing_verified_presence(store, snapshot, library_root=root).decisions[0].provider_satisfied
    assert not presence._verified_sources_for_offer_preflight(store, snapshot, library_root=root)


def test_offer_preflight_rechecks_database_after_hash(store, tmp_path, monkeypatch):
    source, snapshot = new_source()
    register(store, "A", "seller", "card-A")
    root = tmp_path / "EBooks"
    path = target(tmp_path, "A")
    publish(store, root, path, source, snapshot)
    original = presence._verified_copy
    def rebound(*args, **kwargs):
        valid = original(*args, **kwargs)
        with store._lock, store._connect() as db:
            db.execute("UPDATE provider_connections SET identity_id='other-identity' "
                       "WHERE provider_id='seller' AND credential_id='card-A'")
        return valid
    monkeypatch.setattr(presence, "_verified_copy", rebound)
    with pytest.raises(ValueError, match="canonical_presence_snapshot_changed"):
        presence._verified_sources_for_offer_preflight(store, snapshot, library_root=root)
