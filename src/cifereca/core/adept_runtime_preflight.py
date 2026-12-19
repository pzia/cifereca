"""#7161: scoped, fresh ADEPT capability veto before the one-use loan marker.

This is a negative-only, read-only guard. It neither proves a borrower grant
nor authorizes another attempt. The caller must supply its original live
scope/consent/borrower lease and call this before begin_loan_adept_attempt.
"""
from __future__ import annotations

from inspect import getattr_static
from typing import Callable

from ..plugin_api.errors import UserFacingError


class AdeptProfileUnavailable(ValueError):
    """Local profile validation refused before ACSM fulfillment."""


_RUNTIME_PREFLIGHT_CODES = frozenset({
    "adept_profile_required", "unsupported_format", "kobo_adept_invalid_response",
})

_PREFLIGHT_REASONS = frozenset({
    "initial_scope_check_failed", "scope_not_current", "manager_lookup_failed",
    "missing_manager", "registry_generation_read_failed", "runtime_lookup_failed",
    "preflight_contract_lookup_failed", "missing_preflight_contract",
    "runtime_preflight_exception", "negative_preflight", "final_scope_check_failed",
    "scope_revoked", "final_manager_lookup_failed", "manager_replaced",
    "final_registry_generation_read_failed", "registry_changed",
    "final_runtime_lookup_failed", "runtime_replaced",
}) | frozenset("runtime_" + code for code in _RUNTIME_PREFLIGHT_CODES)


def preflight_failure_reason(error: Exception) -> str | None:
    """Closed reason for the existing correlated failure record, not a grant."""
    if type(error) is AdeptProfileUnavailable:
        reason = getattr(error, "_preflight_reason", None)
        if type(reason) is str and reason in _PREFLIGHT_REASONS:
            return reason
    return None


def _runtime_refusal_reason(error: Exception) -> str:
    # Only the public, closed runtime contract crosses this boundary. Never
    # format or inspect an opaque plugin message or arbitrary code here.
    try:
        if isinstance(error, UserFacingError):
            code = getattr_static(error, "code", None)
            if type(code) is str and code in _RUNTIME_PREFLIGHT_CODES:
                return "runtime_" + code
    except Exception:
        pass
    return "runtime_preflight_exception"


def require_fresh_acsm_capability(
    service: object, profile_name: str, *, scope_current: Callable[[], bool],
) -> None:
    """Fail closed if this exact live runtime cannot fetch for this CLI name.

    Never use a cached UI probe, an identity's stable UUID as the profile
    name, or an unbound runtime instance. No opaque plugin error text crosses
    this Core boundary. A successful return is NOT permission to execute DRM.
    """
    if (type(profile_name) is not str or not profile_name
            or profile_name != profile_name.strip() or profile_name.startswith("-")
            or len(profile_name) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in profile_name)
            or not callable(scope_current)):
        raise AdeptProfileUnavailable("canonical_adept_preflight_invalid")
    reason = "initial_scope_check_failed"
    try:
        if scope_current() is not True:
            reason = "scope_not_current"
            raise ValueError(reason)
        reason = "manager_lookup_failed"
        manager = service._plugin_manager
        if manager is None:
            reason = "missing_manager"
            raise ValueError(reason)
        reason = "registry_generation_read_failed"
        generation = getattr(manager, "registry_generation", None)
        reason = "runtime_lookup_failed"
        runtime = service._required_plugin_service("runtime.kobo-adept")
        reason = "preflight_contract_lookup_failed"
        reader = getattr_static(runtime, "preflight_acsm_profile", None)
        if not callable(reader):
            reason = "missing_preflight_contract"
            raise ValueError(reason)
        reason = "runtime_preflight_exception"
        if runtime.preflight_acsm_profile(profile_name) is not True:
            reason = "negative_preflight"
            raise ValueError(reason)
        reason = "final_scope_check_failed"
        if scope_current() is not True:
            reason = "scope_revoked"
            raise ValueError(reason)
        reason = "final_manager_lookup_failed"
        if service._plugin_manager is not manager:
            reason = "manager_replaced"
            raise ValueError(reason)
        reason = "final_registry_generation_read_failed"
        if getattr(manager, "registry_generation", None) != generation:
            reason = "registry_changed"
            raise ValueError(reason)
        reason = "final_runtime_lookup_failed"
        if service._required_plugin_service("runtime.kobo-adept") is not runtime:
            reason = "runtime_replaced"
            raise ValueError(reason)
    except Exception as error:
        if reason == "runtime_preflight_exception":
            reason = _runtime_refusal_reason(error)
        refusal = AdeptProfileUnavailable("canonical_adept_preflight_unavailable")
        # Preserve the type/message and existing business outcome. The
        # correlated flow logger reads only this closed diagnostic reason.
        refusal._preflight_reason = reason
        raise refusal from None
