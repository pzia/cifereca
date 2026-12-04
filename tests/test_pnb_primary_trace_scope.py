"""Exact empty borrower and pre-read diagnostic scope, no provider I/O."""
from types import SimpleNamespace
import pytest

from cifereca.diagnostic_task_context import (
    diagnostic_task_scope, diagnostic_task_reference, arm_loan_inventory_trace,
    loan_inventory_trace_scope, finish_loan_inventory_trace,
)
from cifereca.core.capture_vault_service import _validate_scope, capture_scope_authorizer
from cifereca.core.provider_health_projection import Scope, PassiveHealth, Observation, Outcome
from cifereca.plugin_api.capture_vault import CaptureScope, VaultError
from cifereca.models import Account
from cifereca.providers.base import ProviderDescriptor


def test_read_boundary_is_allocated_before_exchange():
    with diagnostic_task_scope():
        parent = diagnostic_task_reference()
        arm_loan_inventory_trace(parent)
        with loan_inventory_trace_scope():
            child = diagnostic_task_reference()
            assert child != parent
            assert diagnostic_task_reference() == child
        assert diagnostic_task_reference() == parent  # enrichment
        assert finish_loan_inventory_trace(parent) == (True, child)


def test_no_scope_without_core_arm():
    with diagnostic_task_scope():
        parent = diagnostic_task_reference()
        with loan_inventory_trace_scope():
            assert diagnostic_task_reference() == parent
        assert finish_loan_inventory_trace(parent) == (False, None)


def test_duplicate_read_invalidates_proof():
    with diagnostic_task_scope():
        parent = diagnostic_task_reference()
        arm_loan_inventory_trace(parent)
        with loan_inventory_trace_scope():
            pass
        with loan_inventory_trace_scope():
            pass
        assert finish_loan_inventory_trace(parent) == (True, None)


def test_exception_restores_parent_and_refuses_proof():
    with diagnostic_task_scope():
        parent = diagnostic_task_reference()
        arm_loan_inventory_trace(parent)
        with pytest.raises(RuntimeError):
            with loan_inventory_trace_scope():
                raise RuntimeError("fixture")
        assert diagnostic_task_reference() == parent
        assert finish_loan_inventory_trace(parent) == (True, None)


def test_exact_empty_private_not_manual_or_literal_alias():
    empty = CaptureScope("fixture", "i", "", "owner")
    _validate_scope(empty)
    assert empty != CaptureScope()
    assert empty != CaptureScope("fixture", "i", "primary", "owner")
    for invalid in (CaptureScope("fixture", "", "", "owner"),
                    CaptureScope("fixture", "i", "", "")):
        with pytest.raises(VaultError):
            _validate_scope(invalid)


def test_empty_requires_exact_primary_descriptor_and_unique_owner():
    from dataclasses import fields
    # Construct only inert descriptor/account fields needed by the admission.
    descriptor = object.__new__(ProviderDescriptor)
    object.__setattr__(descriptor, "id", "fixture")
    object.__setattr__(descriptor, "existing_primary_loan_account_alias", "primary")
    account = Account(display_name="Fixture", barcode="", unique_id="", is_primary=True,
                      provider_id="fixture", credential_id="i", identity_id="owner")
    rows = [account]
    library = SimpleNamespace(
        identity_for_connection=lambda p, i: SimpleNamespace(identity_id="owner"),
        accounts_for_identity=lambda owner: tuple(rows),
        registry=SimpleNamespace(all=lambda: (SimpleNamespace(descriptor=descriptor),)))
    authorize = capture_scope_authorizer(library)
    exact = CaptureScope("fixture", "i", "", "owner")
    assert authorize("ui.page.diagnostics", exact)
    assert not authorize("ui.page.browser-recorder", exact)
    assert not authorize("ui.page.diagnostics", CaptureScope("fixture", "i", "primary", "owner"))
    assert not authorize("ui.page.diagnostics", CaptureScope("fixture", "i", "", "other"))
    rows.append(account)
    assert not authorize("ui.page.diagnostics", exact)
    rows.pop()
    account.is_primary = False
    assert not authorize("ui.page.diagnostics", exact)
    account.is_primary = True
    object.__setattr__(descriptor, "existing_primary_loan_account_alias", None)
    assert not authorize("ui.page.diagnostics", exact)


def test_consumed_child_cannot_fallback_on_repeated_finish():
    with diagnostic_task_scope():
        parent = diagnostic_task_reference()
        arm_loan_inventory_trace(parent)
        with loan_inventory_trace_scope():
            child = diagnostic_task_reference()
        assert finish_loan_inventory_trace(parent) == (True, child)
        assert finish_loan_inventory_trace(parent) == (True, None)


def test_refused_rearm_cannot_fallback_to_parent():
    with diagnostic_task_scope():
        parent = diagnostic_task_reference()
        arm_loan_inventory_trace(parent)
        with loan_inventory_trace_scope():
            child = diagnostic_task_reference()
        assert finish_loan_inventory_trace(parent) == (True, child)
        arm_loan_inventory_trace(parent)
        with loan_inventory_trace_scope():
            assert diagnostic_task_reference() == parent
        assert finish_loan_inventory_trace(parent) == (True, None)
        assert finish_loan_inventory_trace(parent) == (True, None)
