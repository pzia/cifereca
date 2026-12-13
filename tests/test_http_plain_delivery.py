"""Physical delivery only. Exercise the installed registry and the real APSW Core."""
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from cifereca.config import Config
from cifereca.core import CiferecaCore
from cifereca.providers import ProviderConfigurationError
from cifereca.plugin_api import AttentionRequired

PDF = b"%PDF-1.4\n%%EOF"
ALT = "transport.alternative"
ORIGINAL = "transport.http"
ROOT = Path(__file__).resolve().parents[1] / "src/plugins/transport-http"
REFUSAL = (ProviderConfigurationError, AttentionRequired)

# Real singleton entrypoint with deterministic bytes and synchronization points.
MODULE = '''
class Transport:
    calls = 0
    data = b"%PDF-1.4\\n%%EOF"
    def activate(self, context):
        return self
    def deactivate(self):
        pass
    def matches(self, source):
        return True
    def fetch(self, source, destination):
        self.calls += 1
        destination.write_bytes(self.data)
        return destination
PLUGIN = Transport()
'''


def install(core, name=ALT, version="1.0.6", *, original=False, replace=False, state="ready"):
    doc = json.loads((ROOT / "cifereca-plugin.json").read_text())
    path = core.config.path.parent / f"{name}-{version}.zip"
    with ZipFile(path, "w") as archive:
        if original:
            for file in ROOT.glob("*.py"):
                archive.write(file, file.name)
        else:
            module = name.replace(".", "_") + version.replace(".", "")
            doc["package"].update(id="org.test." + name, version=version)
            item = doc["plugins"][0]
            item.update(id=name, version=version, entrypoint=module + ":PLUGIN", system_requires=[])
            if state == "degraded":
                item["requires_contracts"] = [dict(category="storage.target",
                                                   contract="cifereca.storage/1", mode="degraded")]
            if state == "blocked":
                item["requires"] = [{"plugin": "absent.plugin"}]
            if state == "partial":
                item["capabilities"].remove("transport.atomic")
            doc["plugins"] = [item]
            code = MODULE.replace("def matches", "def missing") if state == "incompatible" else MODULE
            archive.writestr(module + ".py", code)
        archive.writestr("cifereca-plugin.json", json.dumps(doc))
    core.plugins.install(path, replace=replace)
    expected = "ready" if state == "partial" else state
    assert core.plugins.status(name).state == expected, core.plugins.status(name)
    return core.plugins.service(name)


@pytest.fixture
def core(tmp_path):
    config = Config(tmp_path / "config.json")
    config.set("library.directory", str(tmp_path / "books"))
    config.set("identities", [{"id": "test", "label": "Test"}])
    config.set("providers.accounts", [])
    config.save()
    with CiferecaCore.open(config_path=config.path, database_path=tmp_path / "db", builtin_ui=False) as app:
        yield app


@pytest.fixture
def recipe(tmp_path):
    return {"source": {"type": "http", "url": "https://example.org/book",
                       "drm": "none", "handling": "http_plain"},
            "destination": str(tmp_path / "book.pdf"), "format": "pdf"}


def test_alternative_only(core, recipe):
    alt = install(core)
    result = core.library.execute_acquisition_request(recipe)
    assert Path(result["artifact"]["path"]).read_bytes() == PDF
    assert alt.calls == 1


def test_revoke_before_delivery(core, recipe):
    service = install(core, ORIGINAL)
    fetch = service.fetch

    def revoked(source, destination):
        result = fetch(source, destination)
        core.plugins.set_enabled(ORIGINAL, False)
        return result

    service.fetch = revoked
    with pytest.raises(REFUSAL):
        core.library.execute_acquisition_request(recipe)
    assert service.calls == 1
    assert not Path(recipe["destination"]).exists()


def execute(core, recipe):
    return core.library.execute_acquisition_request(recipe)


def refused(core, recipe):
    with pytest.raises(REFUSAL):
        execute(core, recipe)
    assert not Path(recipe["destination"]).exists()


@pytest.mark.parametrize("names", [(ALT, ORIGINAL), (ORIGINAL, ALT)])
def test_unique_priority_and_tie(core, recipe, names):
    first, second = [install(core, name) for name in names]
    recipe["source"]["plugin_id"] = names[1]
    refused(core, recipe)
    assert first.calls == second.calls == 0
    core.plugins.set_priority(names[0], 200)
    assert execute(core, recipe)["ok"]
    assert first.calls == 1 and second.calls == 0


@pytest.mark.parametrize("answer", [False, 1, None, "exception"])
def test_match_fail_closed(core, recipe, answer):
    a = install(core)
    b = install(core, "transport.backup")
    core.plugins.set_priority(ALT, 200)

    def matches(source):
        with pytest.raises(TypeError):
            source["protection"]["protected"] = True
        if answer == "exception":
            raise ValueError("match failed")
        return answer

    a.matches = matches
    if answer is False:
        assert execute(core, recipe)["ok"] and b.calls == 1
    elif answer == "exception":
        with pytest.raises(ValueError, match="match failed"):
            execute(core, recipe)
        assert b.calls == 0
    else:
        refused(core, recipe)
        assert b.calls == 0
    assert a.calls == 0


def test_absent_disabled_reenabled(core, recipe):
    refused(core, recipe)
    install(core)
    core.plugins.set_enabled(ALT, False)
    refused(core, recipe)
    core.plugins.set_enabled(ALT, True)
    assert execute(core, recipe)["ok"]


@pytest.mark.parametrize("phase", ["matches", "fetch"])
@pytest.mark.parametrize("change", ["disable", "aba", "priority", "config", "replace",
                                    "rollback", "remove", "attach", "deactivate"])
def test_lifecycle_during_callback(core, recipe, phase, change):
    from concurrent.futures import ThreadPoolExecutor
    from cifereca.plugins import PluginManager
    manager = core.plugins
    service = install(core)
    package = "org.test." + ALT
    previous = getattr(service, phase)
    calls = []

    def mutate():
        if change in ("disable", "aba"):
            manager.set_enabled(ALT, False)
            if change == "aba":
                manager.set_enabled(ALT, True)
        elif change == "priority":
            manager.set_priority(ALT, 101)
            manager.set_priority(ALT, None)
        elif change == "config":
            manager.set_plugin_config(ALT, {"max_download_bytes": 2048})
        elif change == "replace":
            install(core, replace=True)
        elif change == "rollback":
            install(core, version="1.0.7")
            assert manager.rollback(package) == "1.0.6"
        elif change == "remove":
            manager.remove_package(package)
        elif change == "attach":
            alternate = PluginManager(headless=True, package_store=manager.packages,
                                      state_store=manager.state, config_store=manager.config)
            core.library.attach_plugin_manager(alternate)
            core.library.attach_plugin_manager(manager)
        else:
            manager.deactivate_all()
        calls.append(change)

    def interrupted(*args):
        result = previous(*args)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(mutate).result(timeout=5)
        return result

    setattr(service, phase, interrupted)
    refused(core, recipe)
    assert calls == [change]
    assert service.calls == int(phase == "fetch")


@pytest.mark.parametrize("limit", [0, -1, 268435457, True, 1.0, "1", None, 1, len(PDF)-1,
                                   len(PDF), 268435456])
def test_size_boundary(core, recipe, limit):
    alt = install(core)
    recipe["source"]["max_bytes"] = limit
    if type(limit) is int and len(PDF) <= limit <= 268435456:
        assert execute(core, recipe)["artifact"]["size"] == len(PDF)
    else:
        refused(core, recipe)
    assert alt.calls == int(type(limit) is int and 0 < limit <= 268435456)


@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("occupied", ["free", "identical", "different", "late_same", "late_other"])
def test_no_clobber(core, recipe, overwrite, occupied):
    service = install(core)
    dest = Path(recipe["destination"])
    recipe["source"]["overwrite"] = overwrite
    initial = PDF if occupied in ("identical", "late_same") else b"other"
    witness = []

    def occupy():
        dest.write_bytes(initial)
        witness.append(dest.stat().st_ino)

    if occupied.startswith("late"):
        original = service.fetch

        def collision(source, path):
            occupy()
            return original(source, path)

        service.fetch = collision
    elif occupied != "free":
        occupy()
    if occupied in ("free", "identical"):
        assert execute(core, recipe)["ok"]
    else:
        with pytest.raises(REFUSAL):
            execute(core, recipe)
    assert service.calls == 1
    if witness:
        assert dest.read_bytes() == initial and dest.stat().st_ino == witness[0]
    assert not list(dest.parent.glob(".http-*"))


@pytest.mark.parametrize("kind", ["relative", "missing", "parent_link", "link", "traversal", "hardlink"])
def test_path_policy(core, recipe, tmp_path, monkeypatch, kind):
    service = install(core)
    monkeypatch.chdir(tmp_path)
    dest = Path("book.pdf")
    other = Path("other")
    other.write_bytes(b"other")
    if kind == "missing":
        dest = Path("absent/book.pdf")
    if kind == "parent_link":
        Path("alias").symlink_to(tmp_path)
        dest = Path("alias/book.pdf")
    if kind == "link":
        dest.symlink_to(other)
    if kind == "hardlink":
        dest.hardlink_to(other)
    if kind == "traversal":
        dest = Path("absent/../book.pdf")
    recipe["destination"] = str(dest)
    if kind == "relative":
        assert execute(core, recipe)["artifact"]["path"] == str(tmp_path / dest)
    else:
        with pytest.raises(REFUSAL):
            execute(core, recipe)
        assert service.calls == 0
    assert other.read_bytes() == b"other" and not Path("absent").exists()


@pytest.mark.parametrize("kind", ["foreign", "symlink", "invalid", "extra", "rename", "format"])
def test_result_and_cleanup(core, recipe, tmp_path, kind, caplog):
    service = install(core)
    foreign = tmp_path / "foreign"
    foreign.write_bytes(PDF)
    parent = tmp_path / "out"
    parent.mkdir()
    recipe["destination"] = str(parent / "book.pdf")

    def fetch(source, path):
        if kind == "foreign":
            return foreign
        if kind == "symlink":
            path.symlink_to(foreign)
        else:
            path.write_bytes(b"invalid" if kind == "invalid" else PDF)
        if kind == "extra":
            (path.parent / "other").write_bytes(b"retained")
        if kind == "rename":
            parent.rename(tmp_path / "old")
            parent.mkdir()
        return path

    service.fetch = fetch
    if kind == "format":
        recipe["format"] = "epub"
    if kind == "extra":
        assert execute(core, recipe)["ok"]
        assert next(parent.glob(".http-*/other")).read_bytes() == b"retained"
    else:
        refused(core, recipe)
    if kind in ("extra", "rename"):
        assert "http_staging_residue_retained" in caplog.text
        assert next(tmp_path.glob("*/.http-*/payload")).read_bytes() == PDF
    assert foreign.read_bytes() == PDF


def test_original_installed(core, recipe):
    from cifereca.http_trace import HTTPX_TRANSPORT, TraceHTTPClient
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from cifereca.plugin_api import UnsupportedOperation

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            self.wfile.write(PDF + b" " * 1024)

    transport = install(core, ORIGINAL, original=True)
    assert core.plugins.broker("httpx") is HTTPX_TRANSPORT
    assert isinstance(transport.client, TraceHTTPClient)
    alternative = install(core)
    refused(core, recipe)
    core.plugins.set_priority(ORIGINAL, 200)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            recipe["source"]["url"] = f"http://127.0.0.1:{server.server_port}/book"
            assert execute(core, recipe)["ok"]
            core.plugins.set_plugin_config(ORIGINAL, {"max_download_bytes": 1024})
            recipe["destination"] += ".second"
            with pytest.raises(UnsupportedOperation):
                execute(core, recipe)
            assert not Path(recipe["destination"]).exists()
            assert calls == ["/book", "/book"]
            assert alternative.calls == 0
            core.plugins.set_enabled(ORIGINAL, False)
            assert execute(core, recipe)["ok"] and alternative.calls == 1
            assert len(calls) == 2
        finally:
            server.shutdown()
            thread.join()


def test_no_callback_under_outer_lifecycle_lease(core, recipe):
    alt = install(core)
    with core.plugins.hold_descriptive_lifecycle():
        refused(core, recipe)
    assert alt.calls == 0


def test_revalidation_keeps_revocation_reason(core, recipe):
    service = install(core)

    def revoke(source):
        core.plugins.set_enabled(ALT, False)
        return True

    service.matches = revoke
    with pytest.raises(ProviderConfigurationError, match="http_transport_revoked"):
        execute(core, recipe)
    assert service.calls == 0


@pytest.mark.parametrize("state", ["partial", "degraded", "blocked", "incompatible"])
def test_not_admissible(core, recipe, state):
    service = install(core, state=state)
    refused(core, recipe)
    if service is not None:
        assert service.calls == 0


@pytest.mark.parametrize("failure", ["timeout", "cancel", "exception"])
def test_single_attempt(core, recipe, failure):
    from cifereca.plugin_api.errors import Cancelled
    error = {"timeout": TimeoutError, "cancel": Cancelled, "exception": ValueError}[failure]
    service = install(core)
    fallback = install(core, "transport.fallback")
    core.plugins.set_priority(ALT, 200)
    calls = []

    def fail(source, dest):
        calls.append(dest)
        dest.write_bytes(PDF)
        raise error(failure)

    service.fetch = fail
    with pytest.raises(error, match=failure):
        execute(core, recipe)
    assert len(calls) == 1 and fallback.calls == 0
    assert not calls[0].exists() and not Path(recipe["destination"]).exists()


@pytest.mark.parametrize("transition", ["priority", "attach", "refresh", "collision"])
def test_after_hash_before_commit(core, recipe, monkeypatch, transition):
    from cifereca.core import http_plain_delivery as delivery
    from cifereca.plugins import PluginManager
    manager = core.plugins
    service = install(core)
    real_digest = delivery._digest
    path = Path(recipe["destination"])
    observations = []

    def observe(*args):
        digest = real_digest(*args)
        assert not manager._lifecycle_lock._is_owned()
        assert not core.library._http_attachment_lock._is_owned()
        observations.append(digest)
        if transition == "priority":
            manager.set_priority(ALT, 101)
            manager.set_priority(ALT, None)
        elif transition == "attach":
            alternate = PluginManager(headless=True, package_store=manager.packages,
                                      state_store=manager.state, config_store=manager.config)
            core.library.attach_plugin_manager(alternate)
            core.library.attach_plugin_manager(manager)
        elif transition == "refresh":
            manager.refresh()
        else:
            path.write_bytes(PDF)
        return digest

    monkeypatch.setattr(delivery, "_digest", observe)
    if transition == "refresh":
        assert execute(core, recipe)["ok"]
    elif transition == "collision":
        with pytest.raises(ProviderConfigurationError, match="http_delivery_changed"):
            execute(core, recipe)
        assert path.read_bytes() == PDF
    else:
        refused(core, recipe)
    assert service.calls == len(observations) == 1


def test_commit_serializes_revocation_and_rejects_reentry(core, recipe, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from cifereca.core import http_plain_delivery as delivery
    install(core)
    publish = delivery.publish_artifact_file
    entered, done = Event(), Event()

    def revoke():
        entered.set()
        core.plugins.set_enabled(ALT, False)
        done.set()

    def observe(*args, **kwargs):
        assert core.plugins._lifecycle_lock._is_owned()
        assert core.library._http_attachment_lock._is_owned()
        with pytest.raises(RuntimeError, match="http_delivery_in_progress"):
            core.plugins.set_enabled(ALT, False)
        with pytest.raises(ProviderConfigurationError, match="http_delivery_in_progress"):
            core.library.attach_plugin_manager(core.plugins)
        pool.submit(revoke)
        assert entered.wait(5) and not done.is_set()
        return publish(*args, **kwargs)

    monkeypatch.setattr(delivery, "publish_artifact_file", observe)
    with ThreadPoolExecutor(1) as pool:
        assert execute(core, recipe)["ok"]
    assert done.is_set() and not core.plugins.status(ALT).enabled
    assert Path(recipe["destination"]).read_bytes() == PDF


def test_physical_handoff_does_not_authorize_ledger_mutation(core, recipe, tmp_path):
    import hashlib

    def snapshot():
        with core.storage._lock, core.storage._connect() as db:
            return {table: list(db.execute(f"SELECT * FROM {table}"))
                    for table in ("artifacts", "placements", "acquisition_ledger",
                                  "source_references", "origin_links", "entitlements")}

    install(core)
    before = snapshot()
    artifact = execute(core, recipe)["artifact"]
    assert artifact["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert snapshot() == before
    recipe["destination"] = str(tmp_path / "forbidden.pdf")
    recipe["source"]["drm"] = "adobe"
    refused(core, recipe)
    assert snapshot() == before


@pytest.mark.parametrize("size", [268435456, 268435457])
def test_actual_ceiling_even_if_service_ignores_limit(core, recipe, size):
    service = install(core)

    def sparse(source, target):
        assert source["max_bytes"] == 268435456
        with target.open("wb") as stream:
            stream.write(PDF)
            stream.truncate(size)
        return target

    service.fetch = sparse
    if size == 268435456:
        assert execute(core, recipe)["artifact"]["size"] == size
    else:
        refused(core, recipe)


def test_parent_removed_preserves_staging_and_primary_refusal(core, recipe, tmp_path, caplog):
    service = install(core)
    parent = tmp_path / "out"
    parent.mkdir()
    recipe["destination"] = str(parent / "book.pdf")

    def move(source, target):
        target.write_bytes(PDF)
        parent.rename(tmp_path / "old")
        return target

    service.fetch = move
    with pytest.raises(ProviderConfigurationError, match="http_stage_changed"):
        execute(core, recipe)
    assert not parent.exists()
    assert next((tmp_path / "old").glob(".http-*/payload")).read_bytes() == PDF
    assert "http_staging_residue_retained" in caplog.text


def test_protected_epub_rejected_even_when_transport_accepts(core, recipe):
    service = install(core)
    recipe["format"] = "epub"

    def protected(source, target):
        with ZipFile(target, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("META-INF/container.xml", "<container/>")
            archive.writestr("META-INF/encryption.xml", '<aes xmlns="http://www.w3.org/2001/04/xmlenc#"/>')
        return target

    service.fetch = protected
    with pytest.raises(AttentionRequired) as exc:
        execute(core, recipe)
    assert exc.value.code == "http_artifact_protected"
    assert not Path(recipe["destination"]).exists()


@pytest.mark.parametrize("occupied", [False, True])
def test_destination_changed_during_match_prevents_fetch(core, recipe, occupied):
    service = install(core)
    path = Path(recipe["destination"])
    if occupied:
        path.write_bytes(PDF)

    def collision(source):
        if occupied:
            path.unlink()
        else:
            path.write_bytes(PDF)
        return True

    service.matches = collision
    with pytest.raises(ProviderConfigurationError, match="http_delivery_changed"):
        execute(core, recipe)
    assert service.calls == 0
    assert path.exists() is not occupied
    if not occupied:
        assert path.read_bytes() == PDF


@pytest.mark.parametrize("phase", ["inspection", "hash", "published"])
def test_cleanup_preserves_replaced_payload(core, recipe, tmp_path, monkeypatch, caplog, phase):
    from cifereca.core import http_plain_delivery as delivery

    install(core)
    path = Path(recipe["destination"])
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b"belongs to another operation")
    inode = foreign.stat().st_ino
    function = {"inspection": "inspect_artifact", "hash": "_digest",
                "published": "publish_artifact_file"}[phase]
    original = getattr(delivery, function)

    def replace_payload(*args, **kwargs):
        result = original(*args, **kwargs)
        foreign.replace(next(tmp_path.glob(".http-*/payload")))
        return result

    monkeypatch.setattr(delivery, function, replace_payload)
    if phase == "published":
        assert execute(core, recipe)["ok"]
        assert path.read_bytes() == PDF
    else:
        refused(core, recipe)
    retained = list(tmp_path.glob(".http-*/payload"))
    assert len(retained) == 1
    assert retained[0].stat().st_ino == inode
    assert retained[0].read_bytes() == b"belongs to another operation"
    assert "http_staging_residue_retained" in caplog.text


def test_destination_removed_during_fetch_is_localized(core, recipe):
    service = install(core)
    path = Path(recipe["destination"])
    path.write_bytes(PDF)
    fetch = service.fetch

    def remove(source, destination):
        path.unlink()
        return fetch(source, destination)

    service.fetch = remove
    with pytest.raises(ProviderConfigurationError, match="http_delivery_changed"):
        execute(core, recipe)
    assert service.calls == 1
    assert not path.exists()


def test_cleanup_after_failed_pin_retains_foreign_inode(core, recipe, tmp_path, monkeypatch):
    from cifereca.core import http_plain_delivery as delivery

    install(core)
    other = tmp_path / "replacement"
    other.write_bytes(b"foreign")
    pin = delivery._pin

    def replace_before_open(*args):
        other.replace(next(tmp_path.glob(".http-*/payload")))
        return pin(*args)

    monkeypatch.setattr(delivery, "_pin", replace_before_open)
    with pytest.raises(ProviderConfigurationError, match="http_file_changed"):
        execute(core, recipe)
    assert not Path(recipe["destination"]).exists()
    assert [p.read_bytes() for p in tmp_path.glob(".http-*/payload")] == [b"foreign"]


def test_directory_rechecked_after_ancestor_becomes_alias_of_same_inode(tmp_path):
    import os
    from cifereca.core.http_plain_delivery import _same_dir

    ancestor = tmp_path / "out"
    parent = ancestor / "nested"
    parent.mkdir(parents=True)
    fd = os.open(parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        assert _same_dir(parent, fd)
        moved = ancestor.rename(tmp_path / "moved")
        ancestor.symlink_to(moved, target_is_directory=True)
        assert os.path.samestat(parent.lstat(), os.fstat(fd))
        assert not _same_dir(parent, fd)
        assert _same_dir(moved / "nested", fd)
    finally:
        os.close(fd)


def test_installed_transport_loses_staging_ancestor(core, recipe, tmp_path, caplog):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    install(core, ORIGINAL, original=True)
    ancestor = tmp_path / "input"
    parent = ancestor / "books"
    parent.mkdir(parents=True)
    (parent / "keep").write_bytes(b"retained")
    moved = tmp_path / "moved"
    recipe["destination"] = str(parent / "book.pdf")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            ancestor.rename(moved)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            self.wfile.write(PDF)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            recipe["source"]["url"] = f"http://127.0.0.1:{server.server_port}/book"
            with pytest.raises(ProviderConfigurationError, match="^http_stage_changed$"):
                execute(core, recipe)
        finally:
            server.shutdown()
            thread.join()
    assert requests == ["/book"]
    assert not ancestor.exists() and not (moved / "books/book.pdf").exists()
    assert (moved / "books/keep").read_bytes() == b"retained"
    assert "http_staging_residue_retained" in caplog.text
    assert not core.storage.placements() and not core.storage.acquisitions()


@pytest.mark.parametrize("move", [False, True])
def test_unrelated_missing_file_preserves_transport_error(core, recipe, tmp_path, move):
    service = install(core)
    parent = tmp_path / "out"
    parent.mkdir()
    recipe["destination"] = str(parent / "book.pdf")
    missing = tmp_path / "missing"

    def fetch(source, path):
        if move:
            parent.rename(tmp_path / "moved")
        return missing.read_bytes()

    service.fetch = fetch
    with pytest.raises(FileNotFoundError) as failure:
        execute(core, recipe)
    assert failure.value.filename == str(missing)


def test_missing_transport_file_inside_current_stage(core, recipe):
    service = install(core)

    def fetch(source, path):
        return path.read_bytes()

    service.fetch = fetch
    with pytest.raises(FileNotFoundError) as failure:
        execute(core, recipe)
    assert Path(failure.value.filename).name == "payload"
    assert not Path(recipe["destination"]).exists()
