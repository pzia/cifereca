"""Real ZIP contributions on APSW, with no transfer or transformation authority."""
from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from cifereca.core.library_audit_roots import configured_identity_roots
from cifereca.config import Config
from cifereca.core import CiferecaCore
from tests.test_p1_2854_usb_dry_run_coordinator import epub_bytes

PROFILE = "device.profile.test"
CAP = "reader.transfer.prepare.v1"
MODULE = """
class Contributor:
    calls = 0
    intercept = None
    def activate(self, context):
        return self
    def prepare_transfer(self, facts):
        from cifereca.plugin_api import TransferProposal
        self.calls += 1
        if self.intercept:
            return self.intercept(facts)
        return TransferProposal("optimize.epub")
    def plan(self, *args):
        raise AssertionError("no transform plan without consent")
    def transform(self, *args):
        raise AssertionError("no execution during preparation")
    def capabilities(self):
        return ()
PLUGIN = Contributor()
"""


def install(core, name, priority=50, *, requires=(), version="1.0.0", replace=False):
    profile = name == PROFILE
    module = name.replace(".", "_")
    package = "org.test." + name
    row = dict(id=name, version=version, type="device.profile" if profile else "document.transformer",
               entrypoint=module + ":PLUGIN", display_name=name, instantiation="singleton_public",
               enabled_by_default=True, priority=priority,
               requires=[dict(plugin=dep) for dep in requires],
               capabilities=["device.profile.describe"] if profile else ["artifact.plan", "artifact.transform", CAP])
    doc = {"manifest": 1, "package": dict(id=package, version=version, name=name,
           publisher="test", plugin_api=">=1.4.10,<2"), "plugins": [row]}
    path = core.config.path.parent / (module + ".zip")
    with ZipFile(path, "w") as archive:
        archive.writestr("cifereca-plugin.json", json.dumps(doc))
        archive.writestr(module + ".py", MODULE)
    core.plugins.install(path, replace=replace)
    assert core.plugins.status(name).state == "ready"
    return core.plugins.service(name)


@pytest.fixture
def core(tmp_path):
    config = Config(tmp_path / "config.json")
    config.set("library.directory", str(tmp_path / "books"))
    config.set("identities", [{"id": name, "label": name} for name in ("test", "other")])
    config.set("providers.accounts", [])
    config.save()
    with CiferecaCore.open(config_path=config.path, database_path=tmp_path / "db", builtin_ui=False) as app:
        yield app


@pytest.fixture
def scope(core, tmp_path):
    service, db = core.library, core.storage
    service.select_identity("test")
    root = configured_identity_roots(core.config, "test")["test"][0]
    root.mkdir(exist_ok=True, parents=True)
    source = root / "source.epub"
    data = epub_bytes()
    source.write_bytes(data)
    digest = sha256(data).hexdigest()
    artifact = "sha256:" + digest
    db.artifact_put(dict(artifact_id=artifact, sha256=digest, size=len(data),
                         media_format="epub", metadata={"artifact_kind": "file"}))
    db.placement_put(dict(artifact_id=artifact, path=str(source), identity_id="test",
                          provider_id="local", source_item_id="imported", state="present", metadata={}))
    placement, = db.placements(state="present")
    target = tmp_path / "device"
    target.mkdir()
    ids = dict(identity_id="test", device_id="test-reader")
    db.device_local_reader_declare(**ids, label="Local", root=target, enabled=True)
    fingerprint = db.device_binding_get("test-reader")["metadata"]["usb_fingerprint"]
    db.device_usb_reader_formats_set(**ids, usb_fingerprint=fingerprint, supported_formats=("epub",))
    install(core, PROFILE)
    yield dict(**ids, placement_id=placement["placement_id"], profile_plugin_id=PROFILE, enabled=True)
    assert db.device_placement_get("test-reader", artifact) is None
    assert not list(target.iterdir())
    assert db.placements(state="present") == [placement]


@pytest.mark.parametrize("names", [(), ("writer.one",), ("writer.two", "writer.one")])
def test_preparation(core, scope, names):
    for name in names:
        install(core, name)
    from cifereca.core.reader_transfer_preparation import prepare_transfer
    review = prepare_transfer(core.library, **scope)
    assert [option.plugin_id for option in review.options] == sorted(names)
    assert review.conflict is (len(names) > 1)
    assert review.executable is False
    assert review.failures == ()


def review(core, scope, **kwargs):
    from cifereca.core.reader_transfer_preparation import prepare_transfer
    return prepare_transfer(core.library, **(scope | kwargs))


def test_opt_in_and_profile(core, scope):
    contributor = install(core, "writer.one")
    assert not review(core, scope, enabled=False).options
    assert not review(core, scope, profile_plugin_id="missing.profile").options
    assert contributor.calls == 0
    captured = []
    contributor.intercept = lambda facts: captured.append(facts)
    assert not review(core, scope).options
    facts, = captured
    assert facts.profile_plugin_id == PROFILE
    assert facts.media_format == "epub"
    assert facts.size_bytes == len(epub_bytes())
    assert set(facts.__slots__) == {"profile_plugin_id", "size_bytes", "media_format", "deadline_monotonic"}


def test_dependency_precedes_priority(core, scope):
    install(core, "writer.base", 10)
    install(core, "writer.first", 50)
    install(core, "writer.dependent", 90, requires=("writer.base",))
    result = review(core, scope)
    assert [o.plugin_id for o in result.options] == ["writer.first", "writer.base", "writer.dependent"]
    assert result.conflict
    assert result.choose(result.options[1]).plugin_id == "writer.base"
    with pytest.raises(ValueError):
        result.choose(review(core, scope).options[1])


@pytest.mark.parametrize("change", ["disable", "aba", "priority", "profile", "replace",
                                    "rollback", "target", "source", "identity", "wrong_scope"])
def test_scoped_choice(core, scope, change):
    from pathlib import Path
    install(core, "writer.one")
    if change == "wrong_scope":
        with pytest.raises(ValueError):
            review(core, scope, identity_id="other")
        return
    result = review(core, scope)
    option, = result.options
    if change in ("disable", "aba"):
        core.plugins.set_enabled("writer.one", False)
        if change == "aba":
            core.plugins.set_enabled("writer.one", True)
    elif change == "priority":
        core.plugins.set_priority("writer.one", 100)
        core.plugins.set_priority("writer.one", 50)
    elif change == "profile":
        core.plugins.set_enabled(PROFILE, False)
        core.plugins.set_enabled(PROFILE, True)
    elif change == "replace":
        install(core, "writer.one", replace=True)
    elif change == "rollback":
        install(core, "writer.one", version="1.0.1")
        assert core.plugins.rollback("org.test.writer.one") == "1.0.0"
    elif change == "target":
        fingerprint = core.storage.device_binding_get("test-reader")["metadata"]["usb_fingerprint"]
        core.storage.device_usb_reader_formats_set(identity_id="test", device_id="test-reader",
                                                    usb_fingerprint=fingerprint, supported_formats=("pdf",))
    elif change == "identity":
        core.library.select_identity("other")
        core.library.select_identity("test")
    else:
        path = Path(core.storage.placement_get(scope["placement_id"])["path"])
        path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="stale"):
        result.choose(option)


@pytest.mark.parametrize("kind", ["cancel", "timeout", "error", "reentrant", "malformed", "revoke"])
def test_during_callback(core, scope, kind):
    import time
    first = install(core, "writer.first", 100)
    second = install(core, "writer.second")
    cancelled = []

    def step(facts):
        if kind == "timeout":
            time.sleep(max(0, facts.deadline_monotonic - time.monotonic()) + 0.01)
        if kind == "cancel":
            cancelled.append(True)
        if kind == "error":
            raise RuntimeError("private message")
        if kind == "malformed":
            return {"authority": True}
        if kind == "reentrant":
            return review(core, scope)
        if kind == "revoke":
            core.plugins.set_enabled("writer.first", False)

    first.intercept = step
    if kind in ("error", "malformed", "reentrant"):
        result = review(core, scope)
        assert [o.plugin_id for o in result.options] == ["writer.second"]
        assert result.failures == (("writer.first", "invalid_proposal" if kind == "malformed"
                                    else "contribution_failed"),)
        assert "private" not in repr(result)
    else:
        with pytest.raises(TimeoutError if kind == "timeout" else ValueError):
            review(core, scope, timeout=0.25 if kind == "timeout" else 2,
                   cancelled=lambda: bool(cancelled))
        assert not second.calls
    assert first.calls == 1


def test_cancel_before_choice(core, scope):
    install(core, "writer.one")
    cancelled = []
    result = review(core, scope, cancelled=lambda: bool(cancelled))
    cancelled.append(True)
    with pytest.raises(ValueError, match="stale"):
        result.choose(result.options[0])


def test_failure_skips_dependent(core, scope):
    install(core, "writer.base")
    dependent = install(core, "writer.dependent", requires=("writer.base",))
    core.plugins.service("writer.base").intercept = lambda facts: object()
    result = review(core, scope)
    assert not dependent.calls
    assert result.options == ()
    assert result.failures[-1] == ("writer.dependent", "dependency_failed")


def test_contract_has_installable_version():
    from packaging.version import Version
    from cifereca.plugin_api import PLUGIN_API_VERSION, TRANSFER_PREPARATION
    assert TRANSFER_PREPARATION == CAP
    assert Version("1.4.10") <= Version(PLUGIN_API_VERSION) < Version("2")
