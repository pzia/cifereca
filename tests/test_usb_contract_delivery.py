"""Contract dispatch through the installed registry and a declared local reader."""
from hashlib import sha256
import json
from pathlib import Path
from time import time
from zipfile import ZipFile

import pytest

from cifereca.core.device_usb_copy_admission import UsbCopyConsent
from cifereca.core.device_usb_execution_broker import ReaderUsbExecutionBrokerImpl
from cifereca.core.device_usb_mount import observe_linux_usb_mount
from cifereca.core.device_usb_operation_journal import SqliteUsbOperationJournal
from cifereca.core.library_audit_roots import configured_identity_roots
from scripts.plugin_packaging import build_plugin_zip
from tests.test_http_plain_delivery import core
from tests.test_p1_2854_usb_dry_run_coordinator import epub_bytes

ROOT = Path(__file__).resolve().parents[1] / "src/plugins/storage-usb"
ALT = "storage.alternative"
MODULE = """
class Writer:
    calls = 0
    def activate(self, context):
        return self
    def write_usb_stage(self, payload, append):
        self.calls += 1
        append(payload[:10])
        append(payload[10:])
PLUGIN = Writer()
"""


def install(core, *, priority=100, module=MODULE, capable=True, version="1.0.0", replace=False):
    doc = json.loads((ROOT / "cifereca-plugin.json").read_text())
    doc["package"]["id"] = "org.test.storage.alternative"
    doc["package"]["version"] = version
    descriptor = doc["plugins"][0]
    descriptor.update(id=ALT, version=version, entrypoint="alternate_usb:PLUGIN", priority=priority)
    if not capable:
        descriptor["capabilities"] = []
    path = core.config.path.parent / "writer.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("cifereca-plugin.json", json.dumps(doc))
        archive.writestr("alternate_usb.py", module)
    core.plugins.install(path, replace=replace)
    core.plugins.activate()
    assert core.plugins.status(ALT).state == "ready"


@pytest.fixture
def reader(core, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    db = core.storage
    core.library.select_identity("test")
    library = configured_identity_roots(core.config, "test")["test"][0]
    library.mkdir(parents=True, exist_ok=True)
    source = library / "book.epub"
    payload = epub_bytes()
    source.write_bytes(payload)
    digest = sha256(payload).hexdigest()
    artifact = "sha256:" + digest
    db.artifact_put(dict(artifact_id=artifact, sha256=digest, size=len(payload),
                         media_format="epub", metadata={"artifact_kind": "file"}))
    db.placement_put(dict(artifact_id=artifact, path=str(source), identity_id="test",
                          provider_id="local", source_item_id="imported", state="present",
                          metadata={}))
    root = tmp_path / "reader"
    root.mkdir()
    ids = dict(identity_id="test", device_id="local-a")
    db.device_local_reader_declare(**ids, label="Local", root=root, enabled=True)
    binding = db.device_binding_get("local-a")
    fingerprint = binding["metadata"]["usb_fingerprint"]
    db.device_usb_reader_formats_set(**ids, usb_fingerprint=fingerprint, supported_formats=("epub",))
    db.device_usb_intent_set(**ids, artifact_id=artifact, desired_state="keep")
    target = db.device_usb_reserve_pending_target(**ids, artifact_id=artifact)
    proof = observe_linux_usb_mount(identity_id="test", binding=binding, mountpoint=root)
    broker = ReaderUsbExecutionBrokerImpl(core.library)
    args = dict(**ids, mountpoint=root, mount_key=proof.scope_key()[2:],
                expected_profile_epoch=core.library._account_context_epoch)
    assert broker.initialize_target(**args)
    now = int(time())
    consent = UsbCopyConsent("test", "local-a", fingerprint, artifact, digest,
                             "epub", target, "a" * 32, now, now + 240)
    yield broker, dict(**args, confirmations=(consent,)), root / target, payload
    assert source.read_bytes() == payload


@pytest.mark.parametrize("route", ["direct", "delta"])
def test_alternate_only(core, reader, route):
    install(core)
    broker, args, final, payload = reader
    consent, = args["confirmations"]
    assert core.plugins.service("storage.usb") is None
    if route == "direct":
        result = broker.execute_one(confirmation=consent, mountpoint=args["mountpoint"],
                                    expected_profile_epoch=args["expected_profile_epoch"])
    else:
        result = broker.admit_delta(**args)()
    assert result.copied == 1, result
    assert core.plugins.service(ALT).calls == 1
    assert final.read_bytes() == payload
    assert SqliteUsbOperationJournal(core.storage).get(consent.operation_id).phase == "completed"


def original(core):
    core.plugins.install(build_plugin_zip(ROOT, core.config.path.parent))
    core.plugins.activate()
    assert core.plugins.status("storage.usb").state == "ready"


@pytest.mark.parametrize("case", ["absent", "tie", "method", "capability", "disabled"])
def test_unavailable_before_pending(core, reader, case):
    if case == "tie":
        original(core)
    if case != "absent":
        install(core, capable=case != "capability",
                module=MODULE.replace("write_usb_stage", "wrong") if case == "method" else MODULE)
    if case == "disabled":
        core.plugins.set_enabled(ALT, False)
    broker, args, final, _ = reader
    with pytest.raises(ValueError, match="reader_delta_storage_unavailable"):
        broker.admit_delta(**args)
    assert not final.exists()
    assert SqliteUsbOperationJournal(core.storage).get(args["confirmations"][0].operation_id) is None


@pytest.mark.parametrize("change", ["none", "disable", "aba", "priority", "priority-aba", "deactivate",
                                    "attach", "replace", "rollback", "remove"])
def test_pinned_higher_priority_writer(core, reader, change):
    original(core)
    install(core, priority=110)
    broker, args, final, payload = reader
    writer = core.plugins.service(ALT)
    worker = broker.admit_delta(**args)
    if change == "none":
        assert worker().copied == 1
        assert writer.calls == 1
        assert final.read_bytes() == payload
    else:
        if change.startswith("priority"):
            core.plugins.set_priority(ALT, 90)
            if change == "priority-aba":
                core.plugins.set_priority(ALT, 110)
        elif change == "attach":
            from cifereca.plugins import PluginManager
            manager = core.plugins
            other = PluginManager(headless=True, package_store=manager.packages,
                                  state_store=manager.state, config_store=manager.config)
            core.library.attach_plugin_manager(other)
            core.library.attach_plugin_manager(manager)
        elif change == "replace":
            install(core, priority=110, replace=True)
        elif change == "rollback":
            install(core, priority=110, version="1.0.1")
            assert core.plugins.rollback("org.test.storage.alternative") == "1.0.0"
        elif change == "remove":
            core.plugins.remove_package("org.test.storage.alternative")
        elif change == "deactivate":
            core.plugins.deactivate_all()
        else:
            core.plugins.set_enabled(ALT, False)
            if change == "aba":
                core.plugins.set_enabled(ALT, True)
        assert worker().status == "blocked"
        assert not final.exists()
        assert writer.calls == 0
        assert SqliteUsbOperationJournal(core.storage).get(args["confirmations"][0].operation_id) is None
    assert worker().status == "blocked"


def test_revocation_after_staged_bytes(core, reader):
    original(core)
    install(core, priority=110, module=MODULE.replace("append(payload[10:])",
                                                     "append(payload[10:])\n        self.revoke()"))
    broker, args, final, _ = reader
    writer = core.plugins.service(ALT)
    writer.revoke = lambda: core.plugins.set_enabled(ALT, False)
    result = broker.admit_delta(**args)()
    assert writer.calls == 1
    assert result.copied == 0
    assert not final.exists()
    entry = SqliteUsbOperationJournal(core.storage).get(args["confirmations"][0].operation_id)
    assert entry.phase != "completed"


def test_original_only_with_no_optimizer(core, reader):
    original(core)
    broker, args, final, payload = reader
    assert not core.plugins.services("document.transformer")
    assert broker.admit_delta(**args)().copied == 1
    assert final.read_bytes() == payload


def test_receipted_removal_does_not_require_a_writer(core, reader):
    from cifereca.core.device_usb_removal_review import UsbRemovalConsent

    install(core)
    broker, args, final, payload = reader
    copy, = args["confirmations"]
    assert broker.admit_delta(**args)().copied == 1
    assert final.read_bytes() == payload
    core.plugins.remove_package("org.test.storage.alternative")
    assert not core.plugins.services("storage.target")
    core.storage.device_usb_intent_set(identity_id=copy.identity_id, device_id=copy.device_id,
                                       artifact_id=copy.artifact_id, desired_state="remove")
    now = int(time())
    removal = UsbRemovalConsent(copy.identity_id, copy.device_id, copy.usb_fingerprint,
                                copy.artifact_id, copy.sha256, copy.target_relative_path,
                                copy.operation_id, "b" * 32, now, now + 240)
    assert broker.admit_delta(**dict(args, confirmations=(removal,)))().removed == 1
    assert not final.exists()
