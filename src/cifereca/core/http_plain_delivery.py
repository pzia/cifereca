"""One physical HTTP plain delivery. No entitlement, ledger or runtime dispatch.

Trusted, cooperating plugins. The caller supplies an existing parent. Even
overwrite=True never replaces a file. Return an absolute path on success.
"""
from collections.abc import Mapping
from contextlib import contextmanager, ExitStack
from hashlib import file_digest, sha256, sha1, md5
import re
import logging
import os
from pathlib import Path
import secrets
import stat
from threading import Lock
from types import MappingProxyType
from typing import Callable, NamedTuple

from ..artifact_publication import publish_artifact_file
from ..artifact_inspection import inspect_artifact
from ..plugin_api import AttentionRequired, Conflict
from ..providers import ProviderConfigurationError
from .source_context import source_context_epoch
from .attested_https_delivery import validate_exact_https_route
from .derived_variant_pdf_reader import pdf_reader_observed

_LIMIT = 256 * 1024 * 1024
_CAPS = frozenset({"transport.http", "transport.streaming", "transport.atomic"})
_DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
_ATTESTED_CAP = "transport.http.attested_https"
_ATTESTED_FIELDS = frozenset({"allowed_urls", "expected_size", "expected_sha1", "expected_md5"})


def _require(condition, code):
    if not condition:
        raise ProviderConfigurationError(code)


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    _require(type(value) in (str, bool, int, float, type(None)), "http_invalid_source")
    return value


class _Receipt(NamedTuple):
    revision: int
    attachment: int
    activation: Callable[[], bool] | None
    source_epoch: int | None


@contextmanager
def _guard(library, manager, receipt=None, *, activation=None):
    # Nonblocking lifecycle -> optional nonblocking source -> attachment. Never acquire the
    # virtual reconciliation lock, consult Storage or invoke a plugin here.
    hold = getattr(manager, "_hold_transport", None)
    _require(callable(hold), "http_manager_unavailable")
    try:
        with hold() as revision, ExitStack() as locks:
            if receipt is not None:
                activation = receipt.activation
            if activation is not None:
                lock = library._source_context_lock
                _require(not lock._is_owned() and lock.acquire(blocking=False), "http_source_busy")
                locks.callback(lock.release)
                # The manager's activation token only reads a threading.Event.
                _require(activation(), "http_provider_revoked")
            locks.enter_context(library._http_attachment_lock)
            _require(library._plugin_manager is manager and not library._http_delivering,
                     "http_manager_changed")
            current = _Receipt(
                revision, library._http_attachment_epoch, activation,
                source_context_epoch(library) if activation is not None else None,
            )
            _require(receipt is None or current == receipt, "http_transport_revoked")
            library._http_delivering = True
            try:
                yield current
            finally:
                library._http_delivering = False
    except ProviderConfigurationError:
        raise
    except RuntimeError as exc:
        raise ProviderConfigurationError("http_lifecycle_busy") from exc


def _select(library, manager, source, admission, capabilities, *, attested=False):
    with _guard(library, manager, admission) as receipt:
        candidates = [
            row for row in manager.services("transport")
            if row.contract_id == "cifereca.transport" and row.contract_version == "1"
            and capabilities.issubset(row.capabilities)
            and manager.status(row.plugin_id).state == "ready"
        ]
    accepted = []
    for row in candidates:
        matches = getattr(row.service, "matches", None)
        fetch = getattr(row.service, "fetch_attested" if attested else "fetch", None)
        _require(callable(matches) and callable(fetch), "http_transport_invalid")
        with _guard(library, manager, receipt):
            _require(manager.service(row.plugin_id) is row.service, "http_transport_revoked")
        match = matches(source)
        _require(type(match) is bool, "http_match_invalid")
        if match:
            accepted.append((row, fetch))
    if not accepted:
        raise AttentionRequired("Le transport HTTP refuse cette source.", code="http_source_not_supported")
    priority = max(row.effective_priority for row, _ in accepted)
    winners = [fetch for row, fetch in accepted if row.effective_priority == priority]
    _require(len(winners) == 1, "http_transport_ambiguous")
    return receipt, winners[0]


def _stamp(directory, name, limit):
    try:
        s = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    _require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "http_file_alias")
    _require(0 < s.st_size <= limit, "http_size_invalid")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _pin(stack, directory, name, stamp):
    # Pin the inode until after the final namespace check and handoff.
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as exc:
        raise ProviderConfigurationError("http_file_unavailable") from exc
    stream = stack.enter_context(os.fdopen(fd, "rb"))
    info = os.fstat(fd)
    _require((info.st_dev, info.st_ino) == stamp[:2], "http_file_changed")
    return stream


def _digest(stream):
    return file_digest(stream, "sha256").hexdigest()


def _attested_policy(source, limit):
    """Validate opt-in proof envelope before any filesystem or network I/O."""
    enabled = source.get("redirect_policy") == "attested_https"
    if not enabled:
        _require(not (_ATTESTED_FIELDS & source.keys()), "http_attested_policy_required")
        return False
    _require(_ATTESTED_FIELDS.issubset(source.keys())
             and type(source["expected_size"]) is int
             and 0 < source["expected_size"] <= limit
             and type(source["expected_sha1"]) is str
             and re.fullmatch(r"[a-f0-9]{40}", source["expected_sha1"]) is not None
             and type(source["expected_md5"]) is str
             and re.fullmatch(r"[a-f0-9]{32}", source["expected_md5"]) is not None
             and source.get("overwrite") is False
             and source.get("allow_protected", False) is False
             and source.get("allow_downgrade", False) is False,
             "http_attested_evidence_invalid")
    try:
        validate_exact_https_route(source.get("url"), source["allowed_urls"])
    except (ValueError, TypeError) as exc:
        raise ProviderConfigurationError("http_attested_route_invalid") from exc
    headers = source.get("headers") or {}
    _require(isinstance(headers, Mapping) and all(
        type(k) is str and k.lower() in {"accept", "accept-language", "user-agent"}
        and type(v) is str for k, v in headers.items()), "http_attested_headers_invalid")
    return True


def _attested_digest(stream, stamp, source, current):
    # Read the already-pinned inode once, with the same SHA256 receipt and
    # the supplier's legacy checksums. These are byte equality evidence,
    # not cryptographic proof of publisher authority.
    _require(stamp[2] == source["expected_size"], "http_attested_size_mismatch")
    digests = (sha256(), sha1(usedforsecurity=False), md5(usedforsecurity=False))
    total = 0
    while True:
        _require(current(), "http_attested_admission_changed")
        block = stream.read(1024 * 1024)
        if not block:
            break
        total += len(block)
        _require(total <= source["expected_size"], "http_attested_size_mismatch")
        for digest in digests:
            digest.update(block)
    _require(total == source["expected_size"], "http_attested_size_mismatch")
    _require(digests[1].hexdigest() == source["expected_sha1"]
             and digests[2].hexdigest() == source["expected_md5"],
             "http_attested_hash_mismatch")
    return digests[0].hexdigest()


def _same_dir(path, fd):
    try:
        # Resolve afresh at each boundary. Only the canonical spelling and
        # directory identity are needed, not another Path object.
        name = os.fspath(path)
        return (os.path.realpath(name, strict=True) == name
                and os.path.samestat(os.lstat(name), os.fstat(fd)))
    except (OSError, RuntimeError):
        # A missing parent or a symlink loop also invalidates cleanup authority.
        return False


@contextmanager
def _staging(parent, directory, files):
    name = ".http-" + secrets.token_hex(16)
    stage = parent / name
    os.mkdir(name, 0o700, dir_fd=directory)
    fd = None
    payload_identity = None

    def pin_payload(stamp):
        nonlocal payload_identity
        # A failed open must not restore permission to unlink by name.
        payload_identity = stamp[:2]
        return _pin(files, fd, "payload", stamp)

    def witnessed():
        return fd is not None and _same_dir(parent, directory) and _same_dir(stage, fd)

    def cleanup():
        if not witnessed():
            return False
        entries = os.listdir(fd)
        if entries == ["payload"]:
            # Publication may have added a hard link. Compare inode identity,
            # not link count or ctime. Keep a replacement even on success.
            if payload_identity is not None:
                current = os.stat("payload", dir_fd=fd, follow_symlinks=False)
                if (current.st_dev, current.st_ino) != payload_identity:
                    return False
            os.unlink("payload", dir_fd=fd)
        if os.listdir(fd) or not witnessed():
            return False
        os.rmdir(name, dir_fd=directory)
        return True

    try:
        fd = os.open(name, _DIR, dir_fd=directory)
        _require(witnessed(), "http_stage_changed")
        yield stage / "payload", fd, witnessed, pin_payload
    finally:
        try:
            removed = cleanup()
        except OSError:
            removed = False
        finally:
            if fd is not None:
                os.close(fd)
        if not removed:
            logging.getLogger(__name__).warning("http_staging_residue_retained")


class PublicDownloadBroker:
    """Bind the existing direct-provider transfer to one activation and offer.

    No entitlement or inferred DRM attestation. The provider owns offer
    provenance. Core inspects the actual bytes before any publication.
    """

    def __init__(self, library):
        self._library = library

    def for_activation(self, plugin_id, *, current):
        library = self._library

        def prepare(target_dir):
            parent = Path(target_dir).absolute()
            manager = library._plugin_manager
            with _guard(library, manager, activation=current) as admission:
                provider = manager.service(plugin_id)
                _require(provider is not None and manager.status(plugin_id).state == "ready"
                         and library._direct_provider_manager is manager
                         and any(pid == plugin_id and service is provider
                                 for pid, service, _ in library._attached_direct_providers.values()),
                         "http_provider_revoked")
                # The ready provider may require a stricter transport than
                # another installed consumer. Enforce it at selection too.
                capabilities = set(_CAPS)
                for req in manager.status(plugin_id).descriptor.requires_contracts:
                    if (req.category == "transport" and req.contract == "cifereca.transport"
                            and req.mode == "required"):
                        capabilities.update(req.capabilities)
            used = Lock()

            def fetch(source, destination):
                _require(used.acquire(blocking=False), "http_offer_consumed")
                path = Path(destination).absolute()
                _require(path.parent == parent, "http_destination_invalid")
                _require(not {"handling", "drm", "protection"} & source.keys()
                         and source.get("expected_format") in ("epub", "pdf")
                         and source.get("redirect_policy") in ("same_origin", "attested_https")
                         and source.get("overwrite") is False, "http_invalid_source")
                try:
                    result = _deliver(library, {"destination": path}, source, manager,
                                      admission, capabilities)
                except ProviderConfigurationError as exc:
                    # Preserve the public transport error even when Core
                    # detects the conflict after inspecting staged bytes.
                    if exc.args == ("http_destination_occupied",):
                        raise Conflict("http_destination_occupied") from None
                    raise
                return Path(result["artifact"]["path"])

            return fetch

        return prepare


def deliver(library, request, source, proof):
    return _deliver(library, request, dict(source, protection=proof), library._plugin_manager)


def _deliver(library, request, source, manager, admission=None, capabilities=_CAPS):
    limit = source.get("max_bytes", _LIMIT)
    _require(type(limit) is int and 0 < limit <= _LIMIT, "http_limit_invalid")
    expected = str(request.get("format") or source.get("expected_format") or "").casefold()
    _require(not source.get("expected_format") or str(source["expected_format"]).casefold() == expected,
             "http_format_conflict")
    frozen = _freeze(dict(source, headers=dict(source.get("headers") or {}),
                          expected_format=expected, max_bytes=limit))
    attested = _attested_policy(frozen, limit)
    if attested:
        _require(admission is not None and admission.activation is not None,
                 "http_attested_admission_required")
        capabilities = set(capabilities) | {_ATTESTED_CAP}
    path = Path(request.get("destination") or "")
    _require(path.name and ".." not in path.parts and "\x00" not in str(path), "http_destination_invalid")
    path = path.absolute()
    parent = path.parent
    with ExitStack() as stack:
        try:
            directory = os.open(parent, _DIR)
            stack.callback(os.close, directory)
            _require(_same_dir(parent, directory), "http_parent_changed")
            before = _stamp(directory, path.name, limit)
        except OSError as exc:
            raise ProviderConfigurationError("http_destination_invalid") from exc
        # Staging cleanup runs before closing either file descriptor.
        files = stack.enter_context(ExitStack())
        existing = _pin(files, directory, path.name, before) if before else None
        receipt, fetch = _select(library, manager, frozen, admission, capabilities,
                                 **({"attested": True} if attested else {}))
        staged, fd, witnessed, pin_payload = stack.enter_context(_staging(parent, directory, files))
        with _guard(library, manager, receipt):
            _require(witnessed(), "http_stage_changed")
            _require(_stamp(directory, path.name, limit) == before, "http_delivery_changed")
        def current():
            try:
                with _guard(library, manager, receipt):
                    return witnessed() and _stamp(directory, path.name, limit) == before
            except (ProviderConfigurationError, OSError):
                return False

        try:
            result = (fetch(frozen, staged, admission_current=current)
                      if attested else fetch(frozen, staged))
        except FileNotFoundError as exc:
            # The transport may open its temporary file after network I/O.
            # Preserve independent errors, even if the destination also moved.
            if (type(exc.filename) is str and Path(exc.filename).parent == staged.parent
                    and not witnessed()):
                raise ProviderConfigurationError("http_stage_changed") from None
            raise
        _require(isinstance(result, Path) and result == staged, "http_result_invalid")
        with _guard(library, manager, receipt):
            _require(witnessed(), "http_stage_changed")
            _require(_stamp(directory, path.name, limit) == before, "http_delivery_changed")
        stamp = _stamp(fd, staged.name, limit)
        _require(stamp is not None, "http_result_missing")
        payload = pin_payload(stamp)
        inspected = inspect_artifact(staged, expected,
                                     **({"strict_structure": True} if attested else {}))
        _require(inspected.valid and inspected.media_format in {"pdf", "epub"}, "http_artifact_invalid")
        if inspected.protected is True:
            raise AttentionRequired("Artefact HTTP protégé.", code="http_artifact_protected")
        if (attested and inspected.protected is not False
                and inspected.media_format != "pdf"):
            raise AttentionRequired("Protection de l’artefact HTTP non qualifiée.",
                                    code="http_artifact_protection_unknown")
        digest = (_attested_digest(payload, stamp, frozen, current)
                  if attested else _digest(payload))
        if attested and inspected.media_format == "pdf" and not pdf_reader_observed(
                payload.fileno(), stamp[2], still_current=current):
            raise AttentionRequired("Protection de l’artefact HTTP non qualifiée.",
                                    code="http_artifact_protection_unknown")
        if existing is not None:
            _require(_digest(existing) == digest, "http_destination_occupied")
        with _guard(library, manager, receipt):
            _require(witnessed() and _stamp(fd, staged.name, limit) == stamp
                     and _stamp(directory, path.name, limit) == before, "http_delivery_changed")
            if before is None:
                try:
                    publish_artifact_file(staged, path, overwrite=False, accept_identical=False)
                except FileExistsError as exc:
                    raise ProviderConfigurationError("http_destination_occupied") from exc
        return {"ok": True, "operation": "download", "source": {"type": "http"},
                "artifact": {"path": str(path), "format": inspected.media_format,
                             "drm": "none", "size": stamp[2], "sha256": digest}}
