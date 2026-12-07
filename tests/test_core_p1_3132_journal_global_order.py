"""P1 #3132: chronological order is applied across the ENTIRE journal before paging.

Synthetic rotated local log only; no GTK, HTTP, provider or Core mutation.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from cifereca.brokers import DiagnosticsBrokerImpl
from cifereca.core.diagnostic_journal import query_journal


def _line(n):
    instant = datetime(2026, 10, 26, 9, 0) + timedelta(seconds=n)
    return (
        instant.strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
        + f" ERROR cifereca [Worker] BNF ACSM HTTP 403 item-{n:03d}\n"
    )


def test_newest_first_is_server_wide_not_reversed_oldest_50(tmp_path, monkeypatch):
    path = tmp_path / "cifereca.log"
    (tmp_path / "cifereca.log.1").write_text(
        "".join(_line(i) for i in range(70)), encoding="utf-8",
    )
    path.write_text("".join(_line(i) for i in range(70, 135)), encoding="utf-8")
    assert query_journal(path)["total"] == 135
    assert query_journal(path, limit=1)["events"][0]["message"].endswith("item-000")
    descending = query_journal(path, search="BNF ACSM", sort_order="desc", limit=50)
    assert descending["total"] == 135
    assert descending["has_more"] is True
    assert [e["message"].split("item-")[1] for e in descending["events"]] == [
        f"{i:03d}" for i in range(134, 84, -1)
    ]
    second = query_journal(path, search="BNF ACSM", sort_order="desc",
                           offset=50, limit=50)
    third = query_journal(path, search="BNF ACSM", sort_order="desc",
                          offset=100, limit=50)
    assert [e["message"].split("item-")[1] for e in second["events"]] == [
        f"{i:03d}" for i in range(84, 34, -1)
    ]
    assert [e["message"].split("item-")[1] for e in third["events"]] == [
        f"{i:03d}" for i in range(34, -1, -1)
    ]
    assert third["has_more"] is False and third["next_offset"] is None
    assert len({
        e["event_id"]
        for page in (descending, second, third)
        for e in page["events"]
    }) == 135

    # Public Core broker uses exactly the same global physical source.
    monkeypatch.setattr("cifereca.paths.log_file", lambda: path)
    broker = DiagnosticsBrokerImpl(SimpleNamespace(diagnostics=None))
    latest = broker.events(source="journal", search="BNF", sort_order="desc", limit=1)
    assert latest["total"] == 135
    assert latest["events"][0]["event_id"] == descending["events"][0]["event_id"]
    assert broker.events(source="journal", search="BNF", limit=1)["events"][0]["message"].endswith("item-000")


def test_equal_timestamps_preserve_physical_tie_order_or_exact_reverse(tmp_path):
    line = "2026-10-26 09:00:00,123 ERROR cifereca [Worker] "
    path = tmp_path / "cifereca.log"
    (tmp_path / "cifereca.log.1").write_text(
        line + "oldest\n" + line + "second\n", encoding="utf-8",
    )
    path.write_text(line + "third\n" + line + "newest\n", encoding="utf-8")
    oldest = query_journal(path, limit=10)["events"]
    latest = query_journal(path, sort_order="desc", limit=10)["events"]
    assert [e["message"] for e in oldest] == ["oldest", "second", "third", "newest"]
    assert [e["message"] for e in latest] == ["newest", "third", "second", "oldest"]
    assert [e["event_id"] for e in latest] == [e["event_id"] for e in reversed(oldest)]


@pytest.mark.parametrize("bad", ("reversed", "", None, True, 3, ["desc"]))
def test_bad_global_order_fails_closed_without_accessing_log(tmp_path, monkeypatch, bad):
    import cifereca.core.diagnostic_journal as journal
    monkeypatch.setattr(
        journal, "_events",
        lambda _path: pytest.fail("Bad order must be rejected before journal I/O"),
    )
    with pytest.raises(ValueError, match="invalid journal sort order"):
        query_journal(tmp_path / "cifereca.log", sort_order=bad)



def test_opening_identity_rollup_across_rotations_and_pages(tmp_path):
    import json
    from cifereca.core.diagnostic_journal import export_raw_journal

    def receipt(number, status="success", **overrides):
        detail = dict(schema_version=1, operation_kind="opening_sync",
                      phase="identity_persisted", scope_kind="identity_run",
                      account_scope="not_attested", run_ref=f"sync:{number:032x}")
        detail.update(overrides)
        envelope = dict(schema_version=1, category="SYNC", operation="opening sync identity",
                        status=status, message="phase identité", detail=detail)
        return "2026-10-26 09:00:00,000 INFO cifereca [Worker] DIAG_JSON " + json.dumps(envelope) + "\n"

    path = tmp_path / "cifereca.log"
    rotated = tmp_path / "cifereca.log.1"
    rotated.write_text("".join(receipt(n, "partial" if n % 2 else "success") for n in range(60)),
                       encoding="utf-8")
    path.write_text(receipt(0) + receipt(1, "failed") + receipt(60, "failed")
                    + receipt(61, "unknown") + receipt(62, run_ref="PRIVATE_INVALID")
                    + _line(99), encoding="utf-8")
    before = (rotated.read_bytes(), path.read_bytes())
    expected = dict(observations=65, success=30, partial=29, failed=1, unknown=1,
                    repeated=2, conflict=1, invalid=1)
    first = query_journal(path, limit=50)
    assert first["total"] == 66
    assert len(first["events"]) == 50
    assert first["opening_identity_rollup"] == expected
    assert query_journal(path, offset=50, limit=50, sort_order="desc")["opening_identity_rollup"] == expected
    assert query_journal(path, search="phase identité")["opening_identity_rollup"] == expected
    assert "opening_identity_rollup" not in query_journal(path, search="BNF ACSM")
    assert "PRIVATE_INVALID" not in repr(expected)
    assert b"PRIVATE_INVALID" in export_raw_journal(path)
    assert before == (rotated.read_bytes(), path.read_bytes())


def test_opening_identity_rollup_nonfinite_payload_is_invalid():
    from cifereca.core.diagnostic_journal import _opening_identity_rollup
    event = dict(source="journal", module="SYNC", operation="opening sync identity",
                 status="success", detail=dict(schema_version=1, operation_kind="opening_sync",
                 phase="identity_persisted", scope_kind="identity_run", account_scope="not_attested",
                 run_ref="sync:" + "0" * 32, extra=float("nan")))
    counts = _opening_identity_rollup([event])
    assert counts["invalid"] == 1
    assert counts["success"] == 0


def test_opening_mission_rollup_is_global_and_separate_from_identity(tmp_path):
    import json
    from cifereca.core.diagnostic_journal import export_raw_journal

    def receipt(number, status="returned", **overrides):
        detail = dict(schema_version=1, operation_kind="opening_sync",
                      phase="mission_terminal", scope_kind="opening_mission",
                      account_scope="not_attested", adept_coverage="not_attested",
                      mission_ref=f"opening:{number:032x}", execution_status=status,
                      mode="fast")
        detail.update(overrides)
        envelope = dict(schema_version=1, category="SYNC", operation="opening sync mission",
                        status=status, message="terminal mission", detail=detail)
        return "2026-10-26 09:00:00,000 INFO cifereca [Worker] DIAG_JSON " + json.dumps(envelope) + "\n"

    path = tmp_path / "cifereca.log"
    rotated = tmp_path / "cifereca.log.1"
    rotated.write_text("".join(receipt(n) for n in range(60)), encoding="utf-8")
    path.write_text(receipt(0) + receipt(1, "failed") + receipt(60, "busy")
                    + receipt(61, "cancelled") + receipt(62, "failed")
                    + receipt(63, execution_status="success") + _line(99), encoding="utf-8")
    expected = dict(observations=66, returned=59, busy=1, cancelled=1, failed=1,
                    repeated=2, conflict=1, invalid=1)
    before = (rotated.read_bytes(), path.read_bytes())
    first = query_journal(path, limit=50)
    assert first["total"] == 67
    assert first["opening_mission_rollup"] == expected
    assert query_journal(path, offset=50, sort_order="desc")["opening_mission_rollup"] == expected
    assert query_journal(path, search="terminal mission")["opening_mission_rollup"] == expected
    assert "opening_mission_rollup" not in query_journal(path, search="BNF ACSM")
    assert "opening_identity_rollup" not in first
    assert b'"execution_status": "success"' in export_raw_journal(path)
    assert before == (rotated.read_bytes(), path.read_bytes())
