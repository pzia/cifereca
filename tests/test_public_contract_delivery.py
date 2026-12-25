"""Public ebook consumers with installed ZIPs and HTTPX over loopback."""
from contextlib import closing, contextmanager
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

import httpx
import pytest

from cifereca.plugin_api import PluginApiError, ProviderError
from scripts.plugin_packaging import build_plugin_zip
from tests.test_baen_contract_delivery import STREAM, epub, item
from tests.test_http_plain_delivery import ALT, ORIGINAL, core, install

ROOT = Path(__file__).resolve().parents[1] / "src/plugins"
URLS = {
    "gutenberg": "https://www.gutenberg.org/ebooks/1.epub",
    "gallica": "https://gallica.bnf.fr/ark:/12148/synthetic",
    "ebooksgratuits": "https://www.ebooksgratuits.com/downloads/book.epub",
}
ORIGIN = "transport.http.same_origin"


def alternative(core, *, restricted=True, name=ALT, attested=True):
    doc = json.loads((ROOT / "transport-http/cifereca-plugin.json").read_text())
    doc["package"].update(id="org.test." + name)
    descriptor = doc["plugins"][0]
    module = name.replace(".", "_")
    descriptor.update(id=name, entrypoint=module + ":PLUGIN")
    caps = descriptor["capabilities"]
    if ORIGIN in caps:
        caps.remove(ORIGIN)
    if restricted:
        caps.append(ORIGIN)
    if not attested and "transport.http.attested_https" in caps:
        caps.remove("transport.http.attested_https")
    extra = f"""
class PublicStream(Streaming):
    def matches(self, source):
        return source["url"] in {tuple(URLS.values())!r}

PLUGIN = PublicStream()
"""
    path = core.config.path.parent / f"{module}.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("cifereca-plugin.json", json.dumps(doc))
        archive.writestr(module + ".py", STREAM + extra)
    core.plugins.install(path)
    return core.plugins.service(name)


def enable(core, provider):
    pid = "provider." + provider
    folder = ROOT / (provider if provider == "ebooksgratuits" else "provider-" + provider)
    core.plugins.install(build_plugin_zip(folder, core.config.path.parent))
    if provider in {"gutenberg", "internet-archive"}:
        core.plugins.set_plugin_config(pid, {"contact": "test@example.invalid"})
    core.plugins.set_enabled(pid, True)
    core.plugins.activate()
    core.library.attach_plugin_manager(core.plugins)
    return core.plugins.status(pid)


@pytest.mark.parametrize("provider", URLS)
def test_alternate_package(core, provider):
    alternative(core)
    status = enable(core, provider)
    assert status.state == "ready", status.reason
    assert core.plugins.service(ORIGINAL) is None


def test_redirect_policy_required(core):
    alternative(core, restricted=False)
    assert enable(core, "ebooksgratuits").state == "blocked"


def session_for(core, provider):
    status = enable(core, provider)
    assert status.state == "ready", status.reason
    return core.plugins.service(status.descriptor.id).create_session(
        credential_id="__public__", label="", credentials={}, options={},
        config=core.config, storage=core.storage, diagnostics=core.diagnostics,
    )


@contextmanager
def local_origin(transport, row, content, *, outcome=None, mime="application/epub+zip"):
    """Keep the request's original URL check and use a real loopback socket."""
    calls = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers))
            self.send_response(500 if len(calls) == 2 and outcome == "error" else 200)
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(content if len(calls) == 1 else content + b"revised")

    with HTTPServer(("127.0.0.1", 0), Server) as server:
        def route(request):
            assert request.method == "GET" and str(request.url) == row.download_url
            request.url = httpx.URL(f"http://127.0.0.1:{server.server_port}/book")

        transport.client.event_hooks["request"].append(route)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .03})
        worker.start()
        try:
            yield calls
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("provider", URLS)
@pytest.mark.parametrize("original", [True, False])
@pytest.mark.parametrize("outcome", ["error", "different"])
def test_preserve_file(core, tmp_path, provider, original, outcome):
    transport = install(core, ORIGINAL, original=True) if original else alternative(core)
    session = session_for(core, provider)
    row = item()
    row.source_provider = provider
    row.download_url = URLS[provider]
    row.friendly_url = None
    dest = tmp_path / "target"
    dest.mkdir()
    content = epub()
    with closing(session), local_origin(transport, row, content, outcome=outcome) as calls:
        path, _ = session.download_direct(row, dest)
        assert path.read_bytes() == content
        witness = path.with_name(path.stem + "_1" + path.suffix) if provider == "gallica" else path
        if provider == "gallica":
            # Claim the serial selected by Gallica after its existence check.
            transport.client.event_hooks["request"].append(lambda request: witness.write_bytes(content))
        with pytest.raises(ProviderError):
            session.download_direct(row, dest)
        assert [path for path, _ in calls] == ["/book", "/book"]
        assert witness.read_bytes() == content
        assert path.read_bytes() == content
        assert set(dest.iterdir()) == {path, witness}
        assert not core.storage.entitlements() and not core.storage.artifacts()


def test_selection_filters_policy_even_with_higher_priority(core, tmp_path):
    weaker = alternative(core, restricted=False, name="transport.weaker")
    delivery = alternative(core)
    core.plugins.set_priority("transport.weaker", 500)
    session = session_for(core, "ebooksgratuits")
    row = item()
    row.source_provider = "ebooksgratuits"
    row.download_url = URLS[row.source_provider]
    row.friendly_url = None

    def stop(request):
        raise httpx.ReadTimeout("stop before external HTTP")

    for service in (weaker, delivery):
        service.client.event_hooks["request"].append(stop)
    try:
        with pytest.raises(ProviderError):
            session.download_direct(row, tmp_path)
        assert not weaker.seen
        assert len(delivery.seen) == 1
        assert delivery.seen[0]["redirect_policy"] == "same_origin"
    finally:
        session.close()


def test_gallica_pdf(core, tmp_path):
    transport = alternative(core)
    session = session_for(core, "gallica")
    row = item()
    row.source_provider = "gallica"
    row.download_url = URLS["gallica"]
    row.format = "PDF"
    row.friendly_url = None
    content = b"%PDF-1.4\n%%EOF"

    with closing(session), local_origin(transport, row, content, mime="application/pdf"):
        path, _ = session.download_direct(row, tmp_path)
        assert path.suffix == ".pdf" and path.read_bytes() == content
        assert transport.seen[0]["expected_format"] == "pdf"


def test_contact_remains_mandatory(core):
    alternative(core)
    core.plugins.install(build_plugin_zip(ROOT / "provider-gutenberg", core.config.path.parent))
    core.plugins.set_enabled("provider.gutenberg", True)
    core.plugins.activate()
    assert core.plugins.status("provider.gutenberg").state == "blocked"
    assert core.plugins.service("provider.gutenberg") is None


def test_internet_archive_requires_attested_transport(core):
    alternative(core, attested=False)
    assert enable(core, "internet-archive").state == "blocked"
    assert core.plugins.service("provider.internet-archive") is None


@pytest.mark.parametrize("provider", URLS)
def test_cancel_before_stream(core, tmp_path, provider):
    from cifereca.plugin_api import Cancelled

    transport = alternative(core)
    session = session_for(core, provider)
    row = item()
    row.source_provider = provider
    row.download_url = URLS[provider]
    row.friendly_url = None
    marker = Cancelled("cancel")

    def cancel(request):
        raise marker

    transport.client.event_hooks["request"].append(cancel)
    dest = tmp_path / "out"
    try:
        with pytest.raises(Cancelled) as caught:
            session.download_direct(row, dest)
        assert caught.value is marker
        assert len(transport.seen) == 1
        assert not list(dest.iterdir())
    finally:
        session.close()


@pytest.mark.parametrize("provider", URLS)
@pytest.mark.parametrize("original", [False, True])
def test_configured_acquisition(core, provider, original):
    core.config.set("providers.accounts", [dict(provider=provider, id="legacy", identity_id="test",
                                               anonymous=True, enabled=True, credentials={}, options={})])
    core.config.save()
    transport = install(core, ORIGINAL, original=True) if original else alternative(core)
    assert enable(core, provider).state == "ready"
    core.library.connect_configured()
    session = core.library._session_for_source(provider, "legacy")
    assert session.connected and not session.accounts
    row = item("legacy")
    row.source_provider = provider
    row.download_url = URLS[provider]
    row.friendly_url = None
    content = epub()
    with local_origin(transport, row, content) as calls:
        result = core.library.obtain_search_item(row)
        assert result.path.read_bytes() == content
        assert result.identity_id == "test" and result.artifact_id
        placement = core.storage.placement_for_path(result.path)
        assert placement["artifact_id"] == result.artifact_id
        assert placement["provider_id"] == provider
        assert len(calls) == 1
        if provider == "gutenberg":
            assert "test@example.invalid" in calls[0][1]["User-Agent"]
        assert not core.storage.entitlements()
        assert not core.storage.acquisitions(provider_id=provider)
        with core.storage._connect() as db:
            assert db.execute("SELECT COUNT(*) FROM origin_links").fetchone()[0] == 0
        assert dict(action_type="acquisition", outcome="success", count=1) in (
            core.storage.action_event_counts(identity_id="test", since=0))


@pytest.mark.parametrize("provider", URLS)
def test_retired_transport_during_request(core, tmp_path, provider):
    transport = alternative(core)
    session = session_for(core, provider)
    row = item()
    row.source_provider = provider
    row.download_url = URLS[provider]
    row.friendly_url = None
    content = epub()

    def revoke(response):
        # Leave the same effective priority at the end of the callback.
        core.plugins.set_priority(ALT, 234)
        core.plugins.set_priority(ALT, None)

    transport.client.event_hooks["response"].append(revoke)
    dest = tmp_path / "out"
    with closing(session), local_origin(transport, row, content) as calls:
        with pytest.raises(ProviderError):
            session.download_direct(row, dest)
        assert [path for path, _ in calls] == ["/book"] and len(transport.seen) == 1
        assert not list(dest.iterdir())
        assert not core.storage.placements() and not core.storage.artifacts()


@pytest.mark.parametrize("outcome", [
    "ok", "size", "sha1", "md5", "redirect", "revoke", "collision", "pdf_unknown",
    "pdf_clear", "pdf_encrypted", "pdf_unavailable", "pdf_revoked",
])
def test_attested_public_broker_uses_selected_transport_and_verifies_before_publication(
    core, tmp_path, monkeypatch, outcome,
):
    from hashlib import sha1, md5
    from cifereca.plugin_api import HTTPX_TRANSPORT
    from cifereca.providers import ProviderConfigurationError

    install(core, ORIGINAL, original=True)
    session = session_for(core, "gutenberg")
    pdf_case = outcome.startswith("pdf_")
    content = epub()
    if outcome == "pdf_unknown":
        content = b"%PDF-1.4\n%%EOF"
    elif pdf_case:
        pymupdf = pytest.importorskip("pymupdf")
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((36, 36), "Readable fixture")
            options = (dict(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                            owner_pw="fixture-owner", user_pw="fixture-user")
                       if outcome == "pdf_encrypted" else {})
            content = pdf.tobytes(**options)
    suffix = "pdf" if pdf_case else "epub"
    first, final = "https://books.example/get", f"https://cdn.example/book.{suffix}"
    source = {
        "url": first, "redirect_policy": "attested_https",
        "allowed_urls": [first, final], "expected_size": len(content),
        "expected_sha1": sha1(content, usedforsecurity=False).hexdigest(),
        "expected_md5": md5(content, usedforsecurity=False).hexdigest(),
        "max_bytes": len(content) + 1, "expected_format": suffix, "overwrite": False,
        "headers": {"Accept": "application/pdf" if pdf_case else "application/epub+zip"},
    }
    destination = tmp_path / f"selected.{suffix}"
    if outcome == "size":
        source["expected_size"] += 1
    elif outcome == "sha1":
        source["expected_sha1"] = "0" * 40
    elif outcome == "md5":
        source["expected_md5"] = "0" * 32
    elif outcome == "collision":
        destination.write_bytes(b"existing")
    seen = []
    reader_calls = []
    if outcome in ("pdf_unavailable", "pdf_revoked"):
        from cifereca.core import derived_variant_pdf_reader as reader
        from cifereca.core import http_plain_delivery as plain_delivery
        if outcome == "pdf_unavailable":
            monkeypatch.setattr(reader.sys, "executable", str(tmp_path / "missing-python"))
        else:
            real_reader = plain_delivery.pdf_reader_observed

            def revoke_during_reader(fd, size, *, still_current, deadline=None):
                def current():
                    reader_calls.append(True)
                    return still_current() and len(reader_calls) <= 2
                return real_reader(fd, size, still_current=current, deadline=deadline)

            monkeypatch.setattr(plain_delivery, "pdf_reader_observed", revoke_during_reader)

    def handler(request):
        seen.append(str(request.url))
        assert request.headers["accept-encoding"] == "identity"
        if str(request.url) == first:
            if outcome == "revoke":
                core.plugins.set_enabled(ORIGINAL, False)
            return httpx.Response(302, headers={
                "location": "https://cdn.example/other.epub" if outcome == "redirect" else final,
            })
        mime = "application/pdf" if pdf_case else "application/epub+zip"
        return httpx.Response(200, content=content, headers={"content-type": mime})

    monkeypatch.setattr(HTTPX_TRANSPORT, "public_client", lambda **kw: httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False))
    with closing(session):
        fetch = session.prepare_download(tmp_path)
        if outcome in ("ok", "pdf_clear"):
            assert fetch(source, destination) == destination
            assert destination.read_bytes() == content
        else:
            from cifereca.plugin_api import Conflict, AttentionRequired
            with pytest.raises((ValueError, ProviderConfigurationError, Conflict, AttentionRequired)):
                fetch(source, destination)
            if outcome == "collision":
                assert destination.read_bytes() == b"existing"
            else:
                assert not destination.exists()
        if outcome == "pdf_revoked":
            assert len(reader_calls) >= 3
        assert seen == ([first] if outcome in ("redirect", "revoke") else [first, final])
        assert not list(tmp_path.glob(".http-*"))
        assert not core.storage.entitlements() and not core.storage.artifacts()


def _internet_archive_epub(title):
    import io
    out = io.BytesIO()
    with ZipFile(out, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml",
                         '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        archive.writestr("book.opf", f'<package><metadata><title>{title}</title></metadata></package>')
    return out.getvalue()


def _internet_archive_content(fmt, *, encrypted=False):
    if fmt == "epub":
        return epub()
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((36, 36), "Internet Archive synthetic fixture")
        options = (dict(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                        owner_pw="fixture-owner", user_pw="fixture-user")
                   if encrypted else {})
        return pdf.tobytes(**options)


def _internet_archive_file(name, fmt, content):
    from hashlib import md5, sha1
    return {
        "name": name,
        "format": "EPUB" if fmt == "epub" else "Text PDF",
        "source": "derivative",
        "size": str(len(content)),
        "sha1": sha1(content, usedforsecurity=False).hexdigest(),
        "md5": md5(content, usedforsecurity=False).hexdigest(),
    }


def _internet_archive_payload(fmt, content):
    other = "pdf" if fmt == "epub" else "epub"
    other_content = _internet_archive_content(other)
    return {
        "metadata": {
            "identifier": "sample-book",
            "title": "Synthetic Internet Archive book",
            "mediatype": "texts",
            "collection": ["internetarchivebooks"],
            "language": ["eng"],
            "licenseurl": "https://creativecommons.org/publicdomain/zero/1.0/",
        },
        "files": [
            _internet_archive_file(f"selected.{fmt}", fmt, content),
            _internet_archive_file(f"alternative.{other}", other, other_content),
        ],
        "d1": "ia903205.us.archive.org",
        "d2": "ia803205.us.archive.org",
        "dir": "/16/items/sample-book",
        "server": "ia903205.us.archive.org",
    }


def _internet_archive_json(payload):
    raw = json.dumps(payload).encode()
    return httpx.Response(200, headers={"content-type": "application/json"},
                          stream=httpx.ByteStream(raw))


@pytest.mark.parametrize("outcome,fmt", [
    ("ok", "epub"), ("ok", "pdf"), ("ok_d2", "epub"),
    ("unselected", "epub"), ("consent_revoked", "epub"), ("evidence_changed", "epub"),
    ("route_changed", "epub"), ("restricted", "epub"), ("foreign_redirect", "epub"),
    ("integrity", "epub"), ("malformed", "epub"), ("encrypted", "pdf"),
    ("revoked", "epub"), ("no_fallback", "epub"), ("interrupted", "epub"),
])
def test_internet_archive_anonymous_configured_attested_delivery(
    core, monkeypatch, outcome, fmt,
):
    from copy import deepcopy
    import sys
    from cifereca.plugin_api import HTTPX_TRANSPORT

    install(core, ORIGINAL, original=True)
    core.config.set("providers.accounts", [dict(
        provider="internet-archive", id="legacy", identity_id="test",
        anonymous=True, enabled=True, credentials={}, options={},
    )])
    core.config.save()
    assert enable(core, "internet-archive").state == "ready"

    content = (b"not an epub" if outcome == "malformed" else
               _internet_archive_content(fmt, encrypted=outcome == "encrypted"))
    payload = _internet_archive_payload(fmt, content)
    fresh_payload = deepcopy(payload)
    if outcome == "evidence_changed":
        fresh_payload["files"][0]["sha1"] = "0" * 40
    elif outcome == "route_changed":
        fresh_payload["d1"] = "ia999999.us.archive.org"
        fresh_payload["server"] = "ia999999.us.archive.org"
    elif outcome == "restricted":
        fresh_payload["metadata"]["access-restricted-item"] = "true"
    metadata_calls = []
    api_calls = []

    def api_handler(request):
        api_calls.append(str(request.url))
        if request.url.path == "/advancedsearch.php":
            return _internet_archive_json({"response": {
                "docs": [{
                    "identifier": "sample-book", "title": "Synthetic Internet Archive book",
                    "mediatype": "texts", "collection": ["internetarchivebooks"],
                    "language": ["eng"],
                }],
                "start": 0, "numFound": 1,
            }})
        assert request.url.path == "/metadata/sample-book"
        metadata_calls.append(str(request.url))
        return _internet_archive_json(payload if len(metadata_calls) <= 2 else fresh_payload)

    api_client = httpx.Client(transport=httpx.MockTransport(api_handler), follow_redirects=False)
    monkeypatch.setattr(HTTPX_TRANSPORT, "client", lambda **kw: api_client)
    core.library.connect_configured()
    session = core.library._session_for_source("internet-archive", "legacy")
    assert session.connected and session.accounts == []
    assert core.library.identity_for_connection("internet-archive", "legacy").identity_id == "test"
    module = sys.modules[session.__class__.__module__]
    monkeypatch.setattr(module, "_reserve", lambda host: None)

    canonical = f"https://archive.org/download/sample-book/selected.{fmt}"
    storage_host = "ia803205.us.archive.org" if outcome == "ok_d2" else "ia903205.us.archive.org"
    storage = f"https://{storage_host}/16/items/sample-book/selected.{fmt}"
    download_calls = []
    served = _internet_archive_epub("SynthetiX") if outcome == "integrity" else content
    if outcome == "integrity":
        assert len(served) == len(content) and served != content

    def download_handler(request):
        download_calls.append(str(request.url))
        if str(request.url) == canonical:
            location = (f"https://example.com/selected.{fmt}"
                        if outcome == "foreign_redirect" else storage)
            return httpx.Response(302, headers={"location": location})
        assert str(request.url) == storage
        mime = "application/epub+zip" if fmt == "epub" else "application/pdf"
        if outcome == "no_fallback":
            return httpx.Response(503, headers={"content-type": mime})
        if outcome == "interrupted":
            class InterruptedStream(httpx.SyncByteStream):
                def __iter__(self):
                    yield served[:max(1, len(served) // 2)]
                    raise httpx.ReadError("synthetic interruption")
            return httpx.Response(200, headers={"content-type": mime},
                                  stream=InterruptedStream())
        return httpx.Response(200, content=served, headers={"content-type": mime})

    download_client = httpx.Client(
        transport=httpx.MockTransport(download_handler), follow_redirects=False, trust_env=False)
    if outcome == "revoked":
        def revoke(response):
            if str(response.request.url) == storage:
                core.plugins.set_enabled(ORIGINAL, False)
        download_client.event_hooks["response"].append(revoke)
    monkeypatch.setattr(HTTPX_TRANSPORT, "public_client", lambda **kw: download_client)

    response = session.search_with_response_facets("sample", scope="catalog")
    assert len(response.results) == len(response.public_notices) == 1
    row = response.results[0]
    offers = session.acquisition_offers(row)
    assert {offer.format for offer in offers} == {"epub", "pdf"}
    selected = next(offer for offer in offers if offer.format == fmt)
    if outcome != "unselected":
        session.select_acquisition_offer(row, selected.offer_id, confirmed=True)
        assert row.downloadable is True and row.download_url == canonical
    if outcome == "consent_revoked":
        row.metadata["ia_acquisition_selection"]["confirmed"] = False
    if outcome in {"ok", "ok_d2"}:
        result = core.library.obtain_search_item(row)
        assert result.path.read_bytes() == content
        assert result.identity_id == "test" and result.artifact_id
        placement = core.storage.placement_for_path(result.path)
        assert placement["artifact_id"] == result.artifact_id
        assert placement["provider_id"] == "internet-archive"
        assert dict(action_type="acquisition", outcome="success", count=1) in (
            core.storage.action_event_counts(identity_id="test", since=0))
    else:
        with pytest.raises((ProviderError, PluginApiError, ValueError)) as caught:
            core.library.obtain_search_item(row)
        message = str(caught.value)
        code = str(getattr(caught.value, "code", ""))
        expected = {
            "unselected": ("selection explicite",),
            "consent_revoked": ("confirmation explicite",),
            "evidence_changed": ("offre modifiée ou indisponible",),
            "route_changed": ("offre modifiée ou indisponible",),
            "restricted": ("offre modifiée ou indisponible",),
            "foreign_redirect": ("delivery_route_refused",),
            "integrity": ("http_attested_hash_mismatch",),
            "malformed": ("http_artifact_invalid",),
            "encrypted": ("http_artifact_protected", "http_artifact_protection_unknown"),
            "revoked": ("delivery_admission_changed", "http_provider_revoked",
                        "http_delivery_changed", "http_attested_admission_changed"),
            "no_fallback": ("delivery_http_status",),
            "interrupted": ("delivery_transport_unavailable",),
        }[outcome]
        assert any(value in message or value in code for value in expected), (message, code)
        assert not core.storage.artifacts() and not core.storage.placements()
        assert not core.storage.entitlements()
        books = core.config.path.parent / "books"
        assert not list(books.rglob("*.epub")) and not list(books.rglob("*.pdf"))
    expected_downloads = (
        [] if outcome in {"unselected", "consent_revoked", "evidence_changed",
                          "route_changed", "restricted"}
        else [canonical] if outcome == "foreign_redirect"
        else [canonical, storage]
    )
    assert download_calls == expected_downloads
    expected_metadata = 1 if outcome == "unselected" else 2 if outcome == "consent_revoked" else 3
    assert len(metadata_calls) == expected_metadata
    assert len(api_calls) == expected_metadata + 1
    assert all("extended_err=1" in value for value in metadata_calls)
    assert not list(core.config.path.parent.rglob(".http-*"))
    session.close()
    download_client.close()
