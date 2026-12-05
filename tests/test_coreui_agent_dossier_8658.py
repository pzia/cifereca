"""#8658 trusted assistant controller on the real GTK-free page dispatcher."""
import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from cifereca.core.capture_vault import VaultError
from cifereca.core.source_context import revoke_source_context
from cifereca.gui.agent_dossier_controller import AgentDossierController
from cifereca.gui.page_lifecycle_controller import PageLifecycleDispatcher
from cifereca.plugin_api.page_lifecycle import PageLifecycleV1
from cifereca.plugin_api.status import StatusSnapshot


@pytest.fixture
def host(monkeypatch):
    from cifereca import startup_revision
    from cifereca.core import capture_devkit

    monkeypatch.setattr(startup_revision, "build_identity", lambda: {"status": "known"})
    monkeypatch.setattr(capture_devkit, "core_contract_kit", lambda: {"fixture.txt": b"contract"})
    reads = []
    service = SimpleNamespace(current_identity=SimpleNamespace(identity_id="A"),
                              current_account=None, _source_context_epoch=0, _account_context_epoch=0)
    manager = SimpleNamespace(registry_generation=0)

    def snapshot(identity):
        return StatusSnapshot(identity, ("runtime", service._source_context_epoch,
                              service._account_context_epoch, 0, manager.registry_generation), (), (), False)

    def raw():
        reads.append("journal")
        return json.dumps({"format": "cifereca-raw-journal-events", "schema_version": 1,
                           "coverage": "available", "atomic": False, "events": [{"message": "fixture"}],
                           "rotation_gaps": [], "active_log_missing": False}).encode()

    ports = {"status": SimpleNamespace(snapshot=snapshot), "diagnostics": SimpleNamespace(export_raw_journal=raw)}

    def broker(name):
        reads.append(name)
        return ports[name]

    manager.broker = broker
    window = SimpleNamespace(_closed=False, _shell_page_rebuild_token=object(),
                             service=service, plugin_manager=manager)
    dispatcher = PageLifecycleDispatcher(lambda: not window._closed, lambda code: pytest.fail(code))
    window._page_lifecycle_dispatcher = dispatcher
    dispatcher.context_changed("A", None)
    for route in ("status", "diagnostics"):
        assert dispatcher.mount(route, SimpleNamespace(cifereca_page_lifecycle_v1=PageLifecycleV1(
            lambda event: None, lambda event: None)))
    dispatcher.show("status")
    return window, dispatcher, reads


def publish(controller, review, **changes):
    args = dict(review_id=review["review_id"], destination=review["destination"],
                sha256_hex=review["sha256"], confirmed=True)
    args.update(changes)
    return controller.publish(**args)


def test_assistant_all_is_not_global_admission(host, tmp_path):
    window, _, reads = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(preset="all", destination=tmp_path / "agents.zip")
    assert {row["id"] for row in review["manifest"]["sections"]} == {"contracts", "versions"}
    assert reads == []
    assert not list(tmp_path.iterdir())
    publish(controller, review)
    with ZipFile(tmp_path / "agents.zip") as archive:
        assert not any("journal" in name for name in archive.namelist())
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)


def test_assistant_scope_explicit_and_exact(host, tmp_path):
    window, _, reads = host
    controller = AgentDossierController(window, "status")
    destination = tmp_path / "agents.zip"
    with pytest.raises(VaultError):
        controller.prepare(selected=("journal",), destination=destination)
    assert reads == []
    review = controller.prepare(preset="investigation", destination=destination,
                                identity_wide_confirmed=True, global_journal_confirmed=True)
    assert reads.count("journal") == 1
    assert set(reads) == {"status", "diagnostics", "journal"}
    assert "global (toutes les identités)" in review["warning"]
    publish(controller, review)
    with ZipFile(destination) as archive:
        assert json.loads(archive.read("sections/context/identity-status.json"))["identity_id"] == "A"


@pytest.mark.parametrize("change", ["navigation", "identity", "account_epoch", "source_epoch",
                                    "registry", "shell", "detach", "dispose", "closed", "deferred"])
def test_assistant_real_view_or_epoch_invalidation(host, tmp_path, change):
    window, dispatcher, _ = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    if change == "navigation":
        dispatcher.show("diagnostics")
        dispatcher.show("status")
    elif change == "identity":
        dispatcher.context_changed("B", None)
        dispatcher.context_changed("A", None)
    elif change == "account_epoch":
        window.service._account_context_epoch += 2
    elif change == "source_epoch":
        revoke_source_context(window.service)
    elif change == "registry":
        window.plugin_manager.registry_generation += 1
    elif change == "shell":
        window._shell_page_rebuild_token = object()
    elif change == "detach":
        dispatcher.detach("status")
    elif change == "dispose":
        dispatcher.dispose()
    elif change == "closed":
        window._closed = True
    else:
        dispatcher.context_changed("A", None, defer=True)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)
    assert not list(tmp_path.iterdir())


def test_assistant_edit_invalidates_review_and_late_callback(host, tmp_path):
    window, _, _ = host
    controller = AgentDossierController(window, "status")
    first = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    controller.invalidate()
    second = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    assert first["sha256"] == second["sha256"] and first["review_id"] != second["review_id"]
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, first)
    assert not list(tmp_path.iterdir())
    publish(controller, second)


def test_assistant_close_and_wrong_destination_fail_closed(host, tmp_path):
    window, _, _ = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    with pytest.raises(VaultError, match="agent_dossier_confirmation_required"):
        publish(controller, review, destination=str(tmp_path / "other.zip"))
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)
    controller.close()
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    assert not list(tmp_path.iterdir())


def test_assistant_reentrant_scope_change_before_publication(host, tmp_path, monkeypatch):
    import os

    window, dispatcher, _ = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    original = os.fsync

    def change(fd):
        original(fd)
        dispatcher.show("diagnostics")

    monkeypatch.setattr(os, "fsync", change)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)
    assert not list(tmp_path.iterdir())


def test_assistant_requires_live_mounted_page(host):
    window, _, _ = host
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        AgentDossierController(window, "diagnostics")
    with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
        AgentDossierController(window, "library")
