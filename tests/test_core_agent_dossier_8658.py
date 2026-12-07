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


def test_dossier_freezes_selected_settings_and_user_reproduction(tmp_path):
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier
    from cifereca.logging_utils import diagnostics_level

    calls = []
    values = {"diagnostics.http_capture_include_binary": False,
              "diagnostics.capture_retention_days": 12,
              "diagnostics.capture_retention_bytes": 16 * 1024 * 1024}

    class Config:
        def get(self, name, default):
            calls.append(name)
            return values[name]

    notes = "  Ouvrir Diagnostics\nObserver l’état.\n"
    destination = tmp_path / "agents.zip"
    plan = prepare_runtime_agent_dossier(
        authorized=("configuration", "reproduction"), preset="all", destination=destination,
        is_current=lambda: True, configuration=Config(), reproduction_notes=notes,
    )
    review = plan.review()
    assert set(calls) == values.keys()
    assert not destination.exists()
    values["diagnostics.capture_retention_days"] = 30
    _publish_plan(plan, review)
    with ZipFile(destination) as archive:
        assert json.loads(archive.read("sections/configuration/diagnostics-settings.json")) == {
            "schema": "cifereca.diagnostics-settings/1", "diagnostics_level_effective": diagnostics_level(),
            "http_capture_include_binary_configured": False, "capture_retention_days": 12,
            "capture_retention_bytes": 16 * 1024 * 1024,
        }
        assert archive.read("sections/reproduction/user-notes.txt") == notes.encode("utf-8")
    assert [row["coverage"] for row in review["manifest"]["sections"]] == ["partial", "partial"]


@pytest.mark.parametrize("notes", [None, " ", "trace\0raw", "é" * 8300])
def test_dossier_invalid_reproduction_is_rejected_before_settings_read(tmp_path, notes):
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    class Config:
        def get(self, name, default):
            pytest.fail("invalid notes must be rejected before collecting settings")

    with pytest.raises(VaultError, match="agent_dossier_reproduction_invalid"):
        prepare_runtime_agent_dossier(
            authorized=("configuration", "reproduction"), preset="all",
            destination=tmp_path / "agents.zip", is_current=lambda: True,
            configuration=Config(), reproduction_notes=notes,
        )
    assert not list(tmp_path.iterdir())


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


def test_installed_dossier_uses_selected_build_identity_and_public_kit(tmp_path, monkeypatch):
    from cifereca import startup_revision
    from cifereca.core import capture_devkit
    from cifereca.core.agent_dossier import prepare_installed_agent_dossier

    identity = {"status": "unavailable", "commit_sha": None, "build_version": "fixture"}
    kit = {"plugin-dev-kit/manifest.json": b'{"git_revision":"unknown"}',
           "plugin-dev-kit/contracts/models.py": b"fixture public API"}
    monkeypatch.setattr(startup_revision, "build_identity", lambda: identity)
    monkeypatch.setattr(capture_devkit, "core_contract_kit", lambda: kit)
    plan = prepare_installed_agent_dossier(("versions", "contracts"),
        destination=tmp_path / "agents.zip", is_current=lambda: True)
    review = plan.review()
    rows = {row["id"]: row for row in review["manifest"]["sections"]}
    assert rows["versions"]["coverage"] == "partial"
    assert rows["contracts"]["coverage"] == "available"
    assert _publish_plan(plan, review) == review["bytes"]
    with ZipFile(tmp_path / "agents.zip") as archive:
        assert json.loads(archive.read("sections/versions/build-identity.json")) == identity
        for name, body in kit.items():
            assert archive.read("sections/contracts/" + name) == body


def test_installed_dossier_never_calls_unselected_producer(tmp_path, monkeypatch):
    from cifereca import startup_revision
    from cifereca.core import capture_devkit
    from cifereca.core.agent_dossier import prepare_installed_agent_dossier

    def forbidden():
        pytest.fail("unselected producer called")

    monkeypatch.setattr(capture_devkit, "core_contract_kit", forbidden)
    monkeypatch.setattr(startup_revision, "build_identity", lambda: {"status": "known"})
    plan = prepare_installed_agent_dossier(("versions",), destination=tmp_path / "agents.zip",
                                           is_current=lambda: True)
    assert plan.review()["manifest"]["sections"][0]["coverage"] == "available"
    monkeypatch.setattr(startup_revision, "build_identity", forbidden)
    with pytest.raises(VaultError, match="agent_dossier_invalid"):
        prepare_installed_agent_dossier(("versions", "journal"), destination=tmp_path / "agents.zip",
                                        is_current=lambda: True)
    assert not list(tmp_path.iterdir())


def test_installed_dossier_kit_failure_is_explicit(tmp_path, monkeypatch):
    from cifereca.core import capture_devkit
    from cifereca.core.agent_dossier import prepare_installed_agent_dossier

    def unavailable():
        raise VaultError("core_kit_unavailable")

    monkeypatch.setattr(capture_devkit, "core_contract_kit", unavailable)
    plan = prepare_installed_agent_dossier(("contracts",), destination=tmp_path / "agents.zip",
                                           is_current=lambda: True)
    assert plan.review()["manifest"]["sections"] == [
        {"id": "contracts", "coverage": "unavailable", "members": []},
    ]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("answer", ["matching", "wrong", "eof"])
def test_installed_dossier_cli_requires_exact_fresh_review(tmp_path, monkeypatch, capsys, answer):
    from cifereca import startup_revision
    from cifereca.core.agent_dossier import export_installed_agent_dossier_cli

    monkeypatch.setattr(startup_revision, "build_identity", lambda: {"status": "known"})
    dest = tmp_path / "agents.zip"
    seen = []

    def confirm(_prompt):
        review = json.loads(capsys.readouterr().out)
        seen.append(review)
        assert review["destination"] == str(dest)
        assert not dest.exists()
        if answer == "eof":
            raise EOFError
        return review["review_id"] if answer == "matching" else "wrong"

    monkeypatch.setattr("builtins.input", confirm)
    result = export_installed_agent_dossier_cli(("versions",), dest)
    final = json.loads(capsys.readouterr().out)
    if answer == "matching":
        assert result == 0 and final["status"] == "exported"
        assert sha256(dest.read_bytes()).hexdigest() == seen[0]["sha256"] == final["sha256"]
    else:
        assert result == 2 and final["status"] == "cancelled"
        assert not dest.exists()


def test_installed_dossier_real_build_identity(tmp_path):
    from cifereca.startup_revision import build_identity
    from cifereca.core.agent_dossier import prepare_installed_agent_dossier

    expected = build_identity()
    plan = prepare_installed_agent_dossier(("versions",), destination=tmp_path / "agents.zip",
                                           is_current=lambda: True)
    review = plan.review()
    _publish_plan(plan, review)
    with ZipFile(tmp_path / "agents.zip") as archive:
        assert json.loads(archive.read("sections/versions/build-identity.json")) == expected


def test_installed_dossier_real_core_kit(tmp_path):
    from cifereca.core.agent_dossier import prepare_installed_agent_dossier

    plan = prepare_installed_agent_dossier(("contracts",), destination=tmp_path / "agents.zip",
                                           is_current=lambda: True)
    review = plan.review()
    assert review["manifest"]["sections"][0]["coverage"] == "available"
    _publish_plan(plan, review)
    with ZipFile(tmp_path / "agents.zip") as archive:
        prefix = "sections/contracts/"
        manifest = json.loads(archive.read(prefix + "plugin-dev-kit/manifest.json"))
        assert manifest["files"]
        for row in manifest["files"]:
            assert sha256(archive.read(prefix + row["path"])).hexdigest() == row["sha256"]


def test_installed_dossier_cli_relative_destination(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    from cifereca.core.agent_dossier import export_installed_agent_dossier_cli

    monkeypatch.chdir(tmp_path)

    def confirm(_prompt):
        review = json.loads(capsys.readouterr().out)
        assert review["destination"] == str(tmp_path / "agents.zip")
        return review["review_id"]

    monkeypatch.setattr("builtins.input", confirm)
    assert export_installed_agent_dossier_cli(("versions",), Path("agents.zip")) == 0
    assert (tmp_path / "agents.zip").is_file()


def test_installed_dossier_cli_route_before_core_startup(tmp_path, monkeypatch, capsys):
    from cifereca import cli, startup_revision

    def forbidden(*_args, **_kwargs):
        pytest.fail("Core runtime or unselected producer called")

    monkeypatch.setattr(cli.CiferecaCore, "open", forbidden)
    monkeypatch.setattr(startup_revision, "build_identity", forbidden)
    args = ["agent-dossier", "--section", "versions", "--output", str(tmp_path / "agents.zip")]
    assert cli.main(["--account", "fixture", *args]) == 2
    assert not list(tmp_path.iterdir())
    capsys.readouterr()
    monkeypatch.setattr(startup_revision, "build_identity", lambda: {"status": "known"})

    def confirm(_prompt):
        return json.loads(capsys.readouterr().out)["review_id"]

    monkeypatch.setattr("builtins.input", confirm)
    assert cli.main(args) == 0
    assert (tmp_path / "agents.zip").is_file()


@pytest.mark.parametrize("decision", ["refuse_read", "refuse_publish", "accept"])
def test_dossier_cli_exports_canonical_journal_with_two_consents(tmp_path, monkeypatch, capsys, decision):
    import stat

    from cifereca import cli, paths, startup_revision
    from cifereca.core import diagnostic_journal

    def forbidden(*_args, **_kwargs):
        pytest.fail("Core runtime or unselected producer called")

    monkeypatch.setattr(cli.CiferecaCore, "open", forbidden)
    monkeypatch.setattr(startup_revision, "build_identity", forbidden)
    monkeypatch.setattr(paths, "_home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    journal = paths.log_file()
    journal.write_text("2026-10-12 12:00:00,000 INFO cifereca active synthetic\n", encoding="utf-8")
    journal.with_suffix(".log.1").write_text(
        "2026-10-11 12:00:00,000 ERROR cifereca rotation synthetic\n", encoding="utf-8",
    )
    original = diagnostic_journal.export_raw_journal
    expected = original(journal)
    reads = []

    def export_raw_journal(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(diagnostic_journal, "export_raw_journal", export_raw_journal)
    target = tmp_path / "agents.zip"

    def consent(prompt):
        assert not target.exists()
        if "JOURNAL" in prompt:
            assert "toutes les identités" in prompt and "credentials" in prompt
            assert not reads
            return "" if decision == "refuse_read" else "JOURNAL"
        assert reads == [journal]
        review = json.loads(capsys.readouterr().out)
        member, = review["manifest"]["sections"][0]["members"]
        assert member["sha256"] == sha256(expected).hexdigest()
        return review["review_id"] if decision == "accept" else "wrong"

    monkeypatch.setattr("builtins.input", consent)
    code = cli.main(["agent-dossier", "--section", "journal", "--output", str(target)])
    if decision == "accept":
        assert code == 0
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        with ZipFile(target) as bundle:
            assert bundle.read("sections/journal/global-retained-journal.json") == expected
    else:
        assert code == 2 and not target.exists()
    assert reads == ([] if decision == "refuse_read" else [journal])


def _status_fixture(identity="fixture-A", epoch=0, *, foreign=False):
    from datetime import datetime, timezone
    from cifereca.plugin_api.capture_vault import CaptureScope
    from cifereca.plugin_api.status import StatusCapability, StatusSnapshot, StatusTransition

    scope = CaptureScope("provider.sample", "instance", "account", "foreign" if foreign else identity)
    stamp = datetime(2026, 12, 5, tzinfo=timezone.utc)
    return StatusSnapshot(identity, ("fixture-runtime", epoch, 0, 0, 0), (
        StatusCapability("search", "provider.health", scope, "unverified", "unverified"),
    ), (StatusTransition("search", scope, "unknown", "network", stamp),), False)


def _journal_fixture(*, partial=False):
    return json.dumps({"schema_version": 1, "format": "cifereca-raw-journal-events",
        "atomic": False, "coverage": "partial" if partial else "available",
        "rotation_gaps": ["rotation_2_missing"] if partial else [],
        "active_log_missing": False,
        "events": [{"message": "login=fixture password=secret-test"}]}, ensure_ascii=False).encode()


def test_runtime_presets_only_select_authorized_sections():
    from cifereca.core.agent_dossier import select_agent_dossier_sections

    admitted = ("versions", "context", "journal", "contracts")
    assert select_agent_dossier_sections(admitted, preset="technical") == ("context", "contracts", "versions")
    assert select_agent_dossier_sections(admitted, preset="all") == ("context", "contracts", "journal", "versions")
    assert select_agent_dossier_sections(("versions", "context"), preset="investigation") == ("context", "versions")
    for kwargs in ({"selected": ("journal",)}, {"selected": ("captures",)},
                   {"selected": ("versions", "versions")},
                   {"preset": "invalid"}, {"preset": "all", "selected": ("versions",)}, {}):
        with pytest.raises(VaultError, match="agent_dossier_invalid"):
            select_agent_dossier_sections(("versions",), **kwargs)
    assert select_agent_dossier_sections(("source",), preset="all") == ("source",)
    with pytest.raises(VaultError, match="agent_dossier_invalid"):
        select_agent_dossier_sections(("versions",), selected=("source",))


def test_runtime_dossier_frozen_status_and_global_journal(tmp_path):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    snapshot = _status_fixture()
    raw = _journal_fixture(partial=True)
    reads = []

    def read_journal():
        reads.append("journal")
        return raw

    plan = prepare_runtime_agent_dossier(authorized=("context", "journal"), preset="all",
        destination=tmp_path / "agents.zip", is_current=lambda: True,
        identity_id="fixture-A", identity_wide_authorized=True, global_journal_authorized=True,
        status=SimpleNamespace(snapshot=lambda identity: snapshot),
        diagnostics=SimpleNamespace(export_raw_journal=read_journal))
    review = plan.review()
    assert "global (toutes les identités)" in review["warning"]
    rows = {row["id"]: row for row in review["manifest"]["sections"]}
    assert rows["context"]["coverage"] == rows["journal"]["coverage"] == "partial"
    _publish_plan(plan, review)
    with ZipFile(tmp_path / "agents.zip") as archive:
        assert archive.read("sections/journal/global-retained-journal.json") == raw
        context = json.loads(archive.read("sections/context/identity-status.json"))
        assert context["identity_id"] == "fixture-A"
        assert context["generation"] == list(snapshot.generation)
        assert context["transitions"][0]["observed_at"] == "2026-12-05T00:00:00+00:00"
    assert reads == ["journal"]


@pytest.mark.parametrize("scope", ["context", "journal"])
def test_runtime_dossier_refuses_unadmitted_scope_before_read(tmp_path, scope):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    def forbidden(*_args):
        pytest.fail("producer called without admission")

    with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
        prepare_runtime_agent_dossier(authorized=(scope,), preset="all",
            destination=tmp_path / "agents.zip", is_current=lambda: True,
            identity_id="fixture-A", status=SimpleNamespace(snapshot=forbidden),
            diagnostics=SimpleNamespace(export_raw_journal=forbidden))
    assert not list(tmp_path.iterdir())


def test_runtime_all_does_not_read_unselected_journal(tmp_path):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    def forbidden():
        pytest.fail("unselected global journal read")

    plan = prepare_runtime_agent_dossier(authorized=("context",), preset="all",
        destination=tmp_path / "agents.zip", is_current=lambda: True,
        identity_id="fixture-A", identity_wide_authorized=True,
        status=SimpleNamespace(snapshot=lambda identity: _status_fixture()),
        diagnostics=SimpleNamespace(export_raw_journal=forbidden))
    assert "journal" in plan.review()["manifest"]["not_selected"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("foreign", ["identity", "scope"])
def test_runtime_status_refuses_foreign_identity(tmp_path, foreign):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    snapshot = _status_fixture("fixture-B" if foreign == "identity" else "fixture-A", foreign=foreign == "scope")
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        prepare_runtime_agent_dossier(authorized=("context",), preset="all",
            destination=tmp_path / "agents.zip", is_current=lambda: True,
            identity_id="fixture-A", identity_wide_authorized=True,
            status=SimpleNamespace(snapshot=lambda identity: snapshot))
    assert not list(tmp_path.iterdir())


def test_runtime_status_generation_rechecked_before_publication(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    epoch = [0]
    plan = prepare_runtime_agent_dossier(authorized=("context",), preset="all",
        destination=tmp_path / "agents.zip", is_current=lambda: True,
        identity_id="fixture-A", identity_wide_authorized=True,
        status=SimpleNamespace(snapshot=lambda identity: _status_fixture(epoch=epoch[0])))
    review = plan.review()
    original = os.fsync

    def change(fd):
        original(fd)
        epoch[0] += 2  # A -> B -> A, same identity but different generation.

    monkeypatch.setattr(os, "fsync", change)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


def test_runtime_revocation_while_reading_journal_prevents_review(tmp_path):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    live = [True]

    def read():
        live[0] = False
        return _journal_fixture()

    with pytest.raises(VaultError, match="agent_dossier_stale"):
        prepare_runtime_agent_dossier(authorized=("journal",), preset="all",
            destination=tmp_path / "agents.zip", is_current=lambda: live[0],
            global_journal_authorized=True, diagnostics=SimpleNamespace(export_raw_journal=read))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("reason", ["journal_empty", "journal_export_limit"])
def test_runtime_missing_journal_does_not_claim_empty(tmp_path, reason):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    def read():
        raise ValueError(reason)

    plan = prepare_runtime_agent_dossier(authorized=("journal",), preset="all",
        destination=tmp_path / "agents.zip", is_current=lambda: True,
        global_journal_authorized=True, diagnostics=SimpleNamespace(export_raw_journal=read))
    assert plan.review()["manifest"]["sections"] == [{"id": "journal", "coverage": "unavailable", "members": []}]


@pytest.mark.parametrize("raw", [b"invalid", b'{"coverage":"available"}', b"x" * 12_000_001])
def test_runtime_rejects_malformed_or_oversized_raw_journal(tmp_path, raw):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    with pytest.raises(VaultError, match="agent_dossier_journal_invalid"):
        prepare_runtime_agent_dossier(authorized=("journal",), preset="all",
            destination=tmp_path / "agents.zip", is_current=lambda: True,
            global_journal_authorized=True, diagnostics=SimpleNamespace(export_raw_journal=lambda: raw))
    assert not list(tmp_path.iterdir())


def test_runtime_status_error_is_closed(tmp_path):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    def fail(_identity):
        raise RuntimeError("fixture-secret")

    with pytest.raises(VaultError, match="^agent_dossier_stale$"):
        prepare_runtime_agent_dossier(authorized=("context",), preset="all",
            destination=tmp_path / "agents.zip", is_current=lambda: True,
            identity_id="fixture-A", identity_wide_authorized=True,
            status=SimpleNamespace(snapshot=fail))
    assert not list(tmp_path.iterdir())


def test_dossier_binds_one_manual_http_archive_and_its_binary_policy(tmp_path, monkeypatch):
    import httpx
    from cifereca import http_trace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier
    from cifereca.core.capture_vault_service import CoreCaptureVault
    from cifereca.plugin_api.capture_vault import CaptureScope

    monkeypatch.setattr(http_trace, "_trace_active", lambda: True)
    capture = http_trace.HTTPTraceCapture(include_binary=True)
    exchange = capture.begin(httpx.Request("GET", "https://fixture.invalid/resource"), "fixture")
    exchange.finish_body("request", "complete")
    exchange.response(httpx.Response(200, headers={"content-type": "application/octet-stream"}))
    exchange.observe("response", b"\x00fixture-private-binary")
    exchange.finish_body("response", "complete")
    exchange.terminal("complete")
    snapshot = capture.snapshot()
    payload = http_trace.build_http_trace_zip(snapshot)
    monkeypatch.setattr(http_trace, "HTTP_TRACE", capture)

    manual = CaptureScope()
    private = CaptureScope("fixture", "connection", "account", "identity")
    vault = CoreCaptureVault(tmp_path / "vault", tmp_path / "secrets",
                             authorize_scope=lambda _producer, scope: scope in (manual, private))
    try:
        port = vault.for_plugin("ui.page.diagnostics")
        other = vault.for_plugin("ui.page.browser-recorder")
        writer = port.begin(manual, snapshot["session_ref"], consented=True)
        writer.save(payload, "completed", force=True)
        private_writer = port.begin(private, snapshot["session_ref"], consented=True)
        private_writer.save(payload, "completed", force=True)
        recorder = other.begin(manual, snapshot["session_ref"], consented=True)
        recorder.save(payload, "completed", force=True)

        destination = tmp_path / "agent.zip"

        def prepare(capture_id):
            return prepare_runtime_agent_dossier(
                authorized=("captures",), preset="all", destination=destination,
                is_current=lambda: True, manual_http_capture_id=capture_id, capture_vault=port,
            )

        with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
            prepare(None)
        for forbidden in (private_writer.capture_id, recorder.capture_id):
            with pytest.raises(VaultError, match="vault_scope_denied"):
                prepare(forbidden)

        plan = prepare(writer.capture_id)
        review = plan.review()
        section, = review["manifest"]["sections"]
        assert section["coverage"] == "partial"
        assert section["members"][0]["sha256"] == sha256(payload).hexdigest()
        capture.set_include_binary(False)
        capture.set_include_binary(True)
        with pytest.raises(VaultError, match="agent_dossier_stale"):
            plan.publish(review_id=review["review_id"], destination=review["destination"],
                         sha256_hex=review["sha256"], confirmed=True)
        assert not destination.exists()

        capture.set_include_binary(False)
        plan = prepare(writer.capture_id)
        review = plan.review()
        plan.publish(review_id=review["review_id"], destination=review["destination"],
                     sha256_hex=review["sha256"], confirmed=True)
        assert destination.stat().st_mode & 0o777 == 0o600
        with ZipFile(destination) as dossier:
            archive = dossier.read("sections/captures/manual-http-archive.zip")
        assert b"fixture-private-binary" not in archive
        assert port.read(manual, writer.capture_id).payload == payload
    finally:
        vault.close()


def test_runtime_dossier_real_core_ports_and_generation(tmp_path, monkeypatch):
    from cifereca import paths
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier
    from cifereca.core.runtime import CiferecaCore
    from cifereca.core.source_context import revoke_source_context

    with CiferecaCore.open(config_path=tmp_path / "config.json",
                           database_path=tmp_path / "state.sqlite",
                           builtin_ui=False, no_plugins=True, activate_plugins=False) as core:
        status = core.brokers["status"]
        diagnostics = core.brokers["diagnostics"]
        identity = core.library.current_identity.identity_id
        log = tmp_path / "fixture.log"
        log.write_text("2026-12-05 09:00:00,000 INFO cifereca login=fixture password=secret-test\n",
                       encoding="utf-8")
        monkeypatch.setattr(paths, "log_file", lambda: log)
        raw = diagnostics.export_raw_journal()

        def forbidden(*_args, **_kwargs):
            pytest.fail("active check or recipe called")

        monkeypatch.setattr(status, "check_local", forbidden)
        monkeypatch.setattr(status, "request_recipe", forbidden)
        snapshot = status.snapshot
        reads = []

        def counted(identity_id):
            reads.append(identity_id)
            return snapshot(identity_id)

        monkeypatch.setattr(status, "snapshot", counted)
        args = dict(authorized=("context", "journal"), preset="all", is_current=lambda: True,
                    identity_id=identity, identity_wide_authorized=True, global_journal_authorized=True,
                    status=status, diagnostics=diagnostics)
        dest = tmp_path / "agents.zip"
        plan = prepare_runtime_agent_dossier(destination=dest, **args)
        review = plan.review()
        _publish_plan(plan, review)
        with ZipFile(dest) as archive:
            assert archive.read("sections/journal/global-retained-journal.json") == raw
            view = json.loads(archive.read("sections/context/identity-status.json"))
            assert view["identity_id"] == identity
            assert view["schema"] == "cifereca.status/1"
        stale = tmp_path / "stale.zip"
        plan = prepare_runtime_agent_dossier(destination=stale, **args)
        review = plan.review()
        revoke_source_context(core.library)
        with pytest.raises(VaultError, match="agent_dossier_stale"):
            _publish_plan(plan, review)
        assert not stale.exists()
        assert reads == [identity, identity]  # one frozen snapshot per plan
        assert not (tmp_path / "capture-vault-v1").exists()
        assert core.brokers["tasks"]._executor is None


def test_commit_revoke_before_admission_closes_publication(tmp_path):
    from cifereca.core.agent_dossier import prepare_agent_dossier

    def commit(admit):
        assert plan.revoke() is True
        return admit()

    plan = prepare_agent_dossier(("journal",), {"journal": ("available", {"x": b"fixture"})},
        destination=tmp_path / "agents.zip", max_bytes=8192, is_current=lambda: True, commit_guard=commit)
    review = plan.review()
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


def test_commit_guard_must_actually_admit(tmp_path):
    from cifereca.core.agent_dossier import prepare_agent_dossier

    plan = prepare_agent_dossier(("journal",), {"journal": ("empty", {})},
        destination=tmp_path / "agents.zip", max_bytes=8192, is_current=lambda: True,
        commit_guard=lambda _admit: True)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, plan.review())
    assert not list(tmp_path.iterdir())


def test_commit_failure_remains_single_use(tmp_path, monkeypatch):
    import os

    plan = _prepare_plan(tmp_path)
    review = plan.review()

    def fail(*_args, **_kwargs):
        assert plan.revoke() is False
        raise OSError("fixture")

    monkeypatch.setattr(os, "link", fail)
    with pytest.raises(VaultError, match="private_zip_write_failed"):
        _publish_plan(plan, review)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        _publish_plan(plan, review)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("phase", ["review", "commit"])
def test_runtime_generation_only_check_preserves_revocation(tmp_path, phase):
    from types import SimpleNamespace
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    epoch = [0]
    snapshots, generations = [], []

    def snapshot(_identity):
        snapshots.append(1)
        return _status_fixture(epoch=epoch[0])

    def same(identity, expected):
        generations.append(1)
        return identity == "fixture-A" and expected == ("fixture-runtime", epoch[0], 0, 0, 0)

    def commit(admit):
        epoch[0] += 2
        return admit()

    plan = prepare_runtime_agent_dossier(authorized=("context",), preset="all",
        destination=tmp_path / "agents.zip", is_current=lambda: True,
        identity_id="fixture-A", identity_wide_authorized=True,
        status=SimpleNamespace(snapshot=snapshot, generation_current=same), commit_guard=commit)
    if phase == "review":
        epoch[0] += 2
        with pytest.raises(VaultError, match="agent_dossier_stale"):
            plan.review()
    else:
        with pytest.raises(VaultError, match="agent_dossier_stale"):
            _publish_plan(plan, plan.review())
    assert snapshots == [1] and generations
    assert not list(tmp_path.iterdir())


def test_core_status_generation_current_is_passive_and_exact(monkeypatch):
    from types import SimpleNamespace
    from cifereca.core.status import CoreStatus

    status = CoreStatus.__new__(CoreStatus)
    status._closed = False
    status._instance = "fixture-runtime"
    status._service = SimpleNamespace(current_identity=SimpleNamespace(identity_id="A"),
        _source_context_epoch=1, _account_context_epoch=2,
        plugin_manager=SimpleNamespace(registry_generation=4))
    health = [False, 3]
    status._health = SimpleNamespace(setting_state=lambda: tuple(health))

    def forbidden(*_args):
        pytest.fail("generation guard must not read Status snapshot")

    monkeypatch.setattr(status, "snapshot", forbidden)
    generation = ("fixture-runtime", 1, 2, 3, 4)
    assert status.generation_current("A", generation) is True
    assert status.generation_current("B", generation) is False
    assert status.generation_current("A", None) is False
    health[1] += 2
    assert status.generation_current("A", generation) is False
    assert status.generation_current("A", ("fixture-runtime", 1, 2, 5, 4)) is True
    status._closed = True
    assert status.generation_current("A", ("fixture-runtime", 1, 2, 5, 4)) is False


@pytest.mark.parametrize("state", ["active", "stopped", "not_started"])
def test_runtime_performance_is_one_frozen_process_snapshot(tmp_path, state):
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier

    report = {"schema": "cifereca.performance.phases/1",
              "detailed_capture_enabled": state == "active",
              "resource_window": {"state": state}, "no_samples": True, "remote_upload": False}
    reads = []
    def read():
        reads.append(1)
        return report
    expected = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2).encode()
    dest = tmp_path / "agents.zip"
    plan = prepare_runtime_agent_dossier(authorized=("data",), preset="all",
        destination=dest, is_current=lambda: True, performance_authorized=True, read_performance=read)
    review = plan.review()
    assert review["manifest"]["sections"][0]["coverage"] == "partial"
    report["no_samples"] = False
    _publish_plan(plan, review)
    with ZipFile(dest) as bundle:
        assert bundle.read("sections/data/performance.json") == expected
    assert reads == [1]


@pytest.mark.parametrize("reader", [None, lambda: {}, lambda: {
    "schema": "cifereca.performance.phases/1", "detailed_capture_enabled": False, "remote_upload": True},
    lambda: {"schema": "cifereca.performance.phases/1", "detailed_capture_enabled": False,
             "remote_upload": False, "large": "x" * 1_000_001}])
def test_runtime_invalid_performance_is_unavailable(tmp_path, reader):
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier
    plan = prepare_runtime_agent_dossier(authorized=("data",), preset="all",
        destination=tmp_path / "agents.zip", is_current=lambda: True,
        performance_authorized=True, read_performance=reader)
    assert plan.review()["manifest"]["sections"][0] == {
        "id": "data", "coverage": "unavailable", "members": []}


def test_performance_scope_and_revocation(tmp_path):
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier
    dest = tmp_path / "agents.zip"
    def forbidden():
        pytest.fail("unselected or unadmitted performance read")
    with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
        prepare_runtime_agent_dossier(authorized=("data",), preset="all", destination=dest,
            is_current=lambda: True, read_performance=forbidden)
    plan = prepare_runtime_agent_dossier(authorized=("versions", "data"), selected=("versions",),
        destination=dest, is_current=lambda: True, performance_authorized=True, read_performance=forbidden)
    assert "data" in plan.review()["manifest"]["not_selected"]
    active = True
    def revoked():
        nonlocal active
        active = False
        return {}
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        prepare_runtime_agent_dossier(authorized=("data",), preset="all", destination=dest,
            is_current=lambda: active, performance_authorized=True, read_performance=revoked)
    assert not dest.exists()


def test_source_kit_exact_bounded_no_links(tmp_path, monkeypatch):
    from cifereca.core import capture_devkit

    monkeypatch.setattr(capture_devkit, "__file__", str(tmp_path / "capture_devkit.py"))
    names = capture_devkit._DIAGNOSTIC_SOURCE_NAMES
    raw = b"# exact local bytes\r\n"
    (tmp_path / names[0]).write_bytes(raw)
    (tmp_path / "private.txt").write_bytes(b"SECRET")
    (tmp_path / names[1]).symlink_to(tmp_path / "private.txt")
    (tmp_path / names[2]).write_bytes(b"x" * (capture_devkit._MAX_SOURCE_BYTES + 1))
    (tmp_path / names[3]).mkdir()
    import os
    os.mkfifo(tmp_path / names[4])
    (tmp_path / names[5]).write_bytes(b"\x00")
    kit = capture_devkit.diagnostics_source_kit()
    assert set(kit) == {"core/" + names[0], "source-coverage.json"}
    assert kit["core/" + names[0]] == raw
    coverage = json.loads(kit["source-coverage.json"])
    assert coverage["missing"] == list(names[1:])
    assert coverage["included"] == ["core/" + names[0]]
    assert b"SECRET" not in b"".join(kit.values())
    (tmp_path / names[0]).unlink()
    assert capture_devkit.diagnostics_source_kit() == {}


def test_source_dossier_explicit_admission_and_frozen_bytes(tmp_path, monkeypatch):
    from cifereca.core import capture_devkit
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier, prepare_installed_agent_dossier

    reads = []
    original = {"core/status.py": b"original", "source-coverage.json": b"{}"}
    def source():
        reads.append(True)
        return dict(original)
    monkeypatch.setattr(capture_devkit, "diagnostics_source_kit", source)
    dest = tmp_path / "source.zip"
    args = dict(authorized=("source",), selected=("source",), destination=dest, is_current=lambda: True)
    with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
        prepare_runtime_agent_dossier(**args)
    assert reads == []
    plan = prepare_runtime_agent_dossier(**args, source_authorized=True)
    review = plan.review()
    assert review["manifest"]["sections"][0]["coverage"] == "partial"
    original["core/status.py"] = b"changed"
    _publish_plan(plan, review)
    with ZipFile(dest) as archive:
        assert archive.read("sections/source/core/status.py") == b"original"
    assert reads == [True]
    monkeypatch.setattr(capture_devkit, "diagnostics_source_kit", lambda: {})
    plan = prepare_installed_agent_dossier(("source",), destination=tmp_path / "missing.zip",
                                          is_current=lambda: True)
    assert plan.review()["manifest"]["sections"][0]["coverage"] == "unavailable"


def test_source_kit_refuses_hardlinks_and_ancestor_symlinks(tmp_path, monkeypatch):
    from cifereca.core import capture_devkit

    root = tmp_path / "installed"
    root.mkdir()
    secret = tmp_path / "private.txt"
    secret.write_bytes(b"SECRET")
    import os
    os.link(secret, root / capture_devkit._DIAGNOSTIC_SOURCE_NAMES[0])
    monkeypatch.setattr(capture_devkit, "__file__", str(root / "capture_devkit.py"))
    assert capture_devkit.diagnostics_source_kit() == {}
    (root / capture_devkit._DIAGNOSTIC_SOURCE_NAMES[1]).write_bytes(b"source")
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(capture_devkit, "__file__", str(alias / "installed" / "capture_devkit.py"))
    assert capture_devkit.diagnostics_source_kit() == {}


@pytest.mark.parametrize("confirm", [False, True])
def test_source_cli_headless_exact_review(tmp_path, monkeypatch, capsys, confirm):
    from cifereca import cli
    from cifereca.core import capture_devkit

    monkeypatch.setattr(cli.CiferecaCore, "open", lambda *a, **k: pytest.fail("Core started"))
    monkeypatch.setattr(capture_devkit, "diagnostics_source_kit",
                        lambda: {"core/status.py": b"source", "source-coverage.json": b"{}"})
    target = tmp_path / "source.zip"
    def response(_):
        assert not target.exists()
        review = json.loads(capsys.readouterr().out)
        assert review["manifest"]["sections"][0]["id"] == "source"
        return review["review_id"] if confirm else ""
    monkeypatch.setattr("builtins.input", response)
    assert cli.main(["agent-dossier", "--section", "source", "--output", str(target)]) == (0 if confirm else 2)
    assert target.exists() is confirm
    if confirm:
        with ZipFile(target) as archive:
            assert archive.read("sections/source/core/status.py") == b"source"
        assert target.stat().st_mode & 0o777 == 0o600


def test_passive_statistics_dossier_independent_of_detailed_capture(tmp_path):
    from cifereca.core.agent_dossier import prepare_runtime_agent_dossier
    values = {"cover_pipeline": {"requested": 3, "cache_schema": "v2"},
              "history_cover_search": {"matched": 2},
              "ui_performance": {"render": {"count": 1, "p50_ms": 3.5,
                                           "p95_ms": 3.5, "max_ms": 3.5}}}
    reads = []
    def passive():
        reads.append(1)
        return values
    destination = tmp_path / "passive.zip"
    args = dict(authorized=("data",), selected=("data",), destination=destination,
                is_current=lambda: True, read_passive_statistics=passive)
    with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
        prepare_runtime_agent_dossier(**args)
    assert not reads
    plan = prepare_runtime_agent_dossier(**args, performance_authorized=True)
    review = plan.review()
    assert reads == [1]
    values["cover_pipeline"]["requested"] = 99
    _publish_plan(plan, review)
    with ZipFile(destination) as bundle:
        doc = json.loads(bundle.read("sections/data/passive-statistics.json"))
        assert doc["groups"]["cover_pipeline"]["requested"] == 3
        assert doc["groups"]["history_cover_search"] == {"matched": 2}
        assert doc["groups"]["ui_performance"]["render"]["p95_ms"] == 3.5
        assert doc["unavailable"] == []
        assert "sections/data/performance.json" not in bundle.namelist()


def test_passive_statistics_never_exports_unknown_fields_or_labels():
    from cifereca.core.passive_diagnostic_statistics import passive_statistics_bytes
    data = passive_statistics_bytes({
        "cover_pipeline": {"requested": 3, "PRIVATE": 8},
        "history_cover_search": {"matched": 2},
        "ui_performance": {"PRIVATE": {"count": 1, "p50_ms": 2, "p95_ms": 2, "max_ms": 2}},
    })
    doc = json.loads(data)
    assert doc["groups"] == {"history_cover_search": {"matched": 2}}
    assert doc["unavailable"] == ["cover_pipeline", "ui_performance"]
    assert b"PRIVATE" not in data
