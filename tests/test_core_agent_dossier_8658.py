"""#8658: selected materialized evidence, without adding collection authority."""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from cifereca.core.agent_dossier import compose_agent_dossier
from cifereca.core.capture_vault import VaultError


def test_dossier_preserves_members_and_declared_coverage():
    raw = b"login=fixture password=secret-test\x00\xff"
    producer_manifest = b'{"coverage":"partial"}'
    selection = ("journal", "captures", "contracts", "versions")
    sources = {
        "journal": ("partial", {"raw.jsonl": raw, "manifest.json": producer_manifest}),
        "captures": ("not_authorized", {}),
        "contracts": ("available", {"plugin-dev-kit/README.md": b"fixture contract"}),
        "versions": ("unavailable", {}),
    }
    result = compose_agent_dossier(selection, sources, max_bytes=8192)
    assert result == compose_agent_dossier(tuple(reversed(selection)), sources, max_bytes=8192)
    with ZipFile(BytesIO(result)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["schema"] == "cifereca.agent-dossier/1"
        assert manifest["coverage_authority"] == "producer_declared"
        assert set(manifest["not_selected"]) == {"data", "context", "configuration", "source", "reproduction"}
        rows = {row["id"]: row for row in manifest["sections"]}
        assert rows["captures"] == {"id": "captures", "coverage": "not_authorized", "members": []}
        assert rows["versions"]["coverage"] == "unavailable"
        assert rows["journal"]["coverage"] == "partial"
        assert archive.read("sections/journal/raw.jsonl") == raw
        assert archive.read("sections/journal/manifest.json") == producer_manifest
        listed = {entry["path"] for row in rows.values() for entry in row["members"]}
        assert set(archive.namelist()) == listed | {"manifest.json", "README.txt"}
        for row in rows.values():
            for entry in row["members"]:
                data = archive.read(entry["path"])
                assert entry["bytes"] == len(data)
                assert entry["sha256"] == sha256(data).hexdigest()
        assert all(info.external_attr >> 16 == 0o600 for info in archive.infolist())


@pytest.mark.parametrize("selected, sections", [
    ((), {}),
    (("journal", "journal"), {"journal": ("empty", {})}),
    (("unknown",), {"unknown": ("empty", {})}),
    (("journal",), {}),
    (("journal",), {"journal": ("empty", {}), "captures": ("empty", {})}),
    (("journal",), {"journal": ("not_authorized", {"raw": b"secret"})}),
    (("journal",), {"journal": ("available", {})}),
    (("journal",), {"journal": ("invented", {})}),
    (("journal",), {"journal": ("partial", {"raw": "not bytes"})}),
])
def test_dossier_rejects_ambiguous_selection_or_coverage(selected, sections):
    with pytest.raises(VaultError, match="agent_dossier_invalid"):
        compose_agent_dossier(selected, sections, max_bytes=8192)


@pytest.mark.parametrize("members", [{"../escape": b"x"}, {"a": b"x", "a/b": b"y"}])
def test_dossier_uses_common_member_safety(members):
    with pytest.raises(VaultError, match="private_zip_invalid"):
        compose_agent_dossier(("journal",), {"journal": ("available", members)}, max_bytes=8192)


def test_dossier_uses_common_budgets_and_preserves_empty_state():
    with pytest.raises(VaultError, match="private_zip_limit"):
        compose_agent_dossier(("journal",), {"journal": ("available", {"raw": b"x" * 4097})}, max_bytes=1024)
    with pytest.raises(VaultError, match="private_zip_limit"):
        compose_agent_dossier(("journal",), {"journal": ("empty", {})}, max_bytes=16)
    result = compose_agent_dossier(("journal",), {"journal": ("empty", {})}, max_bytes=8192)
    with ZipFile(BytesIO(result)) as archive:
        assert json.loads(archive.read("manifest.json"))["sections"] == [
            {"id": "journal", "coverage": "empty", "members": []},
        ]


def _prepare_plan(tmp_path, *, is_current=lambda: True):
    from cifereca.core.agent_dossier import prepare_agent_dossier

    return prepare_agent_dossier(
        ("journal",), {"journal": ("available", {"raw.jsonl": b"fixture"})},
        destination=tmp_path / "agents.zip", max_bytes=8192, is_current=is_current,
    )


def _publish_plan(plan, review, **overrides):
    kwargs = {"review_id": review["review_id"], "destination": review["destination"],
              "sha256_hex": review["sha256"], "confirmed": True}
    kwargs.update(overrides)
    return plan.publish(**kwargs)


def test_plan_binds_frozen_bytes_review_and_destination(tmp_path):
    from cifereca.core.agent_dossier import prepare_agent_dossier

    source = {"journal": ("available", {"raw.jsonl": b"original"})}
    dest = tmp_path / "agents.zip"
    plan = prepare_agent_dossier(("journal",), source, destination=dest,
                                 max_bytes=8192, is_current=lambda: True)
    source["journal"][1]["raw.jsonl"] = b"changed"
    assert not list(tmp_path.iterdir())
    review = plan.review()
    review["manifest"]["sections"].clear()
    assert plan.review()["manifest"]["sections"][0]["id"] == "journal"
    assert _publish_plan(plan, review) == review["bytes"]
    assert sha256(dest.read_bytes()).hexdigest() == review["sha256"]
    assert dest.stat().st_mode & 0o777 == 0o600
    with ZipFile(dest) as archive:
        assert archive.read("sections/journal/raw.jsonl") == b"original"
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)


@pytest.mark.parametrize("override", [
    {"confirmed": 1}, {"confirmed": False}, {"review_id": "wrong"},
    {"destination": "/other.zip"}, {"sha256_hex": "wrong"},
])
def test_plan_refuses_wrong_or_missing_consent(tmp_path, override):
    plan = _prepare_plan(tmp_path)
    with pytest.raises(VaultError, match="agent_dossier_confirmation_required"):
        plan.publish(review_id="unreviewed", destination=str(tmp_path / "agents.zip"),
                     sha256_hex="unreviewed", confirmed=True)
    review = plan.review()
    with pytest.raises(VaultError, match="agent_dossier_confirmation_required"):
        _publish_plan(plan, review, **override)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("guard", [lambda: False, lambda: 1, lambda: None])
def test_plan_refuses_non_attested_generation(tmp_path, guard):
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _prepare_plan(tmp_path, is_current=guard)
    assert not list(tmp_path.iterdir())


def test_plan_generation_revocation_and_aba(tmp_path):
    epoch = [0]
    plan = _prepare_plan(tmp_path, is_current=lambda: epoch[0] == 0)
    review = plan.review()
    epoch[0] += 1
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    # Even if the caller later erroneously restores its old value, this plan
    # has been permanently revoked by the observed mismatch.
    epoch[0] = 0
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


def test_plan_revocation_during_file_sync_prevents_publication(tmp_path, monkeypatch):
    import os

    plan = _prepare_plan(tmp_path)
    review = plan.review()
    original = os.fsync

    def revoke_during_sync(fd):
        original(fd)
        plan.revoke()

    monkeypatch.setattr(os, "fsync", revoke_during_sync)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


def test_plan_failed_write_cannot_reuse_consent(tmp_path):
    plan = _prepare_plan(tmp_path)
    review = plan.review()
    dest = tmp_path / "agents.zip"
    dest.write_bytes(b"existing")
    with pytest.raises(VaultError, match="private_zip_exists"):
        _publish_plan(plan, review)
    assert dest.read_bytes() == b"existing"
    dest.unlink()
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


def test_plan_concurrent_confirmation_has_one_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    plan = _prepare_plan(tmp_path)
    review = plan.review()

    def publish():
        try:
            _publish_plan(plan, review)
        except VaultError as exc:
            return str(exc)
        return "published"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: publish(), range(2))) == ["agent_dossier_stale", "published"]
    assert list(tmp_path.iterdir()) == [tmp_path / "agents.zip"]


def test_plan_refuses_nonlocal_or_invalid_destinations(tmp_path):
    from pathlib import Path
    from cifereca.core.agent_dossier import prepare_agent_dossier

    for dest in (Path("relative.zip"), Path("https://example.test/agents.zip"),
                 tmp_path / "agents.txt", tmp_path / ".." / "agents.zip"):
        with pytest.raises(VaultError, match="private_zip_destination"):
            prepare_agent_dossier(("journal",), {"journal": ("empty", {})},
                                  destination=dest, max_bytes=8192, is_current=lambda: True)
    assert not list(tmp_path.iterdir())


def test_plan_guard_exception_is_closed_and_never_written(tmp_path):
    def fail():
        raise RuntimeError("fixture-secret")

    with pytest.raises(VaultError, match="^agent_dossier_stale$"):
        _prepare_plan(tmp_path, is_current=fail)
    assert not list(tmp_path.iterdir())


def test_plan_rejects_unobserved_context_aba_with_monotonic_epoch(tmp_path):
    context = {"identity": "A", "epoch": 0}
    plan = _prepare_plan(tmp_path, is_current=lambda: context == {"identity": "A", "epoch": 0})
    review = plan.review()
    context.update(identity="B", epoch=1)
    context.update(identity="A", epoch=2)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


def test_plan_rejects_scope_change_during_composition(tmp_path, monkeypatch):
    from cifereca.core import agent_dossier

    live = [True]
    original = agent_dossier.compose_agent_dossier

    def compose(*args, **kwargs):
        data = original(*args, **kwargs)
        live[0] = False
        return data

    monkeypatch.setattr(agent_dossier, "compose_agent_dossier", compose)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _prepare_plan(tmp_path, is_current=lambda: live[0])
    assert not list(tmp_path.iterdir())
