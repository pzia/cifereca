"""#7161: real runtime preflight is a fresh, read-only capability probe.

No Adobe subprocess, signed URL, token, file or production loan is used.
"""
from types import SimpleNamespace as NS

import pytest

from cifereca_kobo_adept_runtime import KoboAdeptError, KoboAdeptRuntime
from cifereca.plugin_api import AdeptFulfillmentNotSubmitted, AttentionRequired, RuntimeDispatchNotSubmitted


def caps(*, names, available=True):
    return {"capabilities": {
        "download": {
            "http": {"available": True},
            "acsm": {"available": available},
        },
        "adept": {"fetch_capable_profiles": names},
    }}


def rig(refreshed, destination, events=None):
    def report(*args, **kwargs):
        if events is not None:
            events.append((args, kwargs))

    runtime = KoboAdeptRuntime(NS(
        config={"command": ["kobo-adept"]}, logger=None,
        report_diagnostic=report,
    ))
    runtime.contract_version = 8
    runtime._capabilities_cache = caps(names=["stale-reader"])
    calls = []

    def fake_json(argv, **kwargs):
        calls.append(list(argv))
        if argv == ["capabilities", "--json"]:
            runtime.last_run_diagnostic = {
                "operation": "capabilities", "returncode": 0,
            }
            return refreshed
        if argv == ["download", "request", "-", "--json"]:
            assert kwargs["payload"]["profile"] == "reader-a"
            return {"ok": True, "artifact": {"path": str(destination)}}
        pytest.fail("unexpected/possibly mutating command")
    runtime.run_json = fake_json
    return runtime, calls


def request(destination, profile="reader-a"):
    return {
        "schema_version": 2,
        "source": {"type": "acsm", "path": "/synthetic/token.acsm"},
        "destination": str(destination),
        "format": "epub", "profile": profile,
    }


def test_fresh_capabilities_replace_cached_negative_before_download(tmp_path):
    target = tmp_path / "chosen.epub"
    runtime, calls = rig(caps(names=["reader-a"]), target)
    assert runtime.download_request(request(target))["ok"] is True
    assert calls == [["capabilities", "--json"],
                     ["download", "request", "-", "--json"]]


@pytest.mark.parametrize("refreshed,profile,code", [
    (caps(names=[]), "reader-a", "adept_profile_required"),
    (caps(names=["other-reader"]), "reader-a", "adept_profile_required"),
    (caps(names=["reader-a"], available=False), "reader-a", "unsupported_format"),
    (caps(names="reader-a"), "reader-a", "kobo_adept_invalid_response"),
    (caps(names=["reader-a", "reader-a"]), "reader-a",
     "kobo_adept_invalid_response"),
    (caps(names=["reader-a"]), "other-reader", "adept_profile_required"),
    (caps(names=["reader-a"]), "", "adept_profile_required"),
])
def test_negative_preflight_never_reaches_download_request(tmp_path, refreshed, profile, code):
    target = tmp_path / "chosen.epub"
    runtime, calls = rig(refreshed, target)
    with pytest.raises(AdeptFulfillmentNotSubmitted) as err:
        runtime.download_request(request(target, profile))
    assert err.value.code == code
    assert calls == [["capabilities", "--json"]] if profile else calls == []
    assert not target.exists()


def test_explicit_preflight_alone_is_read_only(tmp_path):
    runtime, calls = rig(caps(names=["reader-a"]), tmp_path / "unused.epub")
    assert runtime.preflight_acsm_profile("reader-a") is True
    assert calls == [["capabilities", "--json"]]


def test_same_attention_code_from_download_command_has_no_non_submission_proof(tmp_path):
    target = tmp_path / "chosen.epub"
    runtime, calls = rig(caps(names=["reader-a"]), target)
    read_capabilities = runtime.run_json
    refusal = AttentionRequired("synthetic opaque runtime refusal", code="adept_profile_required")
    def run(argv, **kwargs):
        if argv == ["download", "request", "-", "--json"]:
            calls.append(argv)
            raise refusal
        return read_capabilities(argv, **kwargs)
    runtime.run_json = run
    with pytest.raises(AttentionRequired) as err:
        runtime.download_request(request(target))
    assert err.value is refusal
    assert calls == [["capabilities", "--json"], ["download", "request", "-", "--json"]]


@pytest.mark.parametrize("before_dispatch", [True, False])
def test_kobo_non_submission_proof_is_only_pre_command(tmp_path, before_dispatch):
    target = tmp_path / "chosen.epub"
    runtime, calls = rig(caps(names=[]), target)
    local_refusal = AttentionRequired("synthetic backend unavailable",
                                     code="kobo_kdrm_backend_unavailable")
    def preflight(_payload):
        if before_dispatch:
            raise local_refusal
    runtime._require_download = preflight
    def command(argv, **kwargs):
        calls.append(argv)
        raise local_refusal
    runtime.run_json = command
    payload = {"schema_version": 2, "source": {"type": "kobo"},
               "destination": str(target), "format": "epub"}
    with pytest.raises(AttentionRequired) as err:
        runtime.download_request(payload)
    assert (type(err.value) is RuntimeDispatchNotSubmitted) is before_dispatch
    assert err.value.code == local_refusal.code
    assert calls == ([] if before_dispatch else [["download", "request", "-", "--json"]])
    assert not target.exists()



@pytest.mark.parametrize("fresh,competing,code", [
    (caps(names=["reader-a"]), caps(names=[]), None),
    (caps(names=[]), caps(names=["reader-a"]), "adept_profile_required"),
    (caps(names=["reader-a"], available=False), caps(names=["reader-a"]),
     "unsupported_format"),
    (caps(names=["reader-a"]), caps(names=["reader-a"], available=False), None),
    (caps(names="reader-a"), caps(names=["reader-a"]), "kobo_adept_invalid_response"),
])
def test_preflight_reads_its_own_fresh_snapshot_despite_shared_cache_update(
    tmp_path, fresh, competing, code,
):
    target = tmp_path / "unused.epub"
    runtime, calls = rig(fresh, target)
    original = runtime.capabilities

    def interleaved():
        result = original()
        # Deterministic interleaving: another read replaces the shared cache
        # after this invocation obtained its own response.
        runtime._capabilities_cache = competing
        return result

    runtime.capabilities = interleaved
    if code is None:
        assert runtime.preflight_acsm_profile("reader-a") is True
    else:
        with pytest.raises((AttentionRequired, KoboAdeptError)) as exc:
            runtime.preflight_acsm_profile("reader-a")
        assert exc.value.code == code
    assert calls == [["capabilities", "--json"]]
    assert not target.exists()


def test_preflight_success_emits_no_error_diagnostic(tmp_path):
    events = []
    runtime, calls = rig(caps(names=["reader-a"]), tmp_path / "unused.epub", events)
    assert runtime.preflight_acsm_profile("reader-a") is True
    assert calls == [["capabilities", "--json"]]
    assert events == []


@pytest.mark.parametrize("refreshed,profile,code,error_type", [
    (caps(names=["reader-a"], available=False), "reader-a",
     "unsupported_format", AttentionRequired),
    (caps(names=[]), "reader-a", "adept_profile_required", AttentionRequired),
    (caps(names="reader-a"), "reader-a",
     "kobo_adept_invalid_response", KoboAdeptError),
    (caps(names=["reader-a", "reader-a"]), "reader-a",
     "kobo_adept_invalid_response", KoboAdeptError),
])
def test_preflight_refusal_emits_one_closed_diagnostic(
    tmp_path, refreshed, profile, code, error_type,
):
    events = []
    runtime, calls = rig(refreshed, tmp_path / "unused.epub", events)
    with pytest.raises(error_type) as exc:
        runtime.preflight_acsm_profile(profile)
    assert exc.value.code == code
    assert calls == [["capabilities", "--json"]]
    assert len(events) == 1
    args, kwargs = events[0]
    assert args == ("Kobo-Adept capabilities", "error")
    assert kwargs["level"] == "normal"
    detail = kwargs["detail"]
    assert detail["operation"] == "capabilities"
    assert detail["returncode"] == 0
    assert detail["error_code"] == code
    assert detail["retryable"] is False


def test_field_shaped_native_fields_remain_generic_and_private(tmp_path):
    private = "PRIVATE_PATH https://private.invalid/?token=PRIVATE"
    refreshed = caps(
        names=["reader-a", "reader-b", "reader-c", "reader-d"],
        available=False,
    )
    acsm = refreshed["capabilities"]["download"]["acsm"]
    acsm.update({
        "libgourou_available": False,
        "tool": None,
        "private_path": private,
    })
    refreshed["capabilities"]["adept"]["certificate"] = private
    refreshed["private"] = private
    events = []
    runtime, calls = rig(refreshed, tmp_path / "unused.epub", events)

    with pytest.raises(AttentionRequired) as exc:
        runtime.preflight_acsm_profile("reader-a")

    assert exc.value.code == "unsupported_format"
    assert calls == [["capabilities", "--json"]]
    assert len(events) == 1
    detail = events[0][1]["detail"]
    assert detail["error_code"] == "unsupported_format"
    assert "libgourou_available" not in detail
    assert "tool" not in detail
    assert private not in repr(events)


def test_capability_transport_failure_is_not_reported_twice(tmp_path):
    events = []
    runtime, calls = rig(caps(names=["reader-a"]), tmp_path / "unused.epub", events)

    def fail_capabilities():
        calls.append(["capabilities", "--json"])
        runtime.last_run_diagnostic.update(
            operation="capabilities",
            error_code="kobo_adept_invalid_response",
            retryable=False,
        )
        runtime._report("Kobo-Adept capabilities", "error", level="normal")
        raise KoboAdeptError(
            "synthetic private response", code="kobo_adept_invalid_response",
        )

    runtime.capabilities = fail_capabilities
    with pytest.raises(KoboAdeptError):
        runtime.preflight_acsm_profile("reader-a")
    assert calls == [["capabilities", "--json"]]
    assert len(events) == 1


def test_malformed_profile_emits_no_capability_event(tmp_path):
    events = []
    runtime, calls = rig(caps(names=["reader-a"]), tmp_path / "unused.epub", events)
    with pytest.raises(AttentionRequired) as exc:
        runtime.preflight_acsm_profile("")
    assert exc.value.code == "adept_profile_required"
    assert calls == []
    assert events == []


def test_http_download_does_not_run_acsm_preflight(tmp_path):
    target = tmp_path / "chosen.epub"
    runtime, calls = rig(caps(names=[], available=False), target)
    payload = request(target)
    payload["source"] = {
        "type": "http", "url": "https://public.invalid/book.epub",
    }

    assert runtime.download_request(payload)["ok"] is True
    assert calls == [["download", "request", "-", "--json"]]

