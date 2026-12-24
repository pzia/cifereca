"""#3867: public HTTPS delivery decisions are independent of provider domains.

Network is fully mocked at Core's public_client boundary. Peer DNS pinning
itself has independent transport tests (test_public_httpx_transport.py).
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from cifereca.core import attested_https_delivery as delivery


FIRST = "https://books.provider.example/get?signature=synthetic-opaque"
CDN = "https://unlisted-cdn.example/file.epub?token=synthetic-another"


def _client(monkeypatch, handler):
    calls = []

    def factory(*, producer, timeout):
        assert producer == "core.selected.delivery"
        assert timeout == 5
        calls.append(1)
        return httpx.Client(
            transport=httpx.MockTransport(handler),
            follow_redirects=False, trust_env=False,
        )

    monkeypatch.setattr(delivery.HTTPX_TRANSPORT, "public_client", factory)
    return calls


def test_unlisted_https_origin_is_downloaded_and_sensitive_headers_do_not_cross(
    tmp_path, monkeypatch,
):
    seen = []

    def handler(request):
        seen.append(request)
        if str(request.url) == FIRST:
            return httpx.Response(302, headers={
                "Location": CDN, "Set-Cookie": "session=private; Path=/",
            })
        assert str(request.url) == CDN
        return httpx.Response(200, content=b"synthetic epub", headers={
            "Content-Type": "application/epub+zip",
        })

    calls = _client(monkeypatch, handler)
    target = tmp_path / "received.epub"
    result = delivery.download_attested_https(
        producer="core.selected.delivery", url=FIRST, target=target,
        headers={
            "Authorization": "Bearer opaque-first-origin",
            "Cookie": "account=private",
            "Referer": "https://books.provider.example/private",
            "X-CSRF-Token": "private",
            "Accept": "application/epub+zip",
        }, max_bytes=1024, timeout=5, admission_current=lambda: True,
    )
    assert calls == [1]
    assert result.path == target and result.size == len(b"synthetic epub")
    assert result.redirects == 1 and result.content_type == "application/epub+zip"
    assert target.read_bytes() == b"synthetic epub"
    assert seen[0].headers["authorization"] == "Bearer opaque-first-origin"
    assert seen[0].headers["cookie"] == "account=private"
    for private in ("authorization", "cookie", "referer", "x-csrf-token"):
        assert private not in seen[1].headers
    assert seen[1].headers["accept"] == "application/epub+zip"
    assert not list(tmp_path.glob(".delivery-*"))


@pytest.mark.parametrize("location", [
    "http://unlisted-cdn.example/file.epub",
    "https://127.0.0.1/private", "https://[::1]/private",
    "file:///etc/passwd", "javascript:alert(1)",
    "https://user:pass@unlisted-cdn.example/file.epub",
    "https://unlisted-cdn.example/file.epub#fragment",
    "https://unlisted-cdn.example/\\evil",
])
def test_invalid_location_never_creates_second_request_or_file(
    tmp_path, monkeypatch, location,
):
    visited = []

    def handler(request):
        visited.append(str(request.url))
        return httpx.Response(302, headers={"location": location})

    _client(monkeypatch, handler)
    target = tmp_path / "rejected.epub"
    with pytest.raises(ValueError):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST, target=target,
            timeout=5, admission_current=lambda: True,
        )
    assert visited == [FIRST]
    assert not target.exists()


def test_redirect_cycle_and_limit_are_bounded_without_writing(tmp_path, monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if str(request.url) == FIRST:
            return httpx.Response(307, headers={"location": CDN})
        return httpx.Response(308, headers={"location": FIRST})

    _client(monkeypatch, handler)
    with pytest.raises(ValueError, match="delivery_redirect_loop"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "none.epub", timeout=5, admission_current=lambda: True,
        )
    assert seen == [FIRST, CDN]
    with pytest.raises(ValueError, match="delivery_redirect_limit"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "none.epub", max_redirects=0, timeout=5, admission_current=lambda: True,
        )
    assert not (tmp_path / "none.epub").exists()


@pytest.mark.parametrize("scenario", ["length", "stream", "html", "empty", "error"])
def test_failed_delivery_never_creates_final_file_or_leaves_partial(
    tmp_path, monkeypatch, scenario,
):
    def handler(request):
        if scenario == "length":
            return httpx.Response(200, content=b"x", headers={"content-length": "999"})
        if scenario == "stream":
            return httpx.Response(200, content=b"01234567890123456789")
        if scenario == "html":
            return httpx.Response(200, content=b"<html/>", headers={"content-type": "text/html"})
        if scenario == "empty":
            return httpx.Response(200, content=b"")
        return httpx.Response(500, content=b"error")

    _client(monkeypatch, handler)
    target = tmp_path / "received.epub"
    with pytest.raises(ValueError):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST, target=target,
            max_bytes=10, timeout=5, admission_current=lambda: True,
        )
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_symlink_destination_and_symlinked_parent_are_not_writable(
    tmp_path, monkeypatch,
):
    external = tmp_path / "external"
    external.mkdir()
    outside_file = external / "real.epub"
    outside_file.write_bytes(b"unchanged")

    _client(monkeypatch, lambda request: httpx.Response(200, content=b"new content"))
    parent = tmp_path / "staging"
    parent.mkdir()
    target = parent / "received.epub"
    target.symlink_to(outside_file)
    with pytest.raises(ValueError, match="delivery_target_exists"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=target, timeout=5, admission_current=lambda: True,
        )
    assert outside_file.read_bytes() == b"unchanged"
    target.unlink()

    linked = tmp_path / "linked"
    linked.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="delivery_staging_unsafe"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=linked / "received.epub", timeout=5, admission_current=lambda: True,
        )
    assert list(external.iterdir()) == [outside_file]


def test_existing_target_is_never_replaced(tmp_path, monkeypatch):
    target = tmp_path / "received.epub"
    target.write_bytes(b"existing proof")
    calls = []
    _client(monkeypatch, lambda request: calls.append(1) or httpx.Response(200, content=b"new"))
    with pytest.raises(ValueError, match="delivery_target_exists"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=target, timeout=5, admission_current=lambda: True,
        )
    assert target.read_bytes() == b"existing proof"
    assert calls == []


@pytest.mark.parametrize("invalid", [
    "http://books.provider.example/file",
    "https://127.0.0.1/file",
    "https://[2606:4700:4700::1111]/file",
    "https://user@books.provider.example/file",
    "https://books.provider.example:0/file",
    "https://books.provider.example/file#fragment",
    "https://books.provider.example/%ZZ\\bad",
])
def test_untrusted_initial_url_denied_before_network(
    tmp_path, monkeypatch, invalid,
):
    calls = []
    _client(monkeypatch, lambda request: calls.append(1) or httpx.Response(200, content=b"x"))
    with pytest.raises(ValueError):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=invalid,
            target=tmp_path / "bad.epub", timeout=5, admission_current=lambda: True,
        )
    assert calls == []
    assert not (tmp_path / "bad.epub").exists()


def test_admission_revoked_after_redirect_denies_followup_before_get(
    tmp_path, monkeypatch,
):
    visited = []
    checks = []

    def handler(request):
        visited.append(str(request.url))
        return httpx.Response(302, headers={"location": CDN})

    def current():
        checks.append(1)
        return len(checks) <= 2

    _client(monkeypatch, handler)
    with pytest.raises(ValueError, match="delivery_admission_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "unauthorized.epub",
            admission_current=current, timeout=5,
        )
    assert visited == [FIRST]
    assert not (tmp_path / "unauthorized.epub").exists()


def test_rejected_final_publish_after_stream_preserves_no_target(
    tmp_path, monkeypatch,
):
    checks = []

    def current():
        checks.append(1)
        # Preflight, first hop and the data chunk are admitted; the final
        # byte-to-path transition must independently recheck consent.
        return len(checks) <= 3

    _client(monkeypatch, lambda request: httpx.Response(200, content=b"valid epub bytes"))
    with pytest.raises(ValueError, match="delivery_admission_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "no-publication.epub",
            admission_current=current, timeout=5,
        )
    assert len(checks) == 4
    assert list(tmp_path.iterdir()) == []


def test_transport_service_exposes_same_bounded_core_download(
    tmp_path, monkeypatch,
):
    from cifereca.plugin_api import HTTPX_TRANSPORT

    _client(monkeypatch, lambda request: httpx.Response(
        200, content=b"verified candidate",
        headers={"Content-Type": "application/epub+zip"},
    ))
    result = HTTPX_TRANSPORT.attested_https_download(
        producer="core.selected.delivery", url=FIRST,
        target=tmp_path / "from-service.epub",
        admission_current=lambda: True, timeout=5,
        max_bytes=100, max_redirects=2,
    )
    assert result.sha256 == delivery.hashlib.sha256(b"verified candidate").hexdigest()
    assert result.path.read_bytes() == b"verified candidate"


def test_httpx_error_cannot_leak_signed_url_or_transport_diagnostic(
    tmp_path, monkeypatch,
):
    def handler(request):
        raise httpx.ConnectError(
            "private-signed-url-and-account=DO-NOT-LOG", request=request,
        )

    _client(monkeypatch, handler)
    with pytest.raises(ValueError, match="^delivery_transport_unavailable$") as err:
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "failed.epub",
            admission_current=lambda: True, timeout=5,
        )
    assert "DO-NOT-LOG" not in str(err.value)
    assert not list(tmp_path.iterdir())


def test_global_deadline_applies_even_to_moving_slow_transfer(
    tmp_path, monkeypatch,
):
    # A peer that sends bytes within each individual socket timeout can
    # nevertheless exceed the whole authorized acquisition budget.
    ticks = iter([0.0, 0.0, 0.0, 0.0, 2.0])
    monkeypatch.setattr(delivery, "_monotonic", lambda: next(ticks))
    _client(monkeypatch, lambda request: httpx.Response(200, content=b"candidate"))
    with pytest.raises(ValueError, match="delivery_deadline"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "expired.epub",
            admission_current=lambda: True, timeout=5,
            max_duration=1,
        )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("max_duration", [None, 0, -1, True, float("nan"),
                                          float("inf"), 3601, 10**400])
def test_invalid_global_timeout_never_opens_network(
    tmp_path, monkeypatch, max_duration,
):
    seen = []
    _client(monkeypatch, lambda request: seen.append(1) or httpx.Response(200, content=b"x"))
    with pytest.raises(ValueError, match="delivery_parameters_invalid"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "invalid.epub",
            admission_current=lambda: True, timeout=5,
            max_duration=max_duration,
        )
    assert not seen



def test_staging_directory_replaced_during_publish_rejects_old_path(
    tmp_path, monkeypatch,
):
    """Pinned dirfds prevent writes through a late ancestor symlink swap."""
    stage = tmp_path / "staging"
    stage.mkdir()
    moved = tmp_path / "staging-moved"
    outside = tmp_path / "outside"
    outside.mkdir()
    original_link = delivery.os.link
    switched = []

    def swap_before_link(source, destination, **options):
        stage.rename(moved)
        stage.symlink_to(outside, target_is_directory=True)
        switched.append(True)
        return original_link(source, destination, **options)

    _client(monkeypatch, lambda request: httpx.Response(
        200, content=b"synthetic candidate",
    ))
    monkeypatch.setattr(delivery.os, "link", swap_before_link)
    with pytest.raises(ValueError, match="delivery_staging_unsafe"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=stage / "received.epub",
            admission_current=lambda: True, timeout=5,
        )
    assert switched == [True]
    assert list(moved.iterdir()) == []
    assert list(outside.iterdir()) == []



def test_temporary_name_replacement_cannot_change_published_sha(
    tmp_path, monkeypatch,
):
    """The completed file must be the inode hashed by the streaming writer."""
    original_link = os.link
    swapped = []

    def replace_source_before_link(source, destination, **options):
        fd = options["src_dir_fd"]
        os.unlink(source, dir_fd=fd)
        other_fd = os.open(
            source, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
            dir_fd=fd,
        )
        with os.fdopen(other_fd, "wb") as altered:
            altered.write(b"forged unverified content")
        swapped.append(True)
        return original_link(source, destination, **options)

    _client(monkeypatch, lambda request: httpx.Response(
        200, content=b"legitimate verified candidate",
    ))
    monkeypatch.setattr(delivery.os, "link", replace_source_before_link)
    with pytest.raises(ValueError, match="delivery_staging_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "replaced.epub",
            admission_current=lambda: True, timeout=5,
        )
    assert swapped == [True]
    assert list(tmp_path.iterdir()) == []



def test_same_inode_overwrite_before_link_never_publishes_stale_digest(
    tmp_path, monkeypatch,
):
    """The final SHA must describe the bytes actually visible by the path."""
    original_link = os.link
    changed = []

    def overwrite_in_place_before_link(source, destination, **options):
        fd = options["src_dir_fd"]
        with os.fdopen(
            os.open(source, os.O_WRONLY | os.O_TRUNC, dir_fd=fd), "wb",
        ) as forged:
            forged.write(b"forgery verified byte")
            forged.flush()
            os.fsync(forged.fileno())
        changed.append(True)
        return original_link(source, destination, **options)

    intended = b"genuine expected byte"
    # Both have equal length, so an inode-only or file-size check cannot
    # detect this attack. The SHA digest needs a second physical read.
    assert len(intended) == len(b"forgery verified byte")
    _client(monkeypatch, lambda request: httpx.Response(
        200, content=intended,
    ))
    monkeypatch.setattr(delivery.os, "link", overwrite_in_place_before_link)
    with pytest.raises(ValueError, match="delivery_staging_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "invalid.epub",
            admission_current=lambda: True, timeout=5,
        )
    assert changed == [True]
    assert list(tmp_path.iterdir()) == []


def test_untouched_candidate_receipt_matches_independent_file_sha(
    tmp_path, monkeypatch,
):
    content = b"epub synthetic bytes" * 128
    _client(monkeypatch, lambda request: httpx.Response(200, content=content))
    result = delivery.download_attested_https(
        producer="core.selected.delivery", url=FIRST,
        target=tmp_path / "valid.epub",
        admission_current=lambda: True, timeout=5,
    )
    assert result.sha256 == delivery.hashlib.sha256(
        result.path.read_bytes(),
    ).hexdigest()



def test_revoked_during_final_sha_probe_unlinks_candidate(
    tmp_path, monkeypatch,
):
    """A late revocation after hard-linking cannot return a successful GET."""
    original_link = os.link
    consent = {"valid": True}

    def revoke_after_link(source, destination, **options):
        result = original_link(source, destination, **options)
        consent["valid"] = False
        return result

    monkeypatch.setattr(delivery.os, "link", revoke_after_link)
    _client(monkeypatch, lambda request: httpx.Response(
        200, content=b"epub contents",
    ))
    with pytest.raises(ValueError, match="delivery_admission_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "revoked.epub",
            admission_current=lambda: consent["valid"], timeout=5,
        )
    assert list(tmp_path.iterdir()) == []



@pytest.mark.parametrize("stage_state", ["missing", "symlink"])
def test_invalid_staging_parent_does_not_consume_signed_get(
    tmp_path, monkeypatch, stage_state,
):
    """A single-use supplier URL must not be fetched before stage admission."""
    stage = tmp_path / "chosen-private-stage"
    if stage_state == "symlink":
        actual = tmp_path / "another-directory"
        actual.mkdir()
        stage.symlink_to(actual, target_is_directory=True)
    seen = []
    opened = _client(
        monkeypatch,
        lambda request: seen.append(str(request.url)) or httpx.Response(
            200, content=b"unnecessary signed delivery"
        ),
    )
    with pytest.raises(ValueError, match="delivery_staging_unsafe"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=stage / "candidate.epub", timeout=5,
            admission_current=lambda: True,
        )
    assert seen == []
    assert opened == []  # The network client was never created.
    assert not (stage / "candidate.epub").exists()


def test_replaced_regular_staging_directory_after_get_is_not_publication_scope(
    tmp_path, monkeypatch,
):
    """A same-name directory rebound during GET cannot receive private bytes."""
    stage = tmp_path / "staging"
    stage.mkdir()
    moved = tmp_path / "moved"
    seen = []

    def handler(request):
        seen.append(str(request.url))
        stage.rename(moved)
        stage.mkdir()  # Real directory, NOT a symlink: only inode pin detects it.
        return httpx.Response(200, content=b"private supplier bytes")

    _client(monkeypatch, handler)
    with pytest.raises(ValueError, match="delivery_staging_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=stage / "received.epub", timeout=5,
            admission_current=lambda: True,
        )
    assert seen == [FIRST]
    assert list(stage.iterdir()) == []
    assert list(moved.iterdir()) == []


def test_original_private_stage_remains_valid_without_rebind(
    tmp_path, monkeypatch,
):
    stage = tmp_path / "private"
    stage.mkdir(mode=0o700)
    _client(monkeypatch, lambda request: httpx.Response(
        200, content=b"synthetic selected bytes"
    ))
    result = delivery.download_attested_https(
        producer="core.selected.delivery", url=FIRST,
        target=stage / "received.epub", timeout=5,
        admission_current=lambda: True,
    )
    assert result.path.read_bytes() == b"synthetic selected bytes"
    assert list(stage.iterdir()) == [result.path]


@pytest.mark.parametrize(("marker", "forward"), [
    ("requester", True),
    ("REQUESTER", False),
    ("requester;Authorization=Bearer private", False),
    ("requester ", False),
    ("", False),
])
def test_only_constant_kobo_requester_pays_marker_crosses_public_redirect(
    tmp_path, monkeypatch, marker, forward,
):
    """A bounded public S3 request header is distinct from authentication.

    Supplier-specific or credential headers never cross origins. A correct
    public requester-pays switch may be carried across an HTTPS CDN hop.
    Both endpoints are HTTPX mocks; no Kobo/S3 service is contacted.
    """
    seen = []

    def handler(request):
        seen.append(request)
        if str(request.url) == FIRST:
            return httpx.Response(302, headers={"Location": CDN})
        assert str(request.url) == CDN
        return httpx.Response(
            200, content=b"synthetic selected epub",
            headers={"Content-Type": "application/epub+zip"},
        )

    _client(monkeypatch, handler)
    result = delivery.download_attested_https(
        producer="core.selected.delivery", url=FIRST,
        target=tmp_path / "requester-pays.epub", timeout=5,
        admission_current=lambda: True,
        headers={
            "x-amz-request-payer": marker,
            "Authorization": "Bearer private-original-origin",
            "Cookie": "user=private-original-origin",
            "X-Amz-Security-Token": "PRIVATE_SESSION_TOKEN",
            "Accept": "application/epub+zip",
        },
    )
    assert result.path.read_bytes() == b"synthetic selected epub"
    assert len(seen) == 2
    assert seen[0].headers["x-amz-request-payer"] == marker
    if forward:
        assert seen[1].headers["x-amz-request-payer"] == "requester"
    else:
        assert "x-amz-request-payer" not in seen[1].headers
    assert seen[1].headers["accept"] == "application/epub+zip"
    for secret in ("authorization", "cookie", "x-amz-security-token"):
        assert secret not in seen[1].headers


def test_kobo_requester_pays_marker_does_not_bypass_revoked_core_admission(
    tmp_path, monkeypatch,
):
    """A permitted header can never authorize a GET after revocation."""
    requests = []
    checks = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(307, headers={"Location": CDN})

    def admitted():
        checks.append(True)
        return len(checks) <= 2

    _client(monkeypatch, handler)
    with pytest.raises(ValueError, match="delivery_admission_changed"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=FIRST,
            target=tmp_path / "blocked.epub", timeout=5,
            admission_current=admitted,
            headers={"x-amz-request-payer": "requester"},
        )
    assert requests == [FIRST]
    assert not (tmp_path / "blocked.epub").exists()


@pytest.mark.parametrize("location", [
    "https://cdn.example/other.epub",
    "https://cdn.example/file.epub?different=1",
    "https://cdn.example:444/file.epub",
    "https://else.example/file.epub",
])
def test_exact_route_refuses_unattested_hop_before_get(tmp_path, monkeypatch, location):
    initial = "https://books.provider.example/get"
    target = tmp_path / "book.epub"
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": location})

    _client(monkeypatch, handler)
    with pytest.raises(ValueError, match="delivery_route_refused"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=initial, target=target,
            timeout=5, admission_current=lambda: True,
            allowed_urls=(initial, "https://cdn.example/file.epub"),
        )
    assert seen == [initial] and not target.exists()


def test_exact_route_allows_only_declared_file(tmp_path, monkeypatch):
    initial = "https://books.provider.example/get"
    final = "https://cdn.example/book%20one.epub"
    seen = []

    def handler(request):
        seen.append(str(request.url))
        assert request.headers["accept-encoding"] == "identity"
        assert "cookie" not in request.headers
        if str(request.url) == initial:
            return httpx.Response(302, headers={"location": final, "set-cookie": "x=1"})
        return httpx.Response(200, content=b"test", headers={"content-type": "application/epub+zip"})

    _client(monkeypatch, handler)
    target = tmp_path / "book.epub"
    result = delivery.download_attested_https(
        producer="core.selected.delivery", url=initial, target=target,
        timeout=5, admission_current=lambda: True, allowed_urls=(initial, final),
    )
    assert seen == [initial, final] and result.path == target
    assert target.read_bytes() == b"test"


@pytest.mark.parametrize("routes", [
    (), ("https://other.example/book",),
    ("https://books.provider.example/get", "http://cdn.example/book"),
    ("https://books.provider.example/get", "https://cdn.example:444/book"),
    ("https://books.provider.example/get", "https://cdn.example/a/../book"),
    ("https://books.provider.example/get", "https://cdn.example/book?secret=1"),
])
def test_exact_route_invalid_before_network(tmp_path, monkeypatch, routes):
    calls = _client(monkeypatch, lambda _: pytest.fail("no request"))
    with pytest.raises(ValueError):
        delivery.download_attested_https(
            producer="core.selected.delivery", url="https://books.provider.example/get",
            target=tmp_path / "book.epub", timeout=5, admission_current=lambda: True,
            allowed_urls=routes,
        )
    assert not calls and not list(tmp_path.iterdir())


def test_exact_route_no_authenticated_headers(tmp_path, monkeypatch):
    url = "https://books.provider.example/get"
    calls = _client(monkeypatch, lambda _: pytest.fail("no request"))
    with pytest.raises(ValueError, match="delivery_route_headers_invalid"):
        delivery.download_attested_https(
            producer="core.selected.delivery", url=url, target=tmp_path / "book",
            timeout=5, admission_current=lambda: True, allowed_urls=(url,),
            headers={"Authorization": "synthetic-token"},
        )
    assert not calls
