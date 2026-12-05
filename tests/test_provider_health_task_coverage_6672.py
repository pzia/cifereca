"""Task-window completeness is a positive producer receipt, never a reset."""
from io import BytesIO
import json
from zipfile import ZipFile

import httpx
import pytest

from cifereca import http_trace, logging_utils
from cifereca.diagnostic_task_context import diagnostic_task_scope, diagnostic_task_reference
from cifereca.core.provider_health_replay import CapturedReadTransport, ReplayUnavailable


URL = "https://fixture.invalid/read"


@pytest.fixture
def capture(monkeypatch):
    trace = http_trace.HTTPTraceCapture(metadata_limit=512)
    monkeypatch.setattr(http_trace, "HTTP_TRACE", trace)
    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    generation = [0]
    monkeypatch.setattr(logging_utils, "trace_disable_generation", lambda: generation[0])
    return trace, generation


def _omit(trace):
    assert trace.begin(httpx.Request("GET", URL, headers={"x-large": "x" * 2048}), "fixture") is None


def _read(trace):
    exchange = trace.begin(httpx.Request("GET", URL), "fixture")
    assert exchange is not None
    exchange.finish_body("request", "complete")
    exchange.response(httpx.Response(200, headers={"content-type": "text/plain"}))
    exchange.observe("response", b"fixture")
    exchange.finish_body("response", "complete")
    exchange.terminal("complete")
    return exchange


def _payload(trace, ref):
    snapshot = trace.snapshot_for_task(ref)
    snapshot["session_ref"] = ref
    return http_trace.build_http_trace_zip(snapshot)


@pytest.mark.parametrize("when", ["before", "after", "both"])
def test_other_window_omissions_are_preserved_but_do_not_invalidate_clean_task(capture, when):
    trace, _ = capture
    if when in ("before", "both"):
        _omit(trace)
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        _read(trace)
    if when in ("after", "both"):
        _omit(trace)
    payload = _payload(trace, ref)
    with ZipFile(BytesIO(payload)) as archive:
        index = json.loads(archive.read("index.json"))
    assert index["omitted_exchanges"] == (2 if when == "both" else 1)
    assert index["task_coverage"]["task_ref"] == ref
    assert index["task_coverage"]["omissions_at_open"] == index["task_coverage"]["omissions_at_close"]
    tape = CapturedReadTransport(payload, evidence_ref=ref, producer="fixture")
    assert tape.read_recorded("GET", URL).content == b"fixture"
    tape.require_complete()
    assert trace.snapshot()["omitted_exchanges"] == index["omitted_exchanges"]
    assert "task_coverage" not in trace.snapshot()


@pytest.mark.parametrize("defect", ["same_task", "nested_task", "trace_interrupted", "unfinished", "failed", "late_exchange", "exception"])
def test_no_receipt_for_unqualified_window(capture, defect, monkeypatch):
    trace, generation = capture
    _omit(trace)
    try:
        with diagnostic_task_scope():
            ref = diagnostic_task_reference()
            exchange = _read(trace)
            if defect == "same_task":
                _omit(trace)
            elif defect == "nested_task":
                with diagnostic_task_scope():
                    _omit(trace)
            elif defect == "trace_interrupted":
                generation[0] += 1
            elif defect == "unfinished":
                exchange.entry["outcome"] = "in_progress"
            elif defect == "failed":
                raise RuntimeError("fixture")
            elif defect == "exception":
                class BrokenRequest:
                    @property
                    def url(self):
                        raise RuntimeError("fixture")
                assert trace.begin(BrokenRequest(), "fixture") is None
    except RuntimeError:
        assert defect == "failed"
    if defect == "late_exchange":
        from cifereca import diagnostic_task_context
        monkeypatch.setattr(diagnostic_task_context, "diagnostic_task_reference", lambda: ref)
        _read(trace)
    snapshot = trace.snapshot_for_task(ref)
    assert snapshot["task_coverage"] is None
    if defect == "exception":
        assert snapshot["omitted_exchanges"] == 2
    snapshot["session_ref"] = ref
    with pytest.raises(ReplayUnavailable, match="replay_incomplete"):
        CapturedReadTransport(http_trace.build_http_trace_zip(snapshot), evidence_ref=ref, producer="fixture")


@pytest.mark.parametrize("change", ["legacy", "wrong_ref", "count", "delta", "interrupted", "extra", "type"])
def test_invalid_or_legacy_coverage_cannot_waive_global_omissions(capture, change):
    trace, _ = capture
    _omit(trace)
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        _read(trace)
    snapshot = trace.snapshot_for_task(ref)
    assert "task_coverage" in snapshot
    coverage = snapshot["task_coverage"]
    if change == "legacy":
        del snapshot["task_coverage"]
    elif change == "wrong_ref":
        coverage["task_ref"] = "other"
    elif change == "count":
        coverage["recorded_exchanges"] += 1
    elif change == "delta":
        coverage["omissions_at_close"] += 1
    elif change == "interrupted":
        coverage["trace_continuous"] = False
    elif change == "extra":
        coverage["unexpected"] = True
    else:
        coverage["omissions_at_open"] = True
    snapshot["session_ref"] = ref
    with pytest.raises(ReplayUnavailable, match="replay_incomplete"):
        CapturedReadTransport(http_trace.build_http_trace_zip(snapshot), evidence_ref=ref, producer="fixture")


@pytest.mark.parametrize("defect", ["late_omitted", "late_disabled", "reference_failure", "zero_omissions_interrupted"])
def test_scoped_receipt_refuses_late_or_unattributed_requests(capture, defect, monkeypatch):
    from cifereca import diagnostic_task_context
    trace, generation = capture
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        _read(trace)
        if defect == "zero_omissions_interrupted":
            generation[0] += 1
        if defect == "reference_failure":
            with monkeypatch.context() as patch:
                patch.setattr(diagnostic_task_context, "diagnostic_task_reference", lambda: None)
                assert trace.begin(httpx.Request("GET", URL), "fixture") is None
    if defect == "late_omitted":
        monkeypatch.setattr(diagnostic_task_context, "diagnostic_task_reference", lambda: ref)
        _omit(trace)
    elif defect == "late_disabled":
        monkeypatch.setattr(diagnostic_task_context, "diagnostic_task_existing_reference", lambda: ref)
        monkeypatch.setattr(http_trace, "_trace_active", lambda: False)
        assert trace.begin(httpx.Request("GET", URL), "fixture") is None
    snapshot = trace.snapshot_for_task(ref)
    assert snapshot["task_coverage"] is None
    snapshot["session_ref"] = ref
    with pytest.raises(ReplayUnavailable, match="replay_incomplete"):
        CapturedReadTransport(http_trace.build_http_trace_zip(snapshot), evidence_ref=ref, producer="fixture")


def test_vault_keeps_global_count_and_authenticates_scoped_receipt(capture, tmp_path):
    from cifereca.core.provider_health_projection import PassiveHealth, Scope, Observation, Outcome
    from cifereca.core.capture_vault_service import CoreCaptureVault
    from cifereca.plugin_api.capture_vault import CaptureScope

    trace, _ = capture
    with diagnostic_task_scope():
        ref = diagnostic_task_reference()
        _read(trace)
    _omit(trace)
    health = PassiveHealth()
    health.set_enabled(True)
    scope = Scope("fixture", "instance", "account", "owner", "loans")
    exact = CaptureScope("fixture", "instance", "account", "owner")
    health.observe(scope, Observation(Outcome.AUTH, "1", "now", ref), lease=health.lease())
    vault = CoreCaptureVault(tmp_path / "vault", tmp_path / "keys",
                             authorize_scope=lambda *_: True, health=health)
    try:
        port = vault.for_plugin("ui.page.diagnostics")
        capture_id = port.archive_provider_trace(exact, "loans", ref, consented=True)
        payload = port.read(exact, capture_id).payload
        with ZipFile(BytesIO(payload)) as archive:
            index = json.loads(archive.read("index.json"))
        assert index["omitted_exchanges"] == 1
        assert index["task_coverage"]["task_ref"] == ref
        tape = CapturedReadTransport(payload, evidence_ref=ref, producer="fixture")
        assert tape.read_recorded("GET", URL).content == b"fixture"
        tape.require_complete()
        assert health.snapshot(scope)[0].capture_id == capture_id
    finally:
        vault.close()
