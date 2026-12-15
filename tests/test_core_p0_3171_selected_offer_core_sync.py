"""#3171/#3252: Core selected-offer admission; real SQLite, synthetic sessions.

No provider network or DRM. A selected positive preflight cannot make a file,
authorize itself, or publish an origin without independent completed delivery.
"""
from __future__ import annotations

from dataclasses import replace
import logging

import pytest

from cifereca.core.convergence_execution import CompletedDelivery
from cifereca.core.sync_coordination import synchronize_account_source
from cifereca.plugin_api.provider_rights_observation import ProviderRightsScope
from tests.test_core_p0_3171_canonical_sync_stage import rig, refs
from tests.test_core_p0_3171_atomic_publication_v14 import BYTES, SHA


@pytest.fixture(autouse=True)
def _selected_preflight_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "cifereca.core.canonical_selected_offers.acquisition_lock_file",
        lambda: tmp_path / "state" / "acquisition.lock",
    )


def _enabled(service, root):
    consent = {service.source}
    service._canonical_persisted_consent = lambda _account: frozenset(consent)
    downloads = []

    def deliver(key, right):
        downloads.append((key, right.delivery_offer_id))
        path = root / "A" / "selected-delivered.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(BYTES)
        return CompletedDelivery(
            key, right.delivery_offer_id, path, SHA,
            "receipt-of-exact-selected-completed-delivery",
        )

    service._canonical_right_delivery = deliver
    return consent, downloads


def _selected(service, *, offer="exact-selected-offer"):
    right = replace(service.snapshot.rights[0],
                    delivery="available", delivery_offer_id=offer)
    return replace(service.snapshot, rights=(right,),
                   status="partial", coverage="partial")


@pytest.mark.parametrize("state", ["active", "unknown", "inactive"])
def test_selected_offer_admitted_only_once_and_second_sync_skips_private_get(rig, state):
    service, db, root = rig
    service.snapshot = replace(service.snapshot, rights=(replace(
        service.snapshot.rights[0], state=state,
    ),))
    consent, downloads = _enabled(service, root)
    preflights = []

    def selected(account, **kwargs):
        preflights.append(kwargs)
        return _selected(service)

    service.session.rights_selected_delivery_offer_snapshot = selected
    first = synchronize_account_source(service, service.account)
    assert first["canonical_execution"]["downloaded"] == 1
    assert first["canonical_execution"]["pending"] == 0
    assert len(downloads) == 1
    assert len(preflights) == 1
    assert preflights[0] == {
        "edition_id": service.source.edition_id,
        "right_id": service.source.right_id, "kind": service.source.kind,
        "branch": service.source.branch, "explicit_user_action": True,
    }
    assert len(refs(db)[0]) == 1 and refs(db)[1] == 1
    assert db.placements()[0]["identity_id"] == "A"

    second = synchronize_account_source(service, service.account)
    assert second["canonical_execution"]["present_attested"] == 1
    assert second["canonical_execution"]["downloaded"] == 0
    assert len(preflights) == len(downloads) == 1
    assert refs(db)[1] == 1


@pytest.mark.parametrize("state", ["active", "unknown", "inactive"])
def test_verified_local_archive_keeps_file_and_origin_without_new_get(rig, state):
    service, db, root = rig
    _, downloads = _enabled(service, root)
    service.session.rights_selected_delivery_offer_snapshot = lambda *_a, **_kw: _selected(service)
    assert synchronize_account_source(service, service.account)["canonical_execution"]["downloaded"] == 1
    before = db.placements()
    service.snapshot = replace(service.snapshot, rights=(replace(
        service.snapshot.rights[0], state=state, delivery="unavailable",
        delivery_offer_id="", delivery_unavailable_reason="archived",
    ),))
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: pytest.fail("verified archive must not read another offer")
    )
    for _ in range(2):
        counts = synchronize_account_source(service, service.account)["canonical_execution"]
        assert counts["present_attested"] == 1
        assert counts["skipped_archived"] == counts["inactive"] == counts["failed"] == 0
        assert counts["downloaded"] == 0
        assert len(downloads) == 1
        assert refs(db)[1] == 1 and db.placements() == before
        assert (root / "A" / "selected-delivered.pdf").read_bytes() == BYTES


def test_selected_offer_without_held_core_lock_never_calls_provider(rig):
    from cifereca.core.canonical_selected_offers import qualify_selected_offers
    from cifereca.locking import InterProcessLock

    service, db, root = rig
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: pytest.fail("provider cannot be called without Core lock")
    )
    with pytest.raises(ValueError, match="canonical_offer_core_lock_required"):
        qualify_selected_offers(
            service, service.account, service.session, service.snapshot,
            admitted_epoch=service._source_context_epoch,
            shared_lock=InterProcessLock(root.parent / "state" / "acquisition.lock"),
            library_root=root, persisted_consent=frozenset({service.source}),
            consent_still_current=lambda _key: True,
        )


def test_selected_preflight_is_never_called_without_persisted_consent(rig):
    service, db, root = rig
    service._canonical_persisted_consent = lambda _: frozenset()
    service._canonical_right_delivery = lambda *_: pytest.fail("no authorized GET")
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: pytest.fail("preflight without consent")
    )
    result = synchronize_account_source(service, service.account)
    assert result["canonical_execution"]["pending"] == 1
    assert refs(db)[1] == 0 and db.placements() == []


def test_revocation_during_private_preflight_never_reaches_delivery(rig):
    service, db, root = rig
    consent, downloads = _enabled(service, root)

    def selected(*_args, **_kwargs):
        consent.clear()
        return _selected(service)

    service.session.rights_selected_delivery_offer_snapshot = selected
    result = synchronize_account_source(service, service.account)
    assert result["canonical_execution"]["pending"] == 1
    assert downloads == [] and db.placements() == [] and refs(db)[1] == 0


@pytest.mark.parametrize("spoof", ("scope", "branch", "edition", "empty_offer"))
def test_foreign_or_unoffered_selection_cannot_enter_executor(rig, spoof):
    service, db, root = rig
    _, downloads = _enabled(service, root)

    def selected(*_args, **_kwargs):
        reply = _selected(service)
        if spoof == "scope":
            return replace(reply, scope=ProviderRightsScope(
                "B", "seller-a", "card-a", "buyer-a"))
        if spoof == "branch":
            return replace(reply, branch="foreign")
        if spoof == "edition":
            return replace(reply, rights=(replace(
                reply.rights[0], edition_id="other-edition"),))
        return replace(reply, rights=(replace(
            reply.rights[0], delivery="unknown", delivery_offer_id=""),))

    service.session.rights_selected_delivery_offer_snapshot = selected
    result = synchronize_account_source(service, service.account)
    assert result["canonical_execution"]["pending"] == 1
    assert downloads == [] and db.placements() == [] and refs(db)[1] == 0


@pytest.mark.parametrize("kind", ["foreign", "duplicate", "unavailable"])
def test_upstream_session_borrower_rebound_denies_private_offer_read(rig, kind):
    service, db, root = rig
    _, downloads = _enabled(service, root)
    if kind == "foreign":
        service.session.accounts = [replace(service.account, unique_id="other-borrower")]
    elif kind == "duplicate":
        service.session.accounts = [service.account, replace(service.account)]
    else:
        service.session.accounts = None
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: pytest.fail("foreign session must not read selected offer")
    )
    # The new A reader refuses the stale borrower BEFORE selected-offer
    # preflight, so there is no admission lease and no preflight exception.
    result = synchronize_account_source(service, service.account)
    assert result["canonical_rights"]["status"] == "failed"
    assert "canonical_execution" not in result
    assert downloads == [] and db.placements() == [] and refs(db) == ([], 0)


def test_upstream_borrower_change_during_selected_offer_read_blocks_get(rig):
    service, db, root = rig
    _, downloads = _enabled(service, root)

    def selected(*_args, **_kwargs):
        service.session.accounts = [replace(service.account, unique_id="switched")]
        return _selected(service)

    service.session.rights_selected_delivery_offer_snapshot = selected
    with pytest.raises(ValueError, match="canonical_offer_source_rebound"):
        synchronize_account_source(service, service.account)
    assert downloads == [] and db.placements() == [] and refs(db)[1] == 0


def test_changed_epoch_during_offer_preflight_refuses_entire_old_session(rig):
    service, db, root = rig
    _, downloads = _enabled(service, root)

    def selected(*_args, **_kwargs):
        service._source_context_epoch += 1
        return _selected(service)

    service.session.rights_selected_delivery_offer_snapshot = selected
    with pytest.raises(ValueError, match="canonical_offer_source_rebound"):
        synchronize_account_source(service, service.account)
    assert downloads == [] and db.placements() == [] and refs(db)[1] == 0


def test_only_consented_source_from_multiple_rights_may_preflight(rig):
    service, db, root = rig
    _, downloads = _enabled(service, root)
    other = replace(service.snapshot.rights[0],
                    edition_id="other-edition", right_id="other-right")
    service.snapshot = replace(
        service.snapshot, rights=service.snapshot.rights + (other,))
    selected_calls = []

    def selected(_account, **kwargs):
        selected_calls.append(kwargs["right_id"])
        return _selected(service)

    service.session.rights_selected_delivery_offer_snapshot = selected
    result = synchronize_account_source(service, service.account)
    assert result["canonical_execution"]["downloaded"] == 1
    assert result["canonical_execution"]["pending"] == 1
    assert selected_calls == [service.source.right_id]
    assert len(downloads) == 1 and refs(db)[1] == 1


@pytest.mark.parametrize("selected_only", [False, True])
@pytest.mark.parametrize("state", ["active", "unknown", "inactive"])
def test_archived_delivery_is_non_error_without_content_get(rig, selected_only, state):
    service, db, root = rig
    _, downloads = _enabled(service, root)
    service.snapshot = replace(service.snapshot, rights=(replace(
        service.snapshot.rights[0], state=state,
    ),))
    archived = replace(service.snapshot.rights[0], delivery="unavailable",
                       delivery_offer_id="", delivery_unavailable_reason="archived")
    selected_calls = []
    if selected_only:
        def selected(*_args, **_kw):
            selected_calls.append(1)
            return replace(service.snapshot, rights=(archived,), status="partial", coverage="partial")
        service.session.rights_selected_delivery_offer_snapshot = selected
    else:
        service.snapshot = replace(service.snapshot, rights=(archived,))
        service.session.rights_selected_delivery_offer_snapshot = (
            lambda *_a, **_kw: pytest.fail("known archive needs no selected offer read"))
    for _ in range(2):
        result = synchronize_account_source(service, service.account)
        counts = result["canonical_execution"]
        assert counts["skipped_archived"] == 1
        assert counts["pending"] == counts["blocked"] == counts["failed"] == 0
        assert counts["downloaded"] == 0
        assert counts["inactive"] == 0
        assert downloads == [] and db.placements() == [] and refs(db)[1] == 0
        assert len(refs(db)[0]) == 1  # Positive right retained, not a receipt.
    assert len(selected_calls) == (2 if selected_only else 0)


def test_generic_unavailable_is_not_retried_or_misclassified_as_archived(rig):
    service, db, root = rig
    _, downloads = _enabled(service, root)
    service.snapshot = replace(service.snapshot, rights=(replace(
        service.snapshot.rights[0], delivery="unavailable", delivery_offer_id=""),))
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: pytest.fail("unavailable delivery needs no selected read"))
    result = synchronize_account_source(service, service.account)
    counts = result["canonical_execution"]
    assert counts["pending"] == 1 and counts["skipped_archived"] == 0
    assert counts["failed"] == 0 and downloads == []



@pytest.mark.parametrize("change", ["removed", "rebound"])
def test_selected_offer_refuses_credential_with_unregistered_sql_borrower(
    rig, change,
):
    """A current session object is not proof that Core still owns its account."""
    from cifereca.core.canonical_selected_offers import qualify_selected_offers
    from cifereca.locking import InterProcessLock

    service, storage, root = rig
    _enabled(service, root)
    provider_reads = []
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: provider_reads.append(True) or _selected(service)
    )
    with storage._lock, storage._connect() as sql:
        if change == "removed":
            sql.execute(
                "DELETE FROM provider_accounts WHERE identity_id='A' "
                "AND provider_id='seller-a' AND credential_id='card-a'"
            )
        else:
            sql.execute(
                "UPDATE provider_accounts SET account_id='another-borrower' "
                "WHERE identity_id='A' AND provider_id='seller-a' "
                "AND credential_id='card-a'"
            )
    with InterProcessLock(root.parent / "state" / "acquisition.lock") as lock:
        with pytest.raises(ValueError, match="canonical_offer_source_rebound"):
            qualify_selected_offers(
                service, service.account, service.session, service.snapshot,
                admitted_epoch=service._source_context_epoch,
                shared_lock=lock, library_root=root,
                persisted_consent=frozenset({service.source}),
                consent_still_current=lambda _source: True,
            )
    assert provider_reads == []
    assert storage.placements() == []


@pytest.mark.parametrize(("exception", "expected_reason"), [
    ("scope", "kobo_selected_offer_owner_changed"),
    ("untrusted", "provider_capability_refused"),
    ("upstream", "provider_preflight_exception"),
])
def test_selected_offer_rejection_emits_actual_reason_without_forged_http_403(
    rig, caplog, exception, expected_reason,
):
    """One exact selected source; classification cannot infer a Vault POST.

    The provider can refuse before its own EVENT, as the 8 pending Kobo
    examples did. The Core event distinguishes a local refusal from an
    actual HTTP error, without leaking arbitrary provider exception text.
    """
    from cifereca.plugin_api import ProviderCapabilityError

    service, db, root = rig
    _, downloads = _enabled(service, root)
    errors = {
        "scope": ProviderCapabilityError("kobo_selected_offer_owner_changed"),
        "untrusted": ProviderCapabilityError(
            "Bearer PRIVATE_SECRET https://private.example/token",
        ),
        "upstream": RuntimeError("HTTP 403 Bearer PRIVATE_SECRET"),
    }
    attempts = []
    def selected(_account, **options):
        attempts.append(options)
        raise errors[exception]
    service.session.rights_selected_delivery_offer_snapshot = selected

    with caplog.at_level(logging.INFO, logger="cifereca"):
        result = synchronize_account_source(service, service.account)

    assert result["canonical_execution"]["pending"] == 1
    assert result["canonical_execution"]["downloaded"] == 0
    assert len(attempts) == 1 and downloads == []
    assert db.placements() == [] and refs(db)[1] == 0
    entries = [
        record.getMessage() for record in caplog.records
        if "EVENT canonical selected_offer " in record.getMessage()
    ]
    assert len(entries) == 1
    assert "phase=provider_preflight" in entries[0]
    assert "outcome=unknown" in entries[0]
    assert f"reason={expected_reason}" in entries[0]
    assert f"product_id={service.source.right_id}" in entries[0]
    assert "Bearer" not in entries[0]
    assert "PRIVATE_SECRET" not in entries[0]
    assert "HTTP 403" not in entries[0]
    assert "delegated_http_403" not in entries[0]


@pytest.mark.parametrize(("error", "expected_module", "expected_symbol"), [
    (
        ImportError(
            "cannot import name 'kdrm_runtime_ready' from "
            "'cifereca_kobo_delivery_offer' (/tmp/PRIVATE_TOKEN)",
            name="cifereca_kobo_delivery_offer",
        ),
        "cifereca_kobo_delivery_offer", "kdrm_runtime_ready",
    ),
    (
        ModuleNotFoundError(
            "No module named 'cifereca_kobo_kdrm'; Bearer PRIVATE_TOKEN",
            name="cifereca_kobo_kdrm",
        ),
        "cifereca_kobo_kdrm", "unknown",
    ),
    (
        ImportError(
            "cannot import name 'ProviderRightsSnapshot' from "
            "'cifereca.plugin_api' (/tmp/PRIVATE_TOKEN)",
        ),
        "cifereca.plugin_api", "ProviderRightsSnapshot",
    ),
    (
        ImportError(
            "cannot import name 'scoped_kdrm_source' from partially "
            "initialized module 'cifereca_kobo_kdrm' "
            "(most likely due to circular import; Bearer PRIVATE_TOKEN)",
            name="cifereca_kobo_kdrm",
        ),
        "cifereca_kobo_kdrm", "scoped_kdrm_source",
    ),
    (
        ImportError(
            "Bearer PRIVATE_TOKEN https://example.invalid/?sig=PRIVATE_TOKEN",
            name="Bearer PRIVATE_TOKEN",
        ),
        "unknown", "unknown",
    ),
])
def test_preflight_importerror_logs_module_symbol_without_free_text_or_get(
    rig, caplog, error, expected_module, expected_symbol,
):
    """The exact import failure survives Core preflight, without changing A/B."""
    service, db, root = rig
    _, downloads = _enabled(service, root)
    attempts = []

    def selected(_account, **kwargs):
        attempts.append(kwargs)
        raise error

    service.session.rights_selected_delivery_offer_snapshot = selected
    with caplog.at_level(logging.INFO, logger="cifereca"):
        result = synchronize_account_source(service, service.account)

    assert result["canonical_execution"]["pending"] == 1
    assert result["canonical_execution"]["downloaded"] == 0
    assert len(attempts) == 1
    assert downloads == [] and db.placements() == [] and refs(db)[1] == 0
    entries = [
        record.getMessage() for record in caplog.records
        if "EVENT canonical selected_offer " in record.getMessage()
    ]
    assert len(entries) == 1
    event = entries[0]
    assert "phase=provider_preflight" in event
    assert "reason=provider_preflight_exception" in event
    assert f"exception_type={type(error).__name__}" in event
    assert f"import_name={expected_module}" in event
    assert f"import_symbol={expected_symbol}" in event
    assert "PRIVATE_TOKEN" not in event
    assert "Bearer" not in event
    assert "https://" not in event


@pytest.mark.parametrize("variant", ["no-right", "inactive", "foreign-scope", "foreign-branch", "foreign-resource", "invalid-capability", "duplicate"])
def test_native_v2_selected_offer_is_validated_before_legacy_projection(rig, variant):
    from cifereca.plugin_api.downloadable_resources import (
        from_legacy_rights_snapshot, OptionalRightMetadata,
    )

    service, db, root = rig
    _, downloads = _enabled(service, root)
    reads = []

    def selected(_account, **kwargs):
        reads.append(kwargs)
        reply = from_legacy_rights_snapshot(_selected(service))
        row = reply.resources[0]
        # Model mutation after construction; the v1 adapter used to erase
        # nested source scope and branch before Core compared them.
        if variant == "no-right":
            object.__setattr__(row, "right", None)
        elif variant == "inactive":
            object.__setattr__(row, "right", OptionalRightMetadata("inactive", "unrelated-legal-id"))
        elif variant == "foreign-scope":
            object.__setattr__(row.source, "scope", replace(reply.scope, account_id="other-borrower"))
        elif variant == "foreign-branch":
            object.__setattr__(row.source, "branch", "other-branch")
        elif variant == "foreign-resource":
            object.__setattr__(row.source, "resource_id", "other-resource")
        elif variant == "invalid-capability":
            object.__setattr__(row.capability, "offer_id", "")
        elif variant == "duplicate":
            object.__setattr__(reply, "resources", (row, row))
        return reply

    service.session.downloadable_selected_offer_snapshot = selected
    service.session.rights_selected_delivery_offer_snapshot = (
        lambda *_a, **_kw: pytest.fail("native v2 must never fall back to v1")
    )
    result = synchronize_account_source(service, service.account)
    assert len(reads) == 1 and reads[0]["resource_id"] == service.source.right_id
    good = variant in {"no-right", "inactive"}
    assert result["canonical_execution"]["downloaded"] == int(good)
    assert len(downloads) == int(good)
    assert refs(db)[1] == int(good)
    assert len(db.placements()) == int(good)
    assert db.entitlements() == []


def test_preflight_actual_cause_is_attached_to_the_same_canonical_occurrence(rig, caplog):
    from cifereca.diagnostic_task_context import diagnostic_task_scope
    from cifereca.logging_utils import CanonicalEventFormatter
    import json

    service, db, root = rig
    _, downloads = _enabled(service, root)

    def selected(_account, **kwargs):
        try:
            raise ModuleNotFoundError("synthetic module absent", name="fixture_4430_missing")
        except ModuleNotFoundError as cause:
            raise RuntimeError("synthetic outer") from cause

    service.session.rights_selected_delivery_offer_snapshot = selected
    with caplog.at_level(logging.INFO, logger="cifereca"), diagnostic_task_scope():
        result = synchronize_account_source(service, service.account)
    assert result["canonical_execution"]["pending"] == 1
    assert downloads == [] and db.placements() == [] and refs(db)[1] == 0
    record, = [r for r in caplog.records if "EVENT canonical selected_offer " in r.getMessage()]
    formatted = CanonicalEventFormatter("%(message)s").format(record)
    payload = json.loads(formatted.removeprefix("DIAG_JSON "))
    detail = payload["detail"]
    assert payload["status"] == "unknown"
    assert payload["task_ref"] == detail["task_ref"]
    assert detail["provider_id"] == service.account.provider_id
    assert detail["exception_chain"][1]["type"] == "builtins.ModuleNotFoundError"
    assert detail["exception_chain"][1]["import"] == {"module": "fixture_4430_missing", "loaded": False}
    assert "synthetic outer" in detail["traceback"]
    assert "synthetic outer" not in record.getMessage()
