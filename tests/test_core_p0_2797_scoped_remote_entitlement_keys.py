"""#2797: remote-only Library cards must not mix distinct borrower rights.

No HTTP, acquisition, file mutation or new provenance. Exact canonical local
OriginLinks keep their existing fusion authority.
"""
from __future__ import annotations

import json

from tests.test_core_library_placement_identity_scope import _service
from tests.test_core_p0_2797_originlink_library_projection import (
    _entitlement, _local_artifact, _source_origin,
)


def _right(service, *, ident="alice", credential="card-a", account="buyer-a",
           entitlement_id="right-a", title="A purchase", item="edition-a",
           provider="numilog"):
    service.storage.entitlement_put({
        "entitlement_id": entitlement_id,
        "identity_id": ident,
        "provider_id": provider,
        "credential_id": credential,
        "account_id": account,
        "item_id": item,
        "entitlement_type": "owned",
        "state": "active",
        "metadata": {"title": title},
    })


def test_two_accounts_same_provider_item_do_not_merge_remote_possessions(tmp_path):
    service = _service(tmp_path)
    try:
        _right(service, entitlement_id="right-a", account="buyer-a",
               credential="card-a", title="Private A")
        _right(service, entitlement_id="right-b", account="buyer-b",
               credential="card-b", title="Private B")
        before = service.storage.entitlements()
        rows = service.library_entries(identity_id="alice", scan=False)
        assert len(rows) == 2
        assert {r["title"] for r in rows} == {"Private A", "Private B"}
        assert len({r["key"] for r in rows}) == 2
        assert all(r["state"] == "remote_owned" and not r["local"] for r in rows)
        assert all(len(r["possessions"]) == 1 for r in rows)
        by_title = {r["title"]: r for r in rows}
        assert by_title["Private A"]["possessions"][0]["account_id"] == "buyer-a"
        assert by_title["Private B"]["possessions"][0]["account_id"] == "buyer-b"
        assert by_title["Private A"]["possessions"][0]["credential_id"] == "card-a"
        assert by_title["Private B"]["possessions"][0]["credential_id"] == "card-b"
        assert by_title["Private A"]["entitlement_id"] == "right-a"
        assert by_title["Private B"]["entitlement_id"] == "right-b"
        assert service.storage.entitlements() == before
        assert {r["key"] for r in service.library_entries(
            identity_id="alice", scan=False,
        )} == {r["key"] for r in rows}
        # Display keys contain no raw account, credential, title or edition.
        for row in rows:
            key = row["key"]
            assert key.startswith("source:scoped:")
            assert len(key) == len("source:scoped:") + 64
            assert all(private not in key for private in (
                "buyer-a", "buyer-b", "card-a", "card-b", "edition-a",
                "Private A", "Private B",
            ))
    finally:
        service.close()


def test_two_rights_same_account_still_keep_distinct_remote_rows(tmp_path):
    service = _service(tmp_path)
    try:
        _right(service, entitlement_id="right-first", title="Edition one")
        _right(service, entitlement_id="right-second", title="Edition two")
        rows = service.library_entries(identity_id="alice", scan=False)
        assert len(rows) == 2
        assert {r["entitlement_id"] for r in rows} == {
            "right-first", "right-second",
        }
        assert all(len(r["possessions"]) == 1 for r in rows)
    finally:
        service.close()


def test_other_identity_does_not_inherit_unlinked_right(tmp_path):
    service = _service(tmp_path)
    try:
        _right(service, ident="alice", entitlement_id="right-alice")
        _right(service, ident="bob", entitlement_id="right-bob")
        alice = service.library_entries(identity_id="alice", scan=False)
        bob = service.library_entries(identity_id="bob", scan=False)
        assert len(alice) == len(bob) == 1
        assert alice[0]["entitlement_id"] == "right-alice"
        assert bob[0]["entitlement_id"] == "right-bob"
        assert alice[0]["key"] != bob[0]["key"]
    finally:
        service.close()


def test_originlink_positive_still_folds_scoped_right_to_local_artifact(tmp_path):
    service = _service(tmp_path)
    try:
        artifact, _pid = _local_artifact(service, tmp_path, owner="alice")
        _source_origin(
            service, identity="alice", provider="numilog",
            credential="card-a", account="buyer-a",
            edition="edition-a", artifact_id=artifact, token="canonical-a",
        )
        _entitlement(
            service, identity="alice", credential="card-a",
            account="buyer-a", edition="edition-a",
        )
        rows = service.library_entries(identity_id="alice", scan=False)
        assert len(rows) == 1
        assert rows[0]["local"] and rows[0]["artifact_id"] == artifact
        assert rows[0]["key"].startswith("artifact:")
        assert len(rows[0]["possessions"]) == 1
    finally:
        service.close()


def test_opening_local_projection_keeps_verified_file_not_persisted_right(tmp_path):
    service = _service(tmp_path)
    try:
        artifact, pid = _local_artifact(service, tmp_path, owner="alice")
        _source_origin(
            service, identity="alice", provider="numilog",
            credential="card-a", account="buyer-a",
            edition="edition-a", artifact_id=artifact, token="canonical-a",
        )
        _entitlement(
            service, identity="alice", credential="card-a",
            account="buyer-a", edition="edition-a",
        )
        _right(service, entitlement_id="remote-only", item="remote-edition")
        service.storage.catalog_entry_put({
            "catalog_entry_id": "catalog:manual",
            "identity_id": "alice", "provider_id": "local",
            "item_id": "manual-edition", "title": "Unbound declaration",
            "local_state": "local", "metadata": {"path": str(tmp_path / "absent.epub")},
        })
        before = service.storage.entitlements()
        local = service.local_library_entries(identity_id="alice")
        assert len(local) == 1
        assert local[0]["artifact_id"] == artifact
        assert local[0]["placement_id"] == pid
        assert local[0]["local"] is True and local[0]["state"] == "local"
        assert local[0]["possessions"] == []
        assert local[0]["entitlement_type"] is None
        assert service.local_library_entries(identity_id="bob") == []
        assert service.local_library_entries(identity_id="unknown") == []
        full = service.library_entries(identity_id="alice", scan=False)
        assert any(row["artifact_id"] == artifact and row["possessions"] for row in full)
        assert any(row.get("entitlement_id") == "remote-only" for row in full)
        assert service.storage.entitlements() == before
    finally:
        service.close()


def test_partial_opening_projection_preserves_historical_notice_not_active_right(tmp_path):
    service = _service(tmp_path)
    try:
        artifact, pid = _local_artifact(service, tmp_path, owner="alice")
        _source_origin(
            service, identity="alice", provider="numilog",
            credential="card-a", account="buyer-a",
            edition="edition-a", artifact_id=artifact, token="canonical-a",
        )
        _entitlement(service, identity="alice", credential="card-a",
                     account="buyer-a", edition="edition-a")
        _right(service, entitlement_id="remote-only", item="remote-edition")
        _right(service, ident="bob", entitlement_id="foreign", item="foreign-edition")
        before = service.storage.entitlements()
        rows = service.local_library_entries(identity_id="alice", include_unconfirmed=True)
        local, = [r for r in rows if r["local"]]
        remote, = [r for r in rows if not r["local"]]
        assert local["artifact_id"] == artifact and local["placement_id"] == pid
        assert local["state"] == "local"
        assert remote["state"] == "remote_unconfirmed"
        assert remote["item_id"] == "remote-edition"
        for row in rows:
            assert row["identity_id"] == "alice"
            assert row["entitlement_id"] is None
            assert all(right["state"] != "active" for right in row["possessions"])
        assert service.storage.entitlements() == before
    finally:
        service.close()
