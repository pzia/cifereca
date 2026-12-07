"""Compose already-authorized local evidence for the agents dossier (#8658).

This internal composition step has no collection, filesystem or network
access. Producers still own scope, admission, consent and freshness; callers
must bind the resulting bytes and destination to their explicit export review.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from secrets import token_hex
from threading import Lock
from zipfile import ZipFile

from .capture_export import build_capture_zip, write_capture_zip
from .capture_vault import VaultError

_SECTIONS = frozenset({
    "data", "journal", "captures", "context", "versions", "configuration",
    "source", "contracts", "reproduction",
})
_COVERAGE = frozenset({"available", "partial", "empty", "unavailable", "not_authorized"})
_WITH_MEMBERS = frozenset({"available", "partial"})
_README = (
    "Cifereca — dossier agents privé.\n"
    "Contient exclusivement les sections sélectionnées fournies par les producteurs.\n"
    "Le manifeste indique leur couverture déclarée et les empreintes des fichiers.\n"
    "Une couverture partielle ou indisponible ne prouve pas l'absence de données.\n"
    "Les empreintes vérifient les octets, pas l'identité ni la causalité.\n"
    "Le journal brut, si sélectionné, est global (toutes les identités), pas filtré par compte.\n"
    "L'archive HTTP manuelle choisie est globale et ne couvre que les échanges instrumentés.\n"
    "La configuration couvre les réglages Diagnostics sélectionnés. Les notes de reproduction sont déclaratives.\n"
    "PERF, si sélectionné, est un rapport borné du processus courant, pas un historique exhaustif ni une mesure de RSS pic.\n"
    "Les statistiques passives sont distinctes : compteurs de couvertures et timings UI existants, sans nouvelle collecte.\n"
    "Source couvre seulement des fichiers locaux installés du Core observabilité ; les octets sur disque ne prouvent pas le code chargé.\n"
    "Les données peuvent contenir des credentials : vérifier avant tout partage.\n"
    "Aucun téléchargement, rejeu ou transfert n'est effectué par la composition.\n"
).encode("utf-8")


def compose_agent_dossier(
    selected: tuple[str, ...], sections: dict[str, tuple[str, dict[str, bytes]]],
    *, max_bytes: int,
) -> bytes:
    """Compose exactly the selected sections, with explicit producer coverage.

    Each section is (coverage, relative member bytes). The caller supplies only
    authorized snapshots, including explicit empty/unavailable/refused markers.
    No unselected data is accepted. Original member bytes are unchanged, under
    section namespaces; existing producer manifests are kept as members.
    """
    if (type(max_bytes) is not int or max_bytes <= 0
            or type(selected) is not tuple or not 1 <= len(selected) <= len(_SECTIONS)
            or any(type(name) is not str or name not in _SECTIONS for name in selected)
            or len(set(selected)) != len(selected)
            or type(sections) is not dict or len(sections) != len(selected)
            or any(type(name) is not str for name in sections)
            or set(sections) != set(selected)):
        raise VaultError("agent_dossier_invalid")
    members: dict[str, bytes] = {}
    rows = []
    raw_bytes = 0
    for name in sorted(selected):
        section = sections[name]
        if type(section) is not tuple or len(section) != 2:
            raise VaultError("agent_dossier_invalid")
        coverage, payloads = section
        if (type(coverage) is not str or coverage not in _COVERAGE
                or type(payloads) is not dict
                or (coverage in _WITH_MEMBERS) != bool(payloads)):
            raise VaultError("agent_dossier_invalid")
        if len(members) + len(payloads) > 4094:
            raise VaultError("private_zip_limit")
        paths = []
        for path, body in payloads.items():
            if (type(path) is not str or not path or len(path) > 512
                    or type(body) is not bytes):
                raise VaultError("agent_dossier_invalid")
            target = f"sections/{name}/{path}"
            if len(target) > 512:
                raise VaultError("agent_dossier_invalid")
            raw_bytes += len(body)
            if raw_bytes > max_bytes * 4:
                raise VaultError("private_zip_limit")
            members[target] = body
            paths.append(target)
        rows.append((name, coverage, paths))
    manifest = {
        "schema": "cifereca.agent-dossier/1",
        "sections": [
            {"id": name, "coverage": coverage, "members": [
                {"path": path, "bytes": len(members[path]),
                 "sha256": sha256(members[path]).hexdigest()}
                for path in sorted(paths)
            ]}
            for name, coverage, paths in rows
        ],
        "not_selected": sorted(_SECTIONS - set(selected)),
        "coverage_authority": "producer_declared",
    }
    members["manifest.json"] = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    members["README.txt"] = _README
    return build_capture_zip(members, max_bytes=max_bytes)


def _require_current(is_current) -> None:
    """A trusted producer guard must attest the exact monotonic generation."""
    try:
        current = is_current()
    except Exception:
        current = False
    if current is not True:
        raise VaultError("agent_dossier_stale")


class _AgentDossierPlan:
    """Single-use local publication of the exact reviewed bytes and path.

    This is internal to Core, not a permission grant or plugin ABI. The
    caller owns producer admission, monotonic scope epochs and cancellation.
    Revoke on selection/context/destination changes or UI disposal. The
    commit admission and revoke share a lock. Admission is the explicit
    cancellation boundary, not the filesystem link or a transaction over
    all producer state. No owner callback or filesystem I/O holds this lock.
    """

    def __init__(self, payload, destination, max_bytes, is_current, commit_guard):
        self._payload = payload
        self._destination = destination
        self._max_bytes = max_bytes
        self._is_current = is_current
        self._commit_guard = commit_guard
        self._committed = False
        self._sha256 = sha256(payload).hexdigest()
        self._review_id = token_hex(32)
        self._lock = Lock()
        self._reviewed = False
        self._used = False
        self._revoked = False

    def _check_current(self):
        with self._lock:
            if self._revoked:
                raise VaultError("agent_dossier_stale")
        try:
            _require_current(self._is_current)
        except VaultError:
            self.revoke()
            raise
        with self._lock:
            if self._revoked:
                raise VaultError("agent_dossier_stale")

    def revoke(self):
        """Return True if cancellation wins; False after commit admission."""
        with self._lock:
            if self._committed:
                return False
            self._revoked = True
            self._payload = None
            return True

    def _admit_commit(self):
        # Called on the trusted owner when there is one. Revocation and
        # admission are mutually exclusive; no I/O or callbacks in the lock.
        with self._lock:
            if self._revoked or not self._used or self._committed:
                return False
            self._committed = True
            return True

    def _commit(self):
        self._check_current()
        _require_current(lambda: self._commit_guard(self._admit_commit))
        with self._lock:
            if not self._committed:
                raise VaultError("agent_dossier_stale")

    def review(self) -> dict:
        """Return a fresh manifest from the frozen ZIP, never a second snapshot."""
        self._check_current()
        with self._lock:
            if self._revoked or self._used or self._payload is None:
                raise VaultError("agent_dossier_stale")
            with ZipFile(BytesIO(self._payload)) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            self._reviewed = True
            return {
                "review_id": self._review_id,
                "destination": str(self._destination),
                "sha256": self._sha256,
                "bytes": len(self._payload),
                "manifest": manifest,
                "warning": _README.decode("utf-8"),
            }

    def publish(self, *, review_id: str, destination: str, sha256_hex: str,
                confirmed: bool = False) -> int:
        """Consume an exact review once, including on failure or cancellation."""
        self._check_current()
        with self._lock:
            if self._revoked or self._used or self._payload is None:
                raise VaultError("agent_dossier_stale")
            if (not self._reviewed or confirmed is not True
                    or type(review_id) is not str or review_id != self._review_id
                    or type(destination) is not str or destination != str(self._destination)
                    or type(sha256_hex) is not str or sha256_hex != self._sha256):
                raise VaultError("agent_dossier_confirmation_required")
            payload = self._payload
            self._payload = None
            self._used = True
        self._check_current()
        return write_capture_zip(
            self._destination, payload, confirmed=True, max_bytes=self._max_bytes,
            before_publish=self._commit,
        )


def prepare_agent_dossier(
    selected: tuple[str, ...], sections: dict[str, tuple[str, dict[str, bytes]]],
    *, destination: Path, max_bytes: int, is_current,
    commit_guard=None,
) -> _AgentDossierPlan:
    """Prepare without writing; bind the exact local destination before review."""
    if (not isinstance(destination, Path) or not destination.is_absolute()
            or destination.suffix.lower() != ".zip" or ".." in destination.parts):
        raise VaultError("private_zip_destination")
    _require_current(is_current)
    payload = compose_agent_dossier(selected, sections, max_bytes=max_bytes)
    _require_current(is_current)
    if commit_guard is None:
        commit_guard = lambda admit: is_current() is True and admit()
    return _AgentDossierPlan(payload, destination, max_bytes, is_current, commit_guard)


_INSTALLED_SECTIONS = frozenset({"versions", "contracts", "source"})
_INSTALLED_MAX_BYTES = 2 * 1024 * 1024


def _installed_sections(selected, is_current):
    sections = {}
    for name in selected:
        _require_current(is_current)
        if name == "versions":
            from ..startup_revision import build_identity

            identity = build_identity()
            sections[name] = (
                "available" if identity["status"] == "known" else "partial",
                {"build-identity.json": json.dumps(identity, ensure_ascii=False,
                    sort_keys=True, allow_nan=False).encode("utf-8")},
            )
        elif name == "source":
            from .capture_devkit import diagnostics_source_kit

            kit = diagnostics_source_kit()
            sections[name] = ("partial", kit) if kit else ("unavailable", {})
        else:
            from .capture_devkit import core_contract_kit

            try:
                kit = core_contract_kit()
            except VaultError:
                sections[name] = ("unavailable", {})
            else:
                sections[name] = ("available", kit)
    return sections


def prepare_installed_agent_dossier(
    selected: tuple[str, ...], *, destination: Path, is_current,
) -> _AgentDossierPlan:
    """Use only explicitly selected, installed Core metadata, kit and local source.

    No runtime, profile, journal or capture access. Coverage refers to these
    producers only; unknown build provenance is partial, not a known SHA.
    The public kit already documents its own omissions and source authority.
    """
    if (type(selected) is not tuple or not selected
            or any(type(name) is not str or name not in _INSTALLED_SECTIONS
                   for name in selected) or len(set(selected)) != len(selected)):
        raise VaultError("agent_dossier_invalid")
    if (not isinstance(destination, Path) or not destination.is_absolute()
            or destination.suffix.lower() != ".zip" or ".." in destination.parts):
        raise VaultError("private_zip_destination")
    sections = _installed_sections(selected, is_current)
    return prepare_agent_dossier(selected, sections, destination=destination,
                                 max_bytes=_INSTALLED_MAX_BYTES, is_current=is_current)


def export_installed_agent_dossier_cli(selected: tuple[str, ...], destination: Path) -> int:
    """Review local evidence without starting the Core or activating plugins."""
    plan = None
    active = True
    try:
        destination = destination.absolute()
        if "journal" in selected:
            from ..paths import log_file
            from .diagnostic_journal import export_raw_journal

            chosen = select_agent_dossier_sections(
                ("versions", "contracts", "source", "journal"), selected=selected,
            )
            if input(
                "Le journal brut est global (toutes les identités) et peut contenir des credentials. "
                "Saisir JOURNAL pour autoriser sa lecture locale : "
            ) != "JOURNAL":
                print('{"status":"cancelled"}')
                return 2
            plan = prepare_runtime_agent_dossier(
                authorized=chosen, selected=chosen, destination=destination,
                is_current=lambda: active, global_journal_authorized=True,
                source_authorized="source" in chosen,
                read_global_journal=lambda: export_raw_journal(log_file(create=False)),
            )
        else:
            plan = prepare_installed_agent_dossier(
                selected, destination=destination, is_current=lambda: active,
            )
        review = plan.review()
        print(json.dumps(review, ensure_ascii=True, sort_keys=True, indent=2))
        # The random review ID binds the response to this invocation, even
        # if a previous dossier happened to have identical archive bytes.
        if input("Confirmer en saisissant le review_id affiché (sinon annulation) : ") != review["review_id"]:
            print('{"status":"cancelled"}')
            return 2
        size = plan.publish(review_id=review["review_id"],
                            destination=review["destination"],
                            sha256_hex=review["sha256"], confirmed=True)
        print(json.dumps({"status": "exported", "bytes": size, "sha256": review["sha256"]}))
        return 0
    except (EOFError, KeyboardInterrupt):
        print('\n{"status":"cancelled"}')
        return 2
    except (VaultError, OSError, ValueError, KeyError, TypeError):
        print('{"status":"failed","code":"agent_dossier_export_failed"}')
        return 2
    finally:
        active = False
        if plan is not None:
            plan.revoke()


_RUNTIME_SECTIONS = _INSTALLED_SECTIONS | {"context", "journal", "captures", "configuration", "reproduction", "data"}
_RUNTIME_MAX_BYTES = 16 * 1024 * 1024
_MAX_REPRODUCTION_BYTES = 16 * 1024
_CAPTURE_ID = re.compile(r"[0-9a-f]{32}\Z")
_PRESETS = {
    "technical": frozenset({"versions", "contracts", "context", "source"}),
    "investigation": frozenset({"context", "journal", "versions"}),
    "all": _RUNTIME_SECTIONS,
}


def select_agent_dossier_sections(authorized: tuple[str, ...], *,
                                  selected=None, preset=None) -> tuple[str, ...]:
    """Only a trusted caller supplies authorization; presets never grant it."""
    def valid(names):
        return (type(names) is tuple
                and all(type(name) is str and name in _RUNTIME_SECTIONS for name in names)
                and len(set(names)) == len(names))

    if not valid(authorized) or (selected is None) == (preset is None):
        raise VaultError("agent_dossier_invalid")
    allowed = frozenset(authorized)
    if preset is not None:
        if type(preset) is not str or preset not in _PRESETS:
            raise VaultError("agent_dossier_invalid")
        chosen = allowed & _PRESETS[preset]
    else:
        if not valid(selected) or not set(selected) <= allowed:
            raise VaultError("agent_dossier_invalid")
        chosen = selected
    if not chosen:
        raise VaultError("agent_dossier_invalid")
    return tuple(sorted(chosen))


def _status_snapshot(status, identity_id):
    from ..plugin_api.status import STATUS_CONTRACT, StatusSnapshot

    try:
        snapshot = status.snapshot(identity_id)
    except Exception:
        raise VaultError("agent_dossier_stale") from None
    if snapshot is None:
        return None
    if (type(snapshot) is not StatusSnapshot or snapshot.schema != STATUS_CONTRACT
            or snapshot.identity_id != identity_id
            or type(snapshot.capabilities) is not tuple or len(snapshot.capabilities) > 263
            or type(snapshot.transitions) is not tuple or len(snapshot.transitions) > 256
            or type(snapshot.truncated) is not bool
            or type(snapshot.generation) is not tuple or len(snapshot.generation) != 5
            or type(snapshot.generation[0]) is not str or not snapshot.generation[0]
            or any(type(epoch) is not int or epoch < 0 for epoch in snapshot.generation[1:])
            or any(row.scope is not None and row.scope.identity_id not in ("", identity_id)
                   for row in (*snapshot.capabilities, *snapshot.transitions))):
        raise VaultError("agent_dossier_stale")
    return snapshot


def _status_json_value(value):
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return value.isoformat()
    raise TypeError("invalid status value")


def _journal_section(read_global_journal):
    # The canonical raw export is global, never an identity/account filter.
    try:
        raw = read_global_journal()
    except ValueError as exc:
        if str(exc) in ("journal_empty", "journal_export_limit"):
            return "unavailable", {}
        raise VaultError("agent_dossier_journal_invalid") from None
    if type(raw) is not bytes or not 0 < len(raw) <= 12_000_000:
        raise VaultError("agent_dossier_journal_invalid")
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        raise VaultError("agent_dossier_journal_invalid") from None
    if (type(doc) is not dict or doc.get("format") != "cifereca-raw-journal-events"
            or type(doc.get("schema_version")) is not int or doc["schema_version"] != 1
            or doc.get("atomic") is not False or doc.get("coverage") not in ("available", "partial")
            or type(doc.get("events")) is not list or len(doc["events"]) > 50_000
            or type(doc.get("rotation_gaps")) is not list
            or type(doc.get("active_log_missing")) is not bool):
        raise VaultError("agent_dossier_journal_invalid")
    # Preserve the producer bytes, including every observed value and gap.
    coverage = "partial" if doc["rotation_gaps"] or doc["active_log_missing"] else doc["coverage"]
    return coverage, {"global-retained-journal.json": raw}


def _performance_section(read_performance):
    """Freeze one bounded, process-local report, not a complete history."""
    if not callable(read_performance):
        return "unavailable", {}
    try:
        report = read_performance()
        if (type(report) is not dict
                or report.get("schema") != "cifereca.performance.phases/1"
                or type(report.get("detailed_capture_enabled")) is not bool
                or report.get("remote_upload") is not False):
            return "unavailable", {}
        data = json.dumps(report, ensure_ascii=False, allow_nan=False,
                          indent=2).encode("utf-8")
        if len(data) > 1_000_000:
            return "unavailable", {}
    except Exception:
        return "unavailable", {}
    return "partial", {"performance.json": data}


def _passive_statistics_section(read_passive_statistics):
    """Freeze a separate, bounded passive snapshot without changing PERF v1."""
    if not callable(read_passive_statistics):
        return {}
    from .passive_diagnostic_statistics import passive_statistics_bytes

    try:
        data = passive_statistics_bytes(read_passive_statistics())
    except Exception:
        return {}
    return {"passive-statistics.json": data} if data is not None else {}


def _manual_http_capture_section(vault, capture_id, *, include_binary):
    from ..http_trace import project_archived_http_zip
    from ..plugin_api.capture_vault import CaptureScope, CaptureSummary, CapturedSession

    scope = CaptureScope()
    row = vault.read(scope, capture_id)
    if (type(row) is not CapturedSession or type(row.summary) is not CaptureSummary
            or row.summary.capture_id != capture_id or row.summary.scope != scope
            or row.summary.state != "completed" or type(row.payload) is not bytes
            or type(row.summary.payload_bytes) is not int
            or not 0 < len(row.payload) == row.summary.payload_bytes <= _RUNTIME_MAX_BYTES):
        raise VaultError("agent_dossier_capture_invalid")
    try:
        payload = project_archived_http_zip(
            row.payload, include_binary=include_binary, source_session_ref=row.summary.source_session_ref,
        )
    except Exception:
        raise VaultError("agent_dossier_capture_invalid") from None
    return "partial", {"manual-http-archive.zip": payload}


def _diagnostics_configuration_section(config):
    from ..http_trace import http_capture_include_binary
    from ..logging_utils import diagnostics_level
    from .capture_vault_service import DEFAULT_RETENTION_DAYS, DEFAULT_VOLUME_BYTES, validate_retention_policy

    if not callable(getattr(config, "get", None)):
        return "unavailable", {}
    try:
        days, volume = validate_retention_policy(
            config.get("diagnostics.capture_retention_days", DEFAULT_RETENTION_DAYS),
            config.get("diagnostics.capture_retention_bytes", DEFAULT_VOLUME_BYTES),
        )
        snapshot = {
            "schema": "cifereca.diagnostics-settings/1",
            "diagnostics_level_effective": diagnostics_level(),
            "http_capture_include_binary_configured": http_capture_include_binary(config),
            "capture_retention_days": days,
            "capture_retention_bytes": volume,
        }
    except Exception:
        return "unavailable", {}
    return "partial", {"diagnostics-settings.json": json.dumps(snapshot, sort_keys=True).encode("utf-8")}


def _reproduction_section(notes):
    if type(notes) is not str or len(notes) > _MAX_REPRODUCTION_BYTES or not notes.strip() or "\x00" in notes:
        raise VaultError("agent_dossier_reproduction_invalid")
    try:
        payload = notes.encode("utf-8")
    except UnicodeError:
        raise VaultError("agent_dossier_reproduction_invalid") from None
    if len(payload) > _MAX_REPRODUCTION_BYTES:
        raise VaultError("agent_dossier_reproduction_invalid")
    return "partial", {"user-notes.txt": payload}


def prepare_runtime_agent_dossier(
    *, authorized: tuple[str, ...], destination: Path, is_current,
    selected=None, preset=None, identity_id=None, identity_wide_authorized=False,
    global_journal_authorized=False, status=None, diagnostics=None, read_global_journal=None,
    manual_http_capture_id=None, capture_vault=None,
    configuration=None, reproduction_notes=None,
    performance_authorized=False, read_performance=None, read_passive_statistics=None,
    source_authorized=False, commit_guard=None,
) -> _AgentDossierPlan:
    """Compose through existing passive Core ports, not a new collector.

    Internal trusted caller must admit the selection before calling, with a
    monotonic view/authorization guard. Status is identity-wide (not an account
    view); the raw journal is GLOBAL. Neither grant follows from the other.
    Presets expand only the explicitly admitted set. No Core startup, active
    check, capture, replay, history fetch or transfer occurs here.
    """
    if (not isinstance(destination, Path) or not destination.is_absolute()
            or destination.suffix.lower() != ".zip" or ".." in destination.parts):
        raise VaultError("private_zip_destination")
    chosen = select_agent_dossier_sections(authorized, selected=selected, preset=preset)
    if ("context" in chosen and (identity_wide_authorized is not True
            or type(identity_id) is not str or not identity_id or status is None)):
        raise VaultError("agent_dossier_invalid_scope")
    if "journal" in chosen:
        if global_journal_authorized is not True:
            raise VaultError("agent_dossier_invalid_scope")
        if read_global_journal is None:
            read_global_journal = getattr(diagnostics, "export_raw_journal", None)
        if not callable(read_global_journal):
            raise VaultError("agent_dossier_invalid_scope")
    if "source" in chosen and source_authorized is not True:
        raise VaultError("agent_dossier_invalid_scope")
    if "data" in chosen and performance_authorized is not True:
        raise VaultError("agent_dossier_invalid_scope")
    if "captures" in chosen and (type(manual_http_capture_id) is not str
            or _CAPTURE_ID.fullmatch(manual_http_capture_id) is None or capture_vault is None):
        raise VaultError("agent_dossier_invalid_scope")
    _require_current(is_current)
    generation = None
    sections = {}
    if "reproduction" in chosen:
        sections["reproduction"] = _reproduction_section(reproduction_notes)
    if "configuration" in chosen:
        sections["configuration"] = _diagnostics_configuration_section(configuration)
        _require_current(is_current)
    trace = None
    if "captures" in chosen:
        from ..http_trace import HTTP_TRACE

        trace = HTTP_TRACE
        binary_policy = trace.binary_policy()
    if "context" in chosen:
        snapshot = _status_snapshot(status, identity_id)
        if snapshot is None:
            sections["context"] = ("unavailable", {})
        else:
            generation = snapshot.generation
            coverage = "partial" if (snapshot.truncated or not snapshot.capabilities
                    or any(row.coverage == "unverified" for row in snapshot.capabilities)) else "available"
            sections["context"] = (coverage, {"identity-status.json": json.dumps(
                asdict(snapshot), default=_status_json_value, ensure_ascii=False,
                allow_nan=False, sort_keys=True).encode("utf-8")})

    # Trusted CoreStatus has a generation-only check. Older ports retain
    # the full snapshot fallback; never silently accept an unknown epoch.
    generation_current = getattr(status, "generation_current", None) if generation is not None else None

    def same_generation():
        if generation is None:
            return True
        if callable(generation_current):
            return generation_current(identity_id, generation) is True
        latest = _status_snapshot(status, identity_id)
        return latest is not None and latest.generation == generation

    def binary_policy_current():
        return trace is None or trace.binary_policy() == binary_policy

    def current():
        return is_current() is True and same_generation() and binary_policy_current() and is_current() is True

    def commit(admit):
        # For real CoreStatus recheck the cheap producer generation on the
        # owner at admission too. Never perform a full snapshot on GTK here.
        def final():
            return ((not callable(generation_current) or same_generation())
                    and binary_policy_current() and admit())
        if commit_guard is None:
            return is_current() is True and final()
        return commit_guard(final)

    # The frozen payload does not follow subsequent observations within the
    # same authorization generation; their timestamps remain the original ones.
    _require_current(current)
    if "journal" in chosen:
        sections["journal"] = _journal_section(read_global_journal)
    if "data" in chosen:
        _require_current(current)
        _, members = _performance_section(read_performance)
        _require_current(current)
        members.update(_passive_statistics_section(read_passive_statistics))
        _require_current(current)
        sections["data"] = ("partial", members) if members else ("unavailable", {})
    if "captures" in chosen:
        _require_current(current)
        sections["captures"] = _manual_http_capture_section(
            capture_vault, manual_http_capture_id, include_binary=binary_policy[0],
        )
    _require_current(current)
    sections.update(_installed_sections(tuple(name for name in chosen if name in _INSTALLED_SECTIONS), current))
    return prepare_agent_dossier(chosen, sections, destination=destination,
                                 max_bytes=_RUNTIME_MAX_BYTES, is_current=current, commit_guard=commit)
