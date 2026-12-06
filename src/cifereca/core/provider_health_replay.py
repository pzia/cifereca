"""Strict local HTTP trace transport for isolated, explicitly admitted replay.

No network transport, session discovery, automatic authentication or fallback.
The caller must supply a fresh offline parser composition; never attach this
transport to a live provider session. Unsupported captures remain unknown.
"""
from io import BytesIO
import json
from zipfile import ZipFile

import httpx

from ..http_trace import project_archived_http_zip
from .notice_consolidator_worker import projection_digest


class ReplayUnavailable(RuntimeError):
    """Closed reason; never expose URL, headers or raw capture bytes."""


_REPLAY_REFUSALS = frozenset({
    "replay_metadata", "replay_scope", "replay_incomplete", "replay_encoding",
    "replay_invalid", "replay_unmatched_request", "replay_body_limit",
    "replay_request_limit", "replay_worker", "replay_unsupported",
    "replay_source", "replay_producer", "replay_coordinates",
    "replay_projection_kind", "replay_provider_binding", "replay_observation",
    "replay_baseline", "replay_version", "replay_context_changed",
    "replay_worker_timeout", "replay_internal",
})


def _unknown_replay(reason):
    return {"outcome": "unknown", "reason":
            reason if type(reason) is str and reason in _REPLAY_REFUSALS else "replay_internal"}


def _headers(value):
    if type(value) is not list:
        raise ReplayUnavailable("replay_metadata")
    try:
        if any(type(pair) is not list or len(pair) != 2
               or any(type(part) is not str for part in pair) for pair in value):
            raise ValueError
        return tuple((name.lower().encode("latin-1"), val.encode("latin-1"))
                     for name, val in value)
    except (ValueError, UnicodeError):
        raise ReplayUnavailable("replay_metadata") from None


def _task_coverage_complete(index, evidence_ref):
    """Legacy archives retain their zero-global-omission rule.

    A new, explicitly scoped receipt is emitted only by the live capture
    producer and preserved in the authenticated vault archive. It cannot
    certify omissions within the task or reconstruct an old receipt.
    """
    omitted = index.get("omitted_exchanges")
    if type(omitted) is not int or omitted < 0:
        return False
    if "task_coverage" not in index:
        return omitted == 0
    coverage = index["task_coverage"]
    if (type(coverage) is not dict or set(coverage) != {
            "schema", "task_ref", "capture_session_ref", "omissions_at_open",
            "omissions_at_close", "recorded_exchanges", "trace_continuous"}):
        return False
    import re
    session = coverage["capture_session_ref"]
    opening, closing = coverage["omissions_at_open"], coverage["omissions_at_close"]
    count = coverage["recorded_exchanges"]
    return (coverage["schema"] == "cifereca.http-task-coverage/1"
            and coverage["task_ref"] == evidence_ref
            and type(session) is str and re.fullmatch(r"[a-f0-9]{32}", session) is not None
            and coverage["trace_continuous"] is True
            and type(opening) is int and type(closing) is int
            and 0 <= opening == closing <= omitted
            and type(count) is int and count == len(index["exchanges"]))


class CapturedReadTransport(httpx.BaseTransport):
    """One exact ordered tape, no substitutions or unrecorded HTTP calls."""

    def __init__(self, payload, *, evidence_ref, producer):
        self._cursor = 0
        self._failed = False
        self._closed = False
        if not all(type(v) is str and v for v in (evidence_ref, producer)):
            raise ReplayUnavailable("replay_scope")
        try:
            checked = project_archived_http_zip(payload, include_binary=True,
                                                source_session_ref=evidence_ref)
            with ZipFile(BytesIO(checked)) as archive:
                index = json.loads(archive.read("index.json"))
                if not index["exchanges"] or not _task_coverage_complete(index, evidence_ref):
                    raise ReplayUnavailable("replay_incomplete")
                entries = []
                for entry in index["exchanges"]:
                    req, res = entry["request"], entry["response"]
                    if (entry.get("task_ref") != evidence_ref or req.get("producer") != producer
                            or req.get("method") not in ("GET", "HEAD")
                            or entry["outcome"] != "complete"
                            or entry["request_body"]["observed_bytes"] != 0
                            or entry["response_body"]["state"] != "complete"
                            or entry["response_body"]["observed_bytes"] != entry["response_body"]["stored_bytes"]):
                        raise ReplayUnavailable("replay_incomplete")
                    headers = _headers(res["headers"])
                    # Admit only a single supported encoding and an attested
                    # representation. Never infer either from the body.
                    encodings = [v.lower().strip() for k, v in headers if k == b"content-encoding"]
                    if len(encodings) > 1 or (encodings and encodings[0] not in (b"identity", b"br", b"gzip")):
                        raise ReplayUnavailable("replay_encoding")
                    encoding = "identity"
                    if encodings == [b"br"]:
                        representation = entry["response_body"].get("representation")
                        if representation not in ("transport_bytes", "httpx_buffered_content"):
                            raise ReplayUnavailable("replay_encoding")
                        encoding = "br" if representation == "transport_bytes" else "buffered-br"
                    elif encodings == [b"gzip"]:
                        if entry["response_body"].get("representation") != "transport_bytes":
                            raise ReplayUnavailable("replay_encoding")
                        encoding = "gzip"
                    status = res["status_code"]
                    if type(status) is not int or not 100 <= status <= 599:
                        raise ReplayUnavailable("replay_metadata")
                    url = req["url"]
                    if type(url) is not str or httpx.URL(url).scheme not in ("http", "https"):
                        raise ReplayUnavailable("replay_metadata")
                    entries.append((req["method"], url, _headers(req["headers"]),
                                    status, headers, archive.read(entry["response_body"]["blob"]), encoding))
                self._entries = tuple(entries)
        except ReplayUnavailable:
            raise
        except Exception:
            raise ReplayUnavailable("replay_invalid") from None

    def handle_request(self, request):
        if self._closed or self._failed or self._cursor >= len(self._entries):
            self._failed = True
            raise ReplayUnavailable("replay_unmatched_request")
        method, url, headers, status, response_headers, body, encoding = self._entries[self._cursor]
        if encoding != "identity":
            self._failed = True
            raise ReplayUnavailable("replay_encoding")
        if (request.method != method or str(request.url) != url
                or tuple((k.lower(), v) for k, v in request.headers.raw) != headers
                or request.read() != b""):
            self._failed = True
            raise ReplayUnavailable("replay_unmatched_request")
        self._cursor += 1
        return httpx.Response(status, headers=response_headers, stream=httpx.ByteStream(body))

    def read_recorded(self, method, url):
        """Parser requests only an exact logical read, never captured credentials."""
        if self._closed or self._failed or self._cursor >= len(self._entries):
            self._failed = True
            raise ReplayUnavailable("replay_unmatched_request")
        recorded_method, recorded_url, _, status, headers, body, encoding = self._entries[self._cursor]
        if encoding != "identity":
            self._failed = True
            raise ReplayUnavailable("replay_encoding")
        if (method, url) != (recorded_method, recorded_url):
            self._failed = True
            raise ReplayUnavailable("replay_unmatched_request")
        self._cursor += 1
        # Do not reconstruct a request or expose captured credentials.
        content_types = [value for key, value in headers if key == b"content-type"]
        if len(content_types) > 1:
            self._failed = True
            raise ReplayUnavailable("replay_metadata")
        return httpx.Response(status, content=body,
                              headers=[(b"content-type", content_types[0])] if content_types else [])

    def isolated_entries(self):
        """Pass only exact read coordinates, content type and body, no headers."""
        from base64 import b64encode
        entries = []
        total = 0
        if self._closed or self._failed or self._cursor or not 1 <= len(self._entries) <= 32:
            raise ReplayUnavailable("replay_incomplete")
        for method, url, _, status, headers, body, encoding in self._entries:
            total += len(body)
            if total > 4 * 1024 * 1024:
                raise ReplayUnavailable("replay_body_limit")
            content_types = [value for key, value in headers if key == b"content-type"]
            if len(content_types) > 1:
                raise ReplayUnavailable("replay_metadata")
            content_type = content_types[0].decode("latin-1") if content_types else ""
            row = (method, url, status, content_type, b64encode(body).decode("ascii"))
            # The confined worker alone decodes compressed transport bytes.
            # The archive and its wire body are never rewritten.
            entries.append((*row, encoding) if encoding in ("br", "gzip") else row)
        return entries

    def require_complete(self):
        if self._closed or self._failed or self._cursor != len(self._entries):
            raise ReplayUnavailable("replay_incomplete")

    def close(self):
        self._closed = True
        self._entries = ()


def compare_business_projection(baseline, replayed, *, baseline_version, replay_version):
    """Compare exact bounded normalized record projections, not HTTP status.

    Inputs must be supplied by an independently qualified parser composition.
    No assertion of parser isolation or capture ownership is made here.
    """
    def normalize(rows):
        if type(rows) is not tuple or len(rows) > 10000:
            raise ValueError
        result = {}
        for row in rows:
            if (type(row) is not tuple or len(row) != 4
                    or not all(type(v) is str and len(v) <= 4096 for v in row)
                    or not row[0] or not row[1]):
                raise ValueError
            key = row[:2]
            if key in result:
                raise ValueError
            result[key] = row[2:]
        return result
    try:
        if not all(type(v) is str and v and v != "unknown"
                   for v in (baseline_version, replay_version)):
            raise ValueError
        before, after = normalize(baseline), normalize(replayed)
        if not before or not after:
            raise ValueError
    except ValueError:
        return {"outcome": "unknown"}
    return {"outcome": "equal" if before == after else "different",
            "added": len(after.keys() - before.keys()),
            "removed": len(before.keys() - after.keys()),
            "changed": sum(before[k] != after[k] for k in before.keys() & after.keys()),
            "version_changed": baseline_version != replay_version}



def _complete_loan_snapshot_rows(snapshot, account):
    from ..plugin_api.loan_inventory import LoanInventorySnapshot
    try:
        if (type(snapshot) is not LoanInventorySnapshot or snapshot.status != "success"
                or snapshot.reason_code is not None or not snapshot.observed_at or not snapshot.branches
                or any(branch.completeness != "complete" or branch.pagination_complete is not True
                       or branch.medium == "unknown" for branch in snapshot.branches)
                or (snapshot.scope.provider_id, snapshot.scope.credential_id, snapshot.scope.account_id,
                    snapshot.scope.identity_id) != (account.provider_id, account.credential_id,
                                                    account.unique_id, account.identity_id)):
            return None
        return snapshot.loans
    except (ValueError, TypeError, AttributeError):
        return None


def loan_snapshot_digest(snapshot, account):
    rows = _complete_loan_snapshot_rows(snapshot, account)
    if rows is None:
        return None
    try:
        return projection_digest(tuple((row.id, row.record_id, row.title, row.author or "")
                                       for row in rows))
    except (ValueError, TypeError, AttributeError):
        return None


def loan_inventory_digest_v1(snapshot, account):
    """Separate descriptive inventory identity, never an enriched business digest.

    Complete typed inventory and exact scope are mandatory. No dates, author,
    availability, rights or delivery claim is inferred by comparing this hash.
    """
    rows = _complete_loan_snapshot_rows(snapshot, account)
    if rows is None:
        return None
    try:
        media = {branch.medium for branch in snapshot.branches}
        if any(type(row.medium) is not str or row.medium not in ("digital", "physical")
               or row.medium not in media for row in rows):
            return None
        return projection_digest(tuple((row.id, row.record_id, row.title, row.medium)
                                       for row in rows))
    except (ValueError, TypeError, AttributeError):
        return None


def _run_isolated_replay(modules, entries, capability, *, recorded_account=None,
                         projection_kind=None):
    from pathlib import Path
    import subprocess
    import sys
    from .notice_consolidator_worker import MAX_REPLAY_REQUEST_BYTES, MAX_RESPONSE_BYTES
    envelope = {"modules": modules, "entries": entries, "capability": capability}
    if recorded_account is not None:
        envelope["recorded_account"] = recorded_account
    if projection_kind is not None:
        envelope["projection_kind"] = projection_kind
    wire = json.dumps(envelope,
                      ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(wire) > MAX_REPLAY_REQUEST_BYTES:
        raise ReplayUnavailable("replay_request_limit")
    try:
        completed = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("notice_consolidator_worker.py")),
             "--provider-health-replay"], input=wire, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=5, check=False,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, close_fds=True)
    except subprocess.TimeoutExpired:
        raise ReplayUnavailable("replay_worker_timeout") from None
    if completed.returncode or len(completed.stdout) > MAX_RESPONSE_BYTES:
        raise ReplayUnavailable("replay_worker")
    try:
        response = json.loads(completed.stdout)
    except (ValueError, UnicodeError):
        raise ReplayUnavailable("replay_worker") from None
    if type(response) is not dict or set(response) != {"ok", "result"} or response["ok"] is not True:
        raise ReplayUnavailable("replay_worker")
    result = response["result"]
    if (type(result) is not dict or set(result) != {"digest", "rows"}
            or type(result["digest"]) is not str or len(result["digest"]) != 64
            or any(c not in "0123456789abcdef" for c in result["digest"])
            or type(result["rows"]) is not int or not 0 <= result["rows"] <= 2048):
        raise ReplayUnavailable("replay_worker")
    return result


def _declared_modules(manager, record):
    import re
    from .provider_health_source import snapshot_provider_source
    service = record.service
    # Inert class data only. No provider getter or adapter invocation in Core.
    declaration = vars(type(service)).get("health_replay_modules")
    if (type(declaration) is not tuple or not 1 <= len(declaration) <= 16
            or any(type(name) is not str or re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,127}", name) is None
                   for name in declaration) or len(set(declaration)) != len(declaration)):
        raise ReplayUnavailable("replay_unsupported")
    snapshot = snapshot_provider_source(manager, record.descriptor.id)
    if snapshot is None or snapshot["version"] != record.descriptor.version:
        raise ReplayUnavailable("replay_source")
    return tuple((name, snapshot["files"][name + ".py"].decode("utf-8")) for name in declaration)


def _declared_capabilities(record):
    """Optional inert declaration; legacy installed parsers keep their ABI."""
    import re
    declaration = vars(type(record.service))
    if "health_replay_capabilities" not in declaration:
        return None
    value = declaration["health_replay_capabilities"]
    if (type(value) is not tuple or not 1 <= len(value) <= 16
            or any(type(name) is not str or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name) is None
                   for name in value) or len(set(value)) != len(value)):
        raise ReplayUnavailable("replay_unsupported")
    return value


def _declared_producer(record):
    """One exact producer of the already scope-bound observation.

    An installed provider may declare its transport's producer name when it
    differs from the descriptor ID. This is not a wildcard, scope selector,
    or permission to replay another observation. The archive's exact task,
    scope and complete ordered tape remain mandatory.
    """
    import re
    producer = vars(type(record.service)).get(
        "health_replay_producer", record.descriptor.id)
    if (type(producer) is not str
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", producer) is None):
        raise ReplayUnavailable("replay_producer")
    return producer


def _declared_coordinates(record):
    """Explicit opt-in to recorded URL coordinates inside the isolated worker."""
    value = vars(type(record.service)).get("health_replay_recorded_coordinates", False)
    if type(value) is not bool:
        raise ReplayUnavailable("replay_coordinates")
    return value


def _declared_inventory_projection(record):
    value = vars(type(record.service)).get("health_replay_loan_inventory_v1", False)
    if type(value) is not bool:
        raise ReplayUnavailable("replay_projection_kind")
    return value


def _valid_digest(value):
    return (type(value) is str and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def _published_provider_binding(manager, library, provider_id):
    """Resolve the exact published direct adapter, not an inferred manifest ID.

    Caller holds the manager lifecycle guard. Do not wait on a concurrent
    source publication while holding it, and never invoke a provider getter.
    """
    from inspect import getattr_static
    from ..providers.base import ProviderDescriptor
    from .source_context import source_context_epoch

    if type(provider_id) is not str or not provider_id:
        raise ReplayUnavailable("replay_provider_binding")
    lock = library._source_context_lock
    if not lock.acquire(blocking=False):
        raise ReplayUnavailable("replay_provider_binding")
    try:
        entry = library._attached_direct_providers.get(provider_id)
        if (library._plugin_manager is not manager
                or library._direct_provider_manager is not manager
                or library._virtual_collection_closed
                or type(entry) is not tuple or len(entry) != 3):
            raise ReplayUnavailable("replay_provider_binding")
        plugin_id, service, _ = entry
        if (type(plugin_id) is not str or not plugin_id
                or library._provider_plugin_ids.get(provider_id) != plugin_id
                or library.registry.maybe_get(provider_id) is not service):
            raise ReplayUnavailable("replay_provider_binding")
        record = manager._records.get(plugin_id)
        if (record is None or record.service is not service
                or record.descriptor.id != plugin_id
                or record.descriptor.type != "provider.library"
                or record.enabled is not True or record.state != "ready"):
            raise ReplayUnavailable("replay_provider_binding")
        descriptor = getattr_static(service, "descriptor", None)
        if type(descriptor) is not ProviderDescriptor or descriptor.id != provider_id:
            raise ReplayUnavailable("replay_provider_binding")
        return (record, entry, descriptor, record.descriptor,
                getattr(record, "package", None), source_context_epoch(library))
    finally:
        lock.release()


def _same_published_binding(before, after):
    return (before[-1] == after[-1]
            and all(a is b for a, b in zip(before[:-1], after[:-1])))


def snapshot_published_provider_source(manager, library, provider_id):
    """Export the current package with both identities, never a guessed alias."""
    from .provider_health_source import snapshot_provider_source
    try:
        with manager.hold_descriptive_lifecycle():
            binding = _published_provider_binding(manager, library, provider_id)
            plugin_id = binding[3].id
            snapshot = snapshot_provider_source(manager, plugin_id)
            if (snapshot is None or snapshot["version"] != binding[3].version
                    or not _same_published_binding(
                        binding, _published_provider_binding(manager, library, provider_id))):
                return None
            return {**snapshot, "provider_id": provider_id, "plugin_id": plugin_id}
    except Exception:
        return None


def replay_archived_observation(manager, scope, capability, evidence_ref, payload, *, library):
    """One exact historical capture, one isolated parser, no live session."""
    stage = "replay_invalid"
    try:
        checked = project_archived_http_zip(payload, include_binary=True, source_session_ref=evidence_ref)
        with ZipFile(BytesIO(checked)) as archive:
            meta = json.loads(archive.read("index.json"))["health_observation"]
        stage = "replay_observation"
        version = meta.get("version")
        if (meta.get("schema") != "cifereca.health-observation/1"
                or meta.get("capability") != capability
                or type(version) is not str or not version or version == "unknown"):
            return _unknown_replay("replay_observation")
        stage = "replay_provider_binding"
        with manager.hold_descriptive_lifecycle():
            binding = _published_provider_binding(manager, library, scope.provider_id)
            record, _, provider_descriptor, _, _, _ = binding
            service = record.service
            replay_version = record.descriptor.version
            capabilities = _declared_capabilities(record)
            if capabilities is not None and capability not in capabilities:
                return _unknown_replay("replay_unsupported")
            modules = _declared_modules(manager, record)
            producer = _declared_producer(record)
            coordinates = _declared_coordinates(record)
            inventory_supported = _declared_inventory_projection(record)
        inventory = (inventory_supported and capability == "loans"
                     and meta.get("loan_inventory_digest_v1") is not None)
        baseline = meta.get("loan_inventory_digest_v1" if inventory else "business_digest")
        if not _valid_digest(baseline):
            return _unknown_replay("replay_baseline")
        if type(replay_version) is not str or not replay_version or replay_version == "unknown":
            return _unknown_replay("replay_version")
        stage = "replay_invalid"
        tape = CapturedReadTransport(checked, evidence_ref=evidence_ref, producer=producer)
        try:
            if coordinates:
                account = scope.account_id
                if type(account) is not str or len(account) > 256:
                    return _unknown_replay("replay_coordinates")
                if account == "":
                    # Vault authorizes the exact live primary account before
                    # invoking replay. The installed descriptor must still
                    # attest the empty-borrower convention.
                    alias = provider_descriptor.existing_primary_loan_account_alias
                    if type(alias) is not str or not alias:
                        return _unknown_replay("replay_scope")
                options = {"recorded_account": account}
            else:
                options = {}
            if inventory:
                options["projection_kind"] = "loan_inventory_v1"
            stage = "replay_worker"
            actual = _run_isolated_replay(modules, tape.isolated_entries(), capability, **options)
        finally:
            tape.close()
        stage = "replay_context_changed"
        with manager.hold_descriptive_lifecycle():
            after = _published_provider_binding(manager, library, scope.provider_id)
            current = after[0]
            if (not _same_published_binding(binding, after)
                    or current.service is not service
                    or current.descriptor.version != replay_version
                    or _declared_capabilities(current) != capabilities
                    or _declared_modules(manager, current) != modules
                    or _declared_producer(current) != producer
                    or _declared_coordinates(current) != coordinates
                    or _declared_inventory_projection(current) != inventory_supported):
                return _unknown_replay("replay_context_changed")
        stage = "replay_internal"
        equal = actual["digest"] == baseline
        if inventory:
            return {"outcome": "inventory_equal" if equal else "inventory_different",
                    "projection": "loan_inventory_v1",
                    "observed_version": version, "replay_version": replay_version,
                    "rows": actual["rows"]}
        return {"outcome": "equal" if equal else "different",
                "observed_version": version, "replay_version": replay_version,
                "rows": actual["rows"], "empty_attested": actual["rows"] == 0}
    except ReplayUnavailable as exc:
        # A closed Core code only; arbitrary exception text is never published.
        if stage == "replay_context_changed":
            return _unknown_replay(stage)
        return _unknown_replay(exc.args[0] if len(exc.args) == 1 else None)
    except Exception:
        return _unknown_replay(stage)
