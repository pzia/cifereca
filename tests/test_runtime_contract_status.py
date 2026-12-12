"""Descriptive runtime observations from installed Plugin API 1.x ZIPs."""
from pathlib import Path
from zipfile import ZipFile
import json

import pytest

from tests.test_http_plain_delivery import core

NAME = "runtime.alternative"
HISTORICAL = "runtime.kobo-adept"
MODULE = """
from cifereca.plugin_api import RuntimeStatusSnapshot
class Runtime:
    calls = 0
    revoke = None

    def activate(self, context):
        return self

    def runtime_status(self, *, full=False):
        self.calls += 1
        if self.revoke:
            self.revoke()
        return RuntimeStatusSnapshot(
            available=True, compatible=True, operational=True, download_available=True,
            contract_version=8, formats=("epub",),
        )
PLUGIN = Runtime()
"""


def install(core, name=NAME, *, priority=100, capable=True, module=MODULE, legacy=False):
    manifest = Path(__file__).resolve().parents[1] / "src/plugins/runtime-kobo-adept/cifereca-plugin.json"
    doc = json.loads(manifest.read_text())
    doc["package"]["id"] = "org.test." + name
    entry = name.replace(".", "_").replace("-", "_")
    row = doc["plugins"][0]
    row.pop("runtime_acquisition_providers")
    row.update(id=name, entrypoint=entry + ":PLUGIN", priority=priority, system_requires=[],
               capabilities=["runtime.status.read"] if capable else ["runtime.drm"])
    if legacy:
        doc["package"].update(id="org.cifereca.runtime.kobo-adept", version="1.2.37")
        row.update(version="1.2.37")
    doc["plugins"] = [row]
    path = core.config.path.parent / (entry + ".zip")
    with ZipFile(path, "w") as archive:
        archive.writestr("cifereca-plugin.json", json.dumps(doc))
        archive.writestr(entry + ".py", module)
    core.plugins.install(path)
    assert core.plugins.status(name).state == "ready"
    return core.plugins.service(name)


def test_native_port_and_unbound_acquisition(core):
    runtime = install(core)
    service = core.library
    service.select_identity("test")
    assert service.kobo_adept_state()["operational"] is True
    assert service.kobo_adept_state()["kobo_formats"] == ["epub"]
    rows = {r.capability: r for r in core.brokers["status"].snapshot("test").capabilities}
    assert rows["runtime"].outcome == "reported_operational"
    assert runtime.calls == 1
    assert core.brokers["runtime.capabilities"].acquisition("kobo").available is False


@pytest.mark.parametrize("change", ["disabled", "aba", "priority", "deactivate"])
def test_cached_status_revocation(core, change):
    runtime = install(core, HISTORICAL)
    service = core.library
    assert service.kobo_adept_state()["available"] is True
    assert runtime.calls == 1
    if change == "priority":
        core.plugins.set_priority(HISTORICAL, 90)
        core.plugins.set_priority(HISTORICAL, 100)
    elif change == "deactivate":
        core.plugins.deactivate_all()
    else:
        core.plugins.set_enabled(HISTORICAL, False)
        if change == "aba":
            core.plugins.set_enabled(HISTORICAL, True)
    assert service.cached_runtime_status() is None
    if change in ("disabled", "deactivate"):
        assert not service.kobo_adept_state()["available"]


def test_revoke_during_read(core):
    runtime = install(core, HISTORICAL)
    runtime.revoke = lambda: core.plugins.set_enabled(HISTORICAL, False)
    assert not core.library.kobo_adept_state()["available"]
    assert runtime.calls == 1
    assert core.library.cached_runtime_status() is None


@pytest.mark.parametrize("case", ["missing", "incapable", "tie", "higher"])
def test_resolution(core, case):
    if case != "missing":
        old = install(core, HISTORICAL, capable=case != "incapable")
    if case in ("tie", "higher"):
        new = install(core, priority=110 if case == "higher" else 100)
    assert core.library.kobo_adept_state()["available"] is (case == "higher")
    if case != "missing":
        assert old.calls == 0
    if case == "higher":
        assert new.calls == 1


LEGACY = """
class Runtime:
    calls = 0
    required_contract = 8
    def activate(self, context):
        return self
    def available(self):
        return True
    def probe_core(self):
        self.calls += 1
        return {"contract": {"contract_version": 8, "capabilities": []},
                "capabilities": {"contract_version": 8, "software_version": "0.13.6",
                                 "capabilities": {"download": {"acsm": {"available": True}}}}}
PLUGIN = Runtime()
"""


def test_pre_port_reader(core):
    runtime = install(core, HISTORICAL, capable=False, module=LEGACY, legacy=True)
    assert core.library.kobo_adept_state()["operational"]
    assert runtime.calls == 1


def test_declared_but_missing_native_reader_never_calls_probe(core):
    runtime = install(core, module=LEGACY)
    assert not core.library.kobo_adept_state()["available"]
    assert runtime.calls == 0


def test_superseded_observation_never_repopulates_cache(core):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, release = Event(), Event()
    runtime = install(core, HISTORICAL)

    def wait():
        started.set()
        assert release.wait(5)

    runtime.revoke = wait
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(core.library.kobo_adept_state)
        try:
            assert started.wait(5)
            runtime.revoke = None
            assert core.library.kobo_adept_state(force=True)["available"]
            receipt = core.library.cached_runtime_status()
        finally:
            release.set()
        first.result(timeout=5)
    assert core.library.cached_runtime_status() == receipt
    assert runtime.calls == 2


def test_reader_exception_is_local(core):
    install(core, module=MODULE.replace("self.calls += 1", "raise RuntimeError('private')"))
    state = core.library.kobo_adept_state()
    assert state["available"] is False
    assert "private" not in repr(state)
    assert core.library.cached_runtime_status() is None


def test_attachment_aba_revokes_cache(core):
    from cifereca.plugins import PluginManager
    manager = core.plugins
    install(core)
    assert core.library.kobo_adept_state()["available"]
    other = PluginManager(headless=True, package_store=manager.packages,
                          state_store=manager.state, config_store=manager.config)
    core.library.attach_plugin_manager(other)
    core.library.attach_plugin_manager(manager)
    assert core.library.cached_runtime_status() is None


def test_unrelated_usb_install_preserves_descriptive_cache(core):
    from tests.test_usb_contract_delivery import original
    runtime = install(core)
    assert core.library.kobo_adept_state()["available"]
    original(core)
    assert core.library.kobo_adept_state()["available"]
    assert runtime.calls == 1


def test_bad_native_result_never_falls_through_to_second_reader(core):
    old = install(core, HISTORICAL)
    bad = install(core, priority=110, module=MODULE.replace("contract_version=8", "contract_version=-1"))
    assert not core.library.kobo_adept_state()["available"]
    assert old.calls == 0
    assert bad.calls == 1
    assert core.library.cached_runtime_status() is None
