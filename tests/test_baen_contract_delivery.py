"""Baen installed with the public transport contract only."""
import io
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

import httpx
import pytest

from cifereca.models import SearchResult
from cifereca.plugin_api import ProviderError
from cifereca.providers import ProviderConfigurationError
from scripts.plugin_packaging import build_plugin_zip

from tests.test_http_plain_delivery import ALT, ORIGINAL, core, install

BAEN = "provider.baen"
ROOT = Path(__file__).resolve().parents[1] / "src/plugins/baen"


def install_baen(core):
    path = build_plugin_zip(ROOT, core.config.path.parent)
    core.plugins.install(path)
    core.plugins.set_enabled(BAEN, True)
    core.plugins.activate()
    core.library.attach_plugin_manager(core.plugins)


def test_installed_with_alternative_only(core):
    install(core)
    install_baen(core)
    assert core.plugins.service(ORIGINAL) is None
    assert core.plugins.status(BAEN).state == "ready", core.plugins.status(BAEN).reason
    assert core.plugins.service(BAEN) is not None


DETAIL = "/allbooks/synthetic"
DOWNLOAD = "/downloads/synthetic.epub"
PRODUCT = "https://www.baen.com" + DETAIL


def item(key="__public__"):
    return SearchResult("test-id", "record", "catalog", "digital", "Synthetic", None,
                        None, "epub", None, None, None, None, PRODUCT, "catalog",
                        source_provider="baen", source_credential=key, content_type="ebook",
                        source_collection="public_catalog")


def test_public_session(core):
    install(core)
    install_baen(core)
    core.library.connect_configured()
    session = core.library._session_for_source("baen", "__public__")
    assert session.connected and not session.accounts
    with pytest.raises(ProviderConfigurationError, match="provider_connection_identity_unproven"):
        core.library.obtain_search_item(item())
    assert not core.storage.artifacts()


def epub():
    out = io.BytesIO()
    with ZipFile(out, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml",
                         '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        archive.writestr("book.opf", '<package><metadata><title>Synthetic</title></metadata></package>')
    return out.getvalue()


@pytest.fixture
def origin():
    # HTTPX request hooks route only the two expected synthetic URLs to a
    # loopback listener. No external traffic or replacement client/response.
    requests = []
    data = {DETAIL: b'<a href="/downloads/synthetic.epub">Download EPUB</a>', DOWNLOAD: epub()}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers))
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if self.path == DETAIL else "application/epub+zip")
            self.end_headers()
            self.wfile.write(data[self.path])

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        def route(request):
            assert request.method == "GET"
            assert request.url.path in data
            assert str(request.url) == "https://www.baen.com" + request.url.path
            request.url = httpx.URL(f"http://127.0.0.1:{server.server_port}" + request.url.path)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        worker.start()
        try:
            yield route, requests, data
        finally:
            server.shutdown()
            worker.join()


STREAM = """
import os
import tempfile
from pathlib import Path

class Streaming:
    def activate(self, context):
        self.client = context.broker("httpx").client(producer=context.plugin_id, trust_env=False)
        self.seen = []
        return self

    def deactivate(self):
        self.client.close()

    def matches(self, source):
        return source["url"].startswith("https://www.baen.com/downloads/")

    def fetch(self, source, destination):
        self.seen.append(source)
        with tempfile.TemporaryDirectory(dir=destination.parent) as stage:
            path = Path(stage) / "download"
            with self.client.stream("GET", source["url"], headers=source["headers"]) as response:
                response.raise_for_status()
                if response.headers["Content-Type"] not in source["allowed_content_types"]:
                    raise ValueError("type")
                with path.open("xb") as out:
                    for part in response.iter_bytes():
                        if out.tell() + len(part) > source["max_bytes"]:
                            raise ValueError("size")
                        out.write(part)
            os.link(path, destination)
        return destination

PLUGIN = Streaming()
"""


def streaming(core, version="1.0.6"):
    manifest = json.loads((ROOT.parent / "transport-http/cifereca-plugin.json").read_text())
    manifest["package"].update(id="org.test." + ALT, version=version)
    manifest["plugins"][0].update(id=ALT, entrypoint="stream_6777:PLUGIN", version=version)
    path = core.config.path.parent / f"stream-{version}.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("cifereca-plugin.json", json.dumps(manifest))
        archive.writestr("stream_6777.py", STREAM)
    core.plugins.install(path)
    return core.plugins.service(ALT)


def configured(core, origin, original):
    core.config.set("providers.accounts", [dict(provider="baen", id="legacy", identity_id="test",
                                               anonymous=True, enabled=True, credentials={}, options={})])
    core.config.save()
    transport = install(core, ORIGINAL, original=True) if original else streaming(core)
    install_baen(core)
    core.library.connect_configured()
    session = core.library._session_for_source("baen", "legacy")
    assert session.connected and not session.accounts
    assert core.library.identity_for_connection("baen", "legacy").identity_id == "test"
    session.client.event_hooks["request"].append(origin[0])
    transport.client.event_hooks["request"].append(origin[0])
    return session, transport


@pytest.mark.parametrize("original", [False, True])
def test_installed_download(core, origin, original):
    session, transport = configured(core, origin, original)
    result = core.library.obtain_search_item(item("legacy"))
    assert result.path.read_bytes() == origin[2][DOWNLOAD]
    assert result.identity_id == "test" and result.artifact_id
    assert [r[0] for r in origin[1]] == [DETAIL, DOWNLOAD]
    assert origin[1][-1][1]["Referer"] == PRODUCT
    assert "application/epub+zip" in origin[1][-1][1]["Accept"]
    if not original:
        assert len(transport.seen) == 1
        source = transport.seen[0]
        assert source["max_bytes"] == 100 * 1024**2
        assert source["redirect_policy"] == "same_origin"
        assert source["overwrite"] is False
        assert "protection" not in source
    placement = core.storage.placement_for_path(result.path)
    assert placement["artifact_id"] == result.artifact_id
    assert placement["provider_id"] == "baen"
    assert core.storage.acquisitions(provider_id="baen") == []
    assert not core.storage.entitlements()
    with core.storage._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM origin_links").fetchone()[0] == 0
    assert dict(action_type="acquisition", outcome="success", count=1) in (
        core.storage.action_event_counts(identity_id="test", since=0))
    inode = result.path.stat().st_ino
    repeated = core.library.obtain_search_item(item("legacy"))
    assert repeated.artifact_id == result.artifact_id
    assert repeated.path.stat().st_ino == inode
    assert len(core.storage.placements()) == len(core.storage.artifacts()) == 1


@pytest.mark.parametrize("change", ["priority", "aba", "rollback", "source"])
@pytest.mark.parametrize("phase", [DETAIL, DOWNLOAD])
def test_revocation(core, origin, phase, change):
    from cifereca.core.source_context import revoke_source_context
    session, transport = configured(core, origin, False)
    events = []

    def transition(response):
        if change == "priority":
            core.plugins.set_priority(ALT, 125)
            core.plugins.set_priority(ALT, None)
        elif change == "aba":
            core.plugins.set_enabled(ALT, False)
            core.plugins.set_enabled(ALT, True)
        elif change == "rollback":
            streaming(core, "1.0.7")
            assert core.plugins.rollback("org.test." + ALT) == "1.0.6"
        else:
            revoke_source_context(core.library)
        events.append(change)

    client = session.client if phase == DETAIL else transport.client
    client.event_hooks["response"].append(transition)
    with pytest.raises((ProviderConfigurationError, ProviderError)):
        core.library.obtain_search_item(item("legacy"))
    assert events == [change]
    assert [r[0] for r in origin[1]] == ([DETAIL] if phase == DETAIL else [DETAIL, DOWNLOAD])
    assert not list((core.config.path.parent / "books").rglob("*.epub"))
    assert not core.storage.placements() and not core.storage.artifacts()


@pytest.mark.parametrize("state", ["absent", "partial", "disabled", "blocked"])
def test_missing_transport(core, state):
    if state == "disabled":
        install(core)
        core.plugins.set_enabled(ALT, False)
    elif state != "absent":
        install(core, state=state)
    install_baen(core)
    assert core.plugins.status(BAEN).state == "blocked"
    assert core.plugins.service(BAEN) is None
    assert not core.storage.artifacts()


def test_stale_activation(core, origin):
    session, transport = configured(core, origin, False)
    core.plugins.set_enabled(BAEN, False)
    core.plugins.set_enabled(BAEN, True)
    core.plugins.activate()
    assert core.plugins.status(BAEN).state == "ready"
    with pytest.raises(ProviderConfigurationError, match="http_provider_revoked"):
        session.download_direct(item("legacy"), core.config.path.parent)
    assert not origin[1]


@pytest.mark.parametrize("case", ["collision", "wrong_format", "foreign", "too_big", "ambiguous"])
def test_refusal(core, origin, case):
    if case == "ambiguous":
        install(core, "transport.other")
    session, transport = configured(core, origin, False)
    requests, data = origin[1:]
    if case == "foreign":
        data[DETAIL] = b'<a href="https://example.invalid/other.epub">Download EPUB</a>'
    elif case == "too_big":
        session.maximum = len(data[DOWNLOAD]) - 1
    elif case == "wrong_format":
        data[DOWNLOAD] = b"%PDF-1.4\n%%EOF"
    elif case == "collision":
        first = core.library.obtain_search_item(item("legacy"))
        old = first.path.stat().st_ino
        data[DOWNLOAD] += b"other"
        requests.clear()
    with pytest.raises(ProviderError):
        core.library.obtain_search_item(item("legacy"))
    assert [r[0] for r in requests] == (
        [DETAIL] if case in ("foreign", "ambiguous") else [DETAIL, DOWNLOAD])
    assert not core.storage.entitlements()
    if case == "collision":
        assert first.path.stat().st_ino == old
        assert first.path.read_bytes() == data[DOWNLOAD][:-5]
        assert len(core.storage.placements()) == len(core.storage.artifacts()) == 1
    else:
        assert not core.storage.placements() and not core.storage.artifacts()
        assert not list((core.config.path.parent / "books").rglob("*.epub"))


def test_offer_one_use_and_directory(core, origin, tmp_path):
    session, transport = configured(core, origin, False)
    fetch = session.prepare_download(tmp_path)
    with pytest.raises(ProviderConfigurationError, match="http_destination_invalid"):
        fetch({}, tmp_path / "outside" / "book.epub")
    with pytest.raises(ProviderConfigurationError, match="http_offer_consumed"):
        fetch({}, tmp_path / "book.epub")
    assert not origin[1] and not transport.seen


def test_busy_source_does_not_wait(core, origin, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    session, transport = configured(core, origin, False)
    with ThreadPoolExecutor(max_workers=1) as pool, core.library._source_context_lock:
        future = pool.submit(session.download_direct, item("legacy"), tmp_path)
        with pytest.raises(ProviderConfigurationError, match="http_source_busy"):
            future.result(timeout=3)
    assert not origin[1] and not transport.seen


@pytest.mark.parametrize("original", [False, True])
def test_conflict_classification(core, origin, original):
    configured(core, origin, original)
    result = core.library.obtain_search_item(item("legacy"))
    previous = result.path.read_bytes()
    origin[2][DOWNLOAD] += b"revised"
    with pytest.raises(ProviderError, match="^Baen : download_destination_conflict$"):
        core.library.obtain_search_item(item("legacy"))
    assert result.path.read_bytes() == previous
    assert len(core.storage.placements()) == 1
