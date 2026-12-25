"""Core publication schema for the installed Kobo-ADEPT runtime's facts."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import re

PLUGIN_ID = "runtime.kobo-adept"
PACKAGE_ID = "org.cifereca.runtime.kobo-adept"
PREFIX = "TRACE adept runtime "
OPERATIONS = frozenset({"download request", "acsm return", "profile list", "profile show",
                        "loans list", "loans expired", "contract", "capabilities", "status",
                        "other", "unknown"})
ERROR_CODES = frozenset({
    # Kobo-ADEPT contract 1.3 §4. These are machine codes already qualified
    # by the installed runtime, NOT text parsed from libgourou/Adobe output.
    "invalid_acsm", "profile_not_found", "adept_profile_required",
    "adept_profile_error", "adept_profile_incompatible",
    "adept_error", "adept_license_already_fulfilled_by_another_user",
    "profile_missing", "invalid_profile", "kobo_adept_failed", "kobo_adept_missing",
    "kobo_adept_timeout", "kobo_adept_launch_error", "kobo_adept_invalid_json",
    "kobo_adept_invalid_utf8", "kobo_adept_invalid_response", "kobo_adept_output_too_large",
    # Local preflight refusal produced by the installed adapter, not an
    # upstream CLI error code. It remains generic when contract v8 cannot
    # distinguish the native backend cause.
    "unsupported_format",
})
# These are parser branches, not upstream CLI error codes. Never emit JSON
# keys, output fragments or profile identifiers to explain a response error.
_RESPONSE_VALIDATION_REASONS = frozenset({
    "json_not_object", "ok_missing", "ok_not_boolean",
    "success_with_error", "exit_nonzero_with_success",
})
_METRICS = {"duration_ms": (0, 86_400_000), "stdout_bytes": (0, 67_108_864),
            "stderr_bytes": (0, 67_108_864), "returncode": (-255, 255)}
_MEASURED_READS = frozenset({"contract", "capabilities", "profile list", "loans list"})
_RUNTIME_CALLERS = frozenset({"activation", "core_probe", "unattributed"})
_CORE_READ_CALLERS = {
    "dashboard_opening": frozenset({"profile list"}),
    "reconciliation_candidates": frozenset({"profile list"}),
    "reconciliation_lease": frozenset({"profile list"}),
    "reconciliation_inventory": frozenset({"profile list", "loans list"}),
    "source_runtime_inspection": frozenset({"profile list"}),
    "profile_choices": frozenset({"profile list"}),
    "execution_profile_resolution": frozenset({"profile list"}),
    "origin_profile_resolution": frozenset({"profile list"}),
    "loan_choices": frozenset({"profile list", "loans list"}),
}
_CALLER_CATEGORIES = _RUNTIME_CALLERS | frozenset(_CORE_READ_CALLERS)
_CORE_READ_CALLER = ContextVar("adept_core_read_caller", default=None)


@contextmanager
def adept_read_caller(category: str):
    """Annotate a synchronous Core read boundary, not its identity or rights."""
    if type(category) is not str or category not in _CORE_READ_CALLERS:
        raise ValueError("invalid Core ADEPT read caller")
    marker = _CORE_READ_CALLER.set(category)
    try:
        yield
    finally:
        _CORE_READ_CALLER.reset(marker)



def _valid_read_observation(key: str, value: object) -> bool:
    if type(value) is not str:
        return False
    if key == "caller_category":
        return value in _CALLER_CATEGORIES
    return re.fullmatch(r"rs_[0-9a-f]{24}", value) is not None


def public_fields(value: object) -> dict:
    if type(value) is not dict or set(value) - {
        "schema_version", "plugin_id", "operation_kind", "operation", "phase",
        "status", "code", "retryable", "task_ref", "validation_reason", *_METRICS,
        "caller_category", "read_scope_ref",
    }:
        return {}
    for key, expected in (("plugin_id", PLUGIN_ID), ("operation_kind", "kobo_adept"),
                          ("phase", "completed")):
        if type(value.get(key)) is not str or value[key] != expected:
            return {}
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        return {}
    if type(value.get("operation")) is not str or value["operation"] not in OPERATIONS:
        return {}
    for key in ("caller_category", "read_scope_ref"):
        if key in value and (value["operation"] not in _MEASURED_READS
                             or not _valid_read_observation(key, value[key])
                             or (key == "caller_category"
                                 and value[key] in _CORE_READ_CALLERS
                                 and value["operation"] not in _CORE_READ_CALLERS[value[key]])):
            return {}
    status, code = value.get("status"), value.get("code")
    if type(status) is not str or type(code) is not str:
        return {}
    if not ((status == "success" and code == "completed") or
            (status == "failed" and code in ERROR_CODES | {"code_non_disponible"})):
        return {}
    if "retryable" in value and (code not in ERROR_CODES or type(value["retryable"]) is not bool):
        return {}
    if "validation_reason" in value and (
        status != "failed" or code != "kobo_adept_invalid_response"
        or type(value["validation_reason"]) is not str
        or value["validation_reason"] not in _RESPONSE_VALIDATION_REASONS
    ):
        return {}
    for key, (low, high) in _METRICS.items():
        if key in value and (type(value[key]) is not int or not low <= value[key] <= high):
            return {}
    if status == "success" and "returncode" in value and value["returncode"] != 0:
        return {}
    if "task_ref" in value and (type(value["task_ref"]) is not str or
                                re.fullmatch(r"[0-9a-f]{12}", value["task_ref"]) is None):
        return {}
    return dict(value)


def from_runtime(detail: object, status: object) -> dict:
    """Called only after the Core manager attests plugin AND package identity.

    The callback message, summaries, exception text and process streams are
    deliberately never read. Unknown codes do not attest retryability.
    """
    if type(detail) is not dict or type(status) is not str or status not in {"ok", "error"}:
        return {}
    operation = detail.get("operation")
    if type(operation) is not str or operation not in OPERATIONS:
        operation = "unknown"
    code = detail.get("error_code")
    code = code if type(code) is str and code in ERROR_CODES else "code_non_disponible"
    fields = dict(schema_version=1, plugin_id=PLUGIN_ID, operation_kind="kobo_adept",
                  operation=operation, phase="completed", status="failed" if status == "error" else "success",
                  code=code if status == "error" else "completed")
    if status == "error" and code in ERROR_CODES and type(detail.get("retryable")) is bool:
        fields["retryable"] = detail["retryable"]
    reason = detail.get("validation_reason")
    if (status == "error" and code == "kobo_adept_invalid_response"
            and type(reason) is str and reason in _RESPONSE_VALIDATION_REASONS):
        fields["validation_reason"] = reason
    for key, (low, high) in _METRICS.items():
        value = detail.get(key)
        if type(value) is int and low <= value <= high:
            fields[key] = value
    # Optional runtime measurements, never identity, freshness or ownership
    # attestations. Preserve them only for the four measured read operations.
    if operation in _MEASURED_READS:
        caller = detail.get("caller_category")
        if type(caller) is str and caller in _RUNTIME_CALLERS:
            fields["caller_category"] = caller
        # Only the Core's synchronous context may assert a Core category.
        # Preserve activation and core_probe, even inside an annotated read.
        # A plugin cannot manufacture a new Core caller through its payload.
        core_caller = _CORE_READ_CALLER.get()
        if (fields.get("caller_category") in (None, "unattributed")
                and operation in _CORE_READ_CALLERS.get(core_caller, ())):
            fields["caller_category"] = core_caller
        value = detail.get("read_scope_ref")
        if _valid_read_observation("read_scope_ref", value):
            fields["read_scope_ref"] = value
    return public_fields(fields)


def log_message(fields: dict) -> str:
    return PREFIX + json.dumps(fields, sort_keys=True, separators=(",", ":"))


def public_log_fields(body: object) -> dict:
    if type(body) is not str or len(body) > 2048 or not body.startswith(PREFIX):
        return {}
    try:
        fields = public_fields(json.loads(body[len(PREFIX):]))
    except (ValueError, TypeError, RecursionError):
        return {}
    return fields if fields and log_message(fields) == body else {}


def public_message(fields: dict) -> str:
    return "kobo_adept" + "".join(f" {key}={value}" for key, value in sorted(fields.items()))

