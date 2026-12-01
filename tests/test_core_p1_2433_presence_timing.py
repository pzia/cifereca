"""#2433: phase attribution without any reuse of physical or SQL evidence."""
import json
import logging
from types import SimpleNamespace as NS

import pytest

from cifereca.core import canonical_presence_timing as timing
from cifereca.core import convergence_verified_presence as presence
from cifereca.diagnostic_task_context import diagnostic_task_scope
from tests.test_core_p0_3171_atomic_publication_v14 import BYTES, new_source, publish, register, target
from tests.test_core_p0_3171_verified_presence_v14 import store


PREFIX = "TRACE canonical presence timing "


def _events(caplog):
    return [json.loads(row.message[len(PREFIX):]) for row in caplog.records
            if row.message.startswith(PREFIX)]


def test_three_plans_measure_fresh_physical_evidence(store, tmp_path, caplog, monkeypatch):
    source, snapshot = new_source()
    register(store, "A", "seller", "card-A")
    path = target(tmp_path, "A")
    root = tmp_path / "EBooks"
    publish(store, root, path, source, snapshot)
    service = NS(registry=NS(maybe_get=lambda provider: NS(descriptor=NS(id=provider))))
    account = NS(provider_id="seller")
    original = presence._verified_copy
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(presence, "_verified_copy", counted)
    with caplog.at_level(logging.INFO, logger="cifereca"), diagnostic_task_scope():
        for phase in ("observation", "offer_preflight", "execution"):
            if phase == "execution":
                # Same size, different bytes. The third phase must verify again.
                path.write_bytes(bytes([BYTES[0] ^ 1]) + BYTES[1:])
            with timing.presence_phase(service, account, phase):
                plan = presence.plan_existing_verified_presence(store, snapshot, library_root=root)
            assert plan.decisions[0].provider_satisfied is (phase != "execution")
        presence.plan_existing_verified_presence(store, snapshot, library_root=root)
    rows = _events(caplog)
    assert [row["phase"] for row in rows] == ["observation", "offer_preflight", "execution"]
    assert calls == [1, 1, 1, 1]
    assert len({row["task_ref"] for row in rows}) == 1
    assert [row["checked_placements"] for row in rows] == [1, 1, 1]
    assert [row["verified_placements"] for row in rows] == [1, 1, 0]
    assert [row["expected_bytes"] for row in rows] == [len(BYTES)] * 3
    assert [row["verified_bytes"] for row in rows] == [len(BYTES), len(BYTES), 0]
    for row in rows:
        assert row["returned"] is True
        assert row["provider_id"] == "seller"
        assert timing._FIELDS <= set(row)
        assert all(type(row[key]) is int and row[key] >= 0 for key in timing._FIELDS)
    assert str(path) not in json.dumps(rows)
    assert "card-A" not in json.dumps(rows)
    assert timing._PHASE.get() is timing._SAMPLES.get() is None


@pytest.mark.parametrize("broken", ["clock", "logger", "neither"])
def test_measurement_never_replaces_original_failure(monkeypatch, broken):
    error = RuntimeError("private operation error")
    if broken == "clock":
        monkeypatch.setattr(timing, "monotonic_ns", lambda: (_ for _ in ()).throw(ValueError()))
    elif broken == "logger":
        monkeypatch.setattr(timing._LOG, "info", lambda *a, **k: (_ for _ in ()).throw(ValueError()))

    @timing.timed_presence_plan
    def fail():
        with timing.measure_presence("sql_read_ms"):
            raise error

    service = NS(registry=NS(maybe_get=lambda _: None))
    with pytest.raises(RuntimeError) as caught:
        with timing.presence_phase(service, NS(provider_id="private-credential"), "execution"):
            fail()
    assert caught.value is error
    assert timing._PHASE.get() is timing._SAMPLES.get() is None
