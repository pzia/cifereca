"""#7161 negative-only capability gate, no real vendor or stored user data."""
from types import SimpleNamespace as NS

import pytest

from cifereca.core.adept_runtime_preflight import (
    AdeptProfileUnavailable, preflight_failure_reason, require_fresh_acsm_capability,
)
from cifereca.plugin_api.errors import AttentionRequired, UserFacingError


def fixture(*, outcome=True, replace=False, revoke=False, missing=False):
    calls = []
    current = [True]
    manager = NS(registry_generation=3)
    runtime = NS()
    # A class method is part of the declared runtime ABI; a standalone
    # SimpleNamespace callable is also accepted by getattr_static.
    def preflight(name):
        calls.append(("preflight", name))
        if replace:
            manager.registry_generation += 1
        if revoke:
            current[0] = False
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    if not missing:
        runtime.preflight_acsm_profile = preflight
    def required(key):
        calls.append(("service", key))
        assert key == "runtime.kobo-adept"
        return runtime
    service = NS(_plugin_manager=manager, _required_plugin_service=required)
    def scope_current():
        calls.append(("lease", None))
        return current[0]
    return service, scope_current, calls


def test_current_profile_checks_fresh_runtime_and_scope_twice():
    service, lease, calls = fixture()
    assert require_fresh_acsm_capability(
        service, "reader-a", scope_current=lease,
    ) is None
    assert calls == [
        ("lease", None),
        ("service", "runtime.kobo-adept"),
        ("preflight", "reader-a"),
        ("lease", None),
        ("service", "runtime.kobo-adept"),
    ]


@pytest.mark.parametrize("kwargs,expected", [
    ({"outcome": False}, "negative_preflight"),
    ({"outcome": 1}, "negative_preflight"),
    ({"missing": True}, "missing_preflight_contract"),
    ({"outcome": RuntimeError("private token")}, "runtime_preflight_exception"),
    ({"outcome": AttentionRequired("private token", code="adept_profile_required")},
     "runtime_adept_profile_required"),
    ({"outcome": AttentionRequired("private token", code="unsupported_format")},
     "runtime_unsupported_format"),
    ({"outcome": UserFacingError("private token", code="kobo_adept_invalid_response")},
     "runtime_kobo_adept_invalid_response"),
    ({"outcome": UserFacingError("private token", code="private token")},
     "runtime_preflight_exception"),
    ({"replace": True}, "registry_changed"),
    ({"revoke": True}, "scope_revoked"),
])
def test_unavailable_or_revoked_never_grants_capability(kwargs, expected):
    service, lease, calls = fixture(**kwargs)
    with pytest.raises(AdeptProfileUnavailable,
                       match="^canonical_adept_preflight_unavailable$") as exc:
        require_fresh_acsm_capability(service, "reader-a", scope_current=lease)
    assert preflight_failure_reason(exc.value) == expected
    assert all("private token" not in str(row) for row in calls)


@pytest.mark.parametrize("kind,expected", [
    ("manager_missing", "missing_manager"),
    ("lookup_failed", "runtime_lookup_failed"),
    ("manager_changed", "manager_replaced"),
    ("runtime_changed", "runtime_replaced"),
])
def test_preflight_context_refusals_are_distinguished(kind, expected):
    service, lease, calls = fixture()
    original = service._required_plugin_service
    if kind == "manager_missing":
        service._plugin_manager = None
    elif kind == "lookup_failed":
        def fail(_key):
            raise RuntimeError("private token")
        service._required_plugin_service = fail
    elif kind == "manager_changed":
        runtime = original("runtime.kobo-adept")
        def check(_name):
            service._plugin_manager = NS(registry_generation=3)
            return True
        runtime.preflight_acsm_profile = check
    else:
        runtime = original("runtime.kobo-adept")
        services = iter([runtime, NS()])
        service._required_plugin_service = lambda _key: next(services)
    with pytest.raises(AdeptProfileUnavailable,
                       match="^canonical_adept_preflight_unavailable$") as exc:
        require_fresh_acsm_capability(service, "reader-a", scope_current=lease)
    assert preflight_failure_reason(exc.value) == expected


def test_unattested_reason_is_not_promoted_to_a_diagnostic_code():
    error = AdeptProfileUnavailable("adept_borrower_profile_changed")
    assert preflight_failure_reason(error) is None
    error._preflight_reason = "private token"
    assert preflight_failure_reason(error) is None
    assert preflight_failure_reason(RuntimeError("negative_preflight")) is None


@pytest.mark.parametrize("name", ["", " a", "-x", "a\n", "x" * 129, None])
def test_malformed_cli_name_is_refused_without_runtime_call(name):
    service, lease, calls = fixture()
    with pytest.raises(ValueError, match="^canonical_adept_preflight_invalid$"):
        require_fresh_acsm_capability(service, name, scope_current=lease)
    assert calls == []


def test_initially_revoked_scope_does_not_call_runtime():
    service, lease, calls = fixture()
    with pytest.raises(AdeptProfileUnavailable,
                       match="^canonical_adept_preflight_unavailable$") as exc:
        require_fresh_acsm_capability(
            service, "reader-a", scope_current=lambda: False,
        )
    assert preflight_failure_reason(exc.value) == "scope_not_current"
    assert calls == []
