"""#6777 optional native receipt. Run from a checkout with the Optimizer dependencies.

python -m pytest tests/reader_transfer_witness.py
Only the explicitly selected variant is added to the isolated local reader.
"""

import random
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import time
from zipfile import ZipFile

import pytest
from PIL import Image

from cifereca.core import CiferecaCore
from cifereca.core.device_usb_copy_admission import UsbCopyConsent
from cifereca.core.device_usb_execution_broker import ReaderUsbExecutionBrokerImpl
from cifereca.core.device_usb_mount import observe_linux_usb_mount
from cifereca.core.library_audit_roots import configured_identity_roots
from cifereca.core.reader_transfer_preparation import prepare_transfer
from cifereca.plugin_api import TransformRequest
from scripts.plugin_packaging import build_plugin_zip
from cifereca.config import Config

NAME = "document.transformer.epub-optimizer"
PROFILE = "device.profile.kobo-clara-bw"
ROOT = Path(__file__).resolve().parents[1] / "src/plugins"


def epub(path):
    img = Image.frombytes("RGB", (1400, 1600), random.Random(6777).randbytes(1400 * 1600 * 3))
    data = BytesIO()
    img.save(data, format="JPEG", quality=95)
    with ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        z.writestr(
            "content.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:abc</dc:identifier><dc:title>Demo</dc:title><dc:language>fr</dc:language></metadata><manifest><item id="page" href="page.xhtml" media-type="application/xhtml+xml"/><item id="image" href="image.jpg" media-type="image/jpeg"/></manifest><spine><itemref idref="page"/></spine></package>',
        )
        z.writestr(
            "page.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body><img src="image.jpg"/></body></html>',
        )
        z.writestr("image.jpg", data.getvalue())


AT_WRITER = ("queue_disconnect", "queue_identity_aba", "queue_service_aba")


@pytest.mark.parametrize(
    "case", ("queue", "queue_aba", "queue_gtk", "queue_restart", "queue_disconnect",
             "queue_identity_aba", "queue_service_aba", "copy", "revoked", "stale", "tampered",
             "other_profile", "cancel")
)
def test_illustrated(tmp_path, monkeypatch, case):
    config = Config(tmp_path / "config.json")
    config.set("library.directory", str(tmp_path / "books"))
    config.set("identities", [{"id": name, "label": name} for name in ("test", "other")])
    config.set("providers.accounts", [])
    config.save()
    settings = dict(config_path=config.path, database_path=tmp_path / "db", builtin_ui=False)
    if case in AT_WRITER:
        import threading
        from cifereca.storage import Storage

        # A trace point, not a substitute for the real writer or its transaction.
        fired = []
        previous = threading.getprofile()

        def revoke(frame, event, arg):
            if event == "call" and frame.f_code is Storage.device_usb_intent_set.__code__ and not fired:
                if case == "queue_disconnect":
                    core.library.disconnect_configured()
                elif case == "queue_identity_aba":
                    core.library.select_identity("other")
                    core.library.select_identity("test")
                else:
                    core.plugins.set_enabled(NAME, False)
                    core.plugins.set_enabled(NAME, True)
                fired.append(True)

        threading.setprofile(revoke)
        try:
            with CiferecaCore.open(**settings) as core:
                illustrated(core, tmp_path, monkeypatch, case)
        finally:
            threading.setprofile(previous)
            assert fired == [True]
        return
    with CiferecaCore.open(**settings) as core:
        receipt = illustrated(core, tmp_path, monkeypatch, case)
    if case == "queue_restart":
        scope, source, raw, path, variant, before = receipt
        with CiferecaCore.open(**settings) as reopened:
            reopened.library.select_identity("test")
            assert not reopened.storage.device_placements()
            assert reopened.storage.device_binding_get("test-reader")["metadata"]["reader_transfer_profile"] == PROFILE
            review = prepare_transfer(reopened.library, **scope)
            (option,) = review.options
            assert option.reuse_artifact_id == variant.artifact_id
            assert not reopened.storage.device_placements()
            result = review.submit_variant(option, queue=True).result(timeout=30)
            assert result.sha256 == variant.sha256
            (wish,) = reopened.storage.device_placements()
            assert wish["artifact_id"] == variant.artifact_id
            assert wish["observed_state"] == "unknown"
            assert source.read_bytes() == raw and not list((tmp_path / "device").iterdir())
            assert (path.stat().st_ino, path.stat().st_mtime_ns) == before
            assert sha256(path.read_bytes()).hexdigest() == variant.sha256


def illustrated(core, tmp_path, monkeypatch, case):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    service, db, plugins = core.library, core.storage, core.plugins
    for folder in ["epub_optimizer", "storage-usb"]:
        plugins.install(build_plugin_zip(ROOT / folder, tmp_path))
    plugins.activate()
    assert plugins.status(NAME).state == "ready", plugins.status(NAME).reason
    service.select_identity("test")
    library = configured_identity_roots(core.config, "test")["test"][0]
    library.mkdir(exist_ok=True, parents=True)
    source = library / "illustrated.epub"
    epub(source)
    raw = source.read_bytes()
    digest = sha256(raw).hexdigest()
    aid = "sha256:" + digest
    db.artifact_put(
        dict(
            artifact_id=aid,
            sha256=digest,
            size=len(raw),
            media_format="epub",
            metadata={"artifact_kind": "file"},
        )
    )
    pid = db.placement_put(
        dict(
            artifact_id=aid,
            path=str(source),
            identity_id="test",
            provider_id="local",
            source_item_id="imported",
            state="present",
            metadata={},
        )
    )
    target = tmp_path / "device"
    target.mkdir()
    ids = dict(identity_id="test", device_id="test-reader")
    db.device_local_reader_declare(**ids, label="Local", root=target, enabled=True)
    binding = db.device_binding_get("test-reader")
    fp = binding["metadata"]["usb_fingerprint"]
    db.device_usb_reader_formats_set(**ids, usb_fingerprint=fp, supported_formats=("epub",))
    if case.startswith("queue"):
        def choose_profile(value):
            db.device_usb_reader_formats_set(**ids, usb_fingerprint=fp, supported_formats=("epub",),
                                             transfer_profile=value)
        choose_profile(PROFILE)
    scope = dict(**ids, placement_id=pid, profile_plugin_id=PROFILE, enabled=True)
    assert not prepare_transfer(service, **scope).options
    plugins.set_plugin_config(NAME, {"offer_reader_optimization": True, "reader_threshold_mib": 1})
    from time import monotonic

    from cifereca.plugin_api import TransferFacts

    reader = plugins.service(NAME)
    for count in (1, 1024 * 1024 - 1, 1024 * 1024, 1024 * 1024 + 1):
        facts = TransferFacts("epub", count, PROFILE, monotonic() + 2)
        assert bool(reader.prepare_transfer(facts)) == (count > 1024 * 1024)
    for invalid in [
        replace(facts, media_format="pdf"),
        replace(facts, profile_plugin_id="missing"),
        replace(facts, size_bytes=None),
        replace(facts, size_bytes=True),
    ]:
        assert reader.prepare_transfer(invalid) is None
    cancelled = []
    if case == "queue_gtk":
        mounted_library_action(core, pid)
        rows = db.device_placements()
        assert len(rows) == 1
        assert rows[0]["artifact_id"] != aid
        assert rows[0]["desired_state"] == "keep"
        assert rows[0]["observed_state"] == "unknown"
        assert source.read_bytes() == raw and not list(target.iterdir())
        return
    review = prepare_transfer(service, **scope, cancelled=lambda: bool(cancelled))
    assert len(review.options) == 1, review
    choice = review.choose(review.options[0])
    assert choice.plugin_id == NAME
    assert db.device_placement_get("test-reader", aid) is None
    assert not list(target.iterdir())
    ref = replace(
        core.brokers["library.read"].artifact(aid, identity_id="test"),
        identity_id="test",
        placement_id=pid,
    )
    request = TransformRequest(
        ref, choice.capability_id, PROFILE, identity_id="test", placement_id=pid
    )
    execute = core.brokers["artifact.execution"]
    assert choice.reuse_artifact_id is None
    if case in ("revoked", "stale", "cancel"):
        if case == "revoked":
            plugins.set_enabled(NAME, False)
            plugins.set_enabled(NAME, True)
        elif case == "cancel":
            cancelled.append(True)
        else:
            source.write_bytes(b"changed")
        with pytest.raises(ValueError, match="stale"):
            review.submit_variant(choice)
        assert not db.artifact_variants(source_artifact_id=aid)
        assert not list(target.iterdir())
        assert db.device_placement_get("test-reader", aid) is None
        return
    if case == "queue_aba":
        choose_profile("device.profile.xteink-x3")
        choose_profile(PROFILE)
        with pytest.raises(ValueError, match="stale"):
            review.submit_variant(choice, queue=True)
        assert not db.device_placements()
        return
    task = review.submit_variant(choice, queue=case == "queue" or case in AT_WRITER)
    with pytest.raises(ValueError, match="consumed"):
        review.submit_variant(choice)
    if case in AT_WRITER:
        with pytest.raises(ValueError, match="stale"):
            task.result(timeout=30)
        assert not db.device_placements()
        assert source.read_bytes() == raw and not list(target.iterdir())
        return
    variant = task.result(timeout=30)
    assert 0 < variant.size_bytes < len(raw)
    assert source.read_bytes() == raw
    assert sha256(source.read_bytes()).hexdigest() == digest
    (vp,) = [p for p in db.placements(state="present") if p["artifact_id"] == variant.artifact_id]
    content = Path(vp["path"]).read_bytes()
    assert sha256(content).hexdigest() == variant.sha256
    assert not list(target.iterdir())
    if case == "queue":
        row = db.device_placement_get("test-reader", variant.artifact_id)
        assert row["desired_state"] == "keep"
        assert row["observed_state"] == "unknown"
        assert row["target_relative_path"]
        assert db.device_placement_get("test-reader", aid) is None
        return
    before = Path(vp["path"]).stat()
    if case == "queue_restart":
        return scope, source, raw, Path(vp["path"]), variant, (before.st_ino, before.st_mtime_ns)
    reuse = prepare_transfer(service, **scope)
    (reuse_choice,) = reuse.options
    assert reuse_choice.reuse_artifact_id == variant.artifact_id
    if case in ("tampered", "other_profile"):
        if case == "tampered":
            Path(vp["path"]).write_bytes(b"changed")
            with pytest.raises(ValueError, match="variant_unverified"):
                reuse.submit_variant(reuse_choice).result(timeout=30)
            assert Path(vp["path"]).read_bytes() == b"changed"
            invalid = prepare_transfer(service, **scope)
            assert not invalid.options
            assert invalid.failures == ((NAME, "variant_unverified"),)
        else:
            other = prepare_transfer(
                service, **dict(scope, profile_plugin_id="device.profile.xteink-x3")
            )
            assert other.options[0].reuse_artifact_id is None
            with pytest.raises(ValueError):
                other.submit_variant(reuse_choice)
        assert source.read_bytes() == raw
        assert not list(target.iterdir())
        assert db.device_placement_get("test-reader", variant.artifact_id) is None
        return
    cached = reuse.submit_variant(reuse_choice).result(timeout=30)
    assert (
        execute.admit_transform(request, transformer_plugin_id=choice.plugin_id)().sha256
        == variant.sha256
    )
    assert cached.sha256 == variant.sha256
    after = Path(vp["path"]).stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
    assert source.read_bytes() == raw
    exact = db.device_usb_send_choice(**ids, source_placement_id=vp["placement_id"])
    assert exact == (variant.artifact_id, vp["placement_id"], "epub", None)
    db.device_usb_intent_set(
        **ids,
        artifact_id=variant.artifact_id,
        desired_state="keep",
        source_placement_id=vp["placement_id"],
        expected_send_choice=exact,
    )
    rel = db.device_usb_reserve_pending_target(**ids, artifact_id=variant.artifact_id)
    assert (
        db.device_placement_get("test-reader", variant.artifact_id)["observed_state"] == "unknown"
    )
    assert db.device_placement_get("test-reader", aid) is None
    broker = ReaderUsbExecutionBrokerImpl(service)
    proof = observe_linux_usb_mount(
        identity_id="test", binding=db.device_binding_get("test-reader"), mountpoint=target
    )
    args = dict(
        **ids,
        mountpoint=target,
        mount_key=proof.scope_key()[2:],
        expected_profile_epoch=service._account_context_epoch,
    )
    assert broker.initialize_target(**args)
    assert not (target / rel).exists()
    now = int(time())
    consent = UsbCopyConsent(
        "test",
        "test-reader",
        fp,
        variant.artifact_id,
        variant.sha256,
        "epub",
        rel,
        "b" * 32,
        now,
        now + 240,
    )
    worker = broker.admit_delta(**args, confirmations=(consent,))
    result = worker()
    assert result.copied == 1
    assert (target / rel).read_bytes() == content
    assert (
        db.device_placement_get("test-reader", variant.artifact_id)["observed_state"] == "present"
    )
    assert source.read_bytes() == raw
    assert worker().status == "blocked"


def mounted_library_action(core, pid):
    from time import monotonic, sleep
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk
    from cifereca.gui.library_usb_intents import build_library_usb_intents

    Adw.init()
    window = Adw.Window()
    window.service = core.library
    errors, messages = [], []
    window._activity_result = messages.append
    window.show_error = lambda *args: errors.append(args)
    window._render_readers = lambda: None

    def until(check):
        end = monotonic() + 15
        while not check() and not errors and monotonic() < end:
            GLib.MainContext.default().iteration(False)
            sleep(0.002)
        assert not errors
        assert check()

    try:
        menu = build_library_usb_intents(window, None, Gtk=Gtk, placement_id=pid, identity_id="test")
        window.set_content(menu)
        window.present()
        until(menu.get_mapped)
        menu.popup()
        button = menu._cifereca_send_choices.get_first_child()
        until(button.get_mapped)
        button.emit("clicked")
        until(lambda: getattr(window, "_transfer_dialog", None))
        assert not core.storage.device_placements()
        window._transfer_dialog.response("variant-0")
        until(lambda: getattr(window, "_transfer_active", None) is None)
        assert len(messages) == 1
    finally:
        window.destroy()
