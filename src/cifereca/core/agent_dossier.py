"""Compose already-authorized local evidence for the agents dossier (#8658).

This internal composition step has no collection, filesystem or network
access. Producers still own scope, admission, consent and freshness; callers
must bind the resulting bytes and destination to their explicit export review.
"""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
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
    last guard check is immediately before exclusive publication, as for
    other capture writers; it is not a transaction over producer state.
    """

    def __init__(self, payload, destination, max_bytes, is_current):
        self._payload = payload
        self._destination = destination
        self._max_bytes = max_bytes
        self._is_current = is_current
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
        """Discard unconsumed evidence and prevent any subsequent publication."""
        with self._lock:
            self._revoked = True
            self._payload = None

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
            before_publish=self._check_current,
        )


def prepare_agent_dossier(
    selected: tuple[str, ...], sections: dict[str, tuple[str, dict[str, bytes]]],
    *, destination: Path, max_bytes: int, is_current,
) -> _AgentDossierPlan:
    """Prepare without writing; bind the exact local destination before review."""
    if (not isinstance(destination, Path) or not destination.is_absolute()
            or destination.suffix.lower() != ".zip" or ".." in destination.parts):
        raise VaultError("private_zip_destination")
    _require_current(is_current)
    payload = compose_agent_dossier(selected, sections, max_bytes=max_bytes)
    _require_current(is_current)
    return _AgentDossierPlan(payload, destination, max_bytes, is_current)


_INSTALLED_SECTIONS = frozenset({"versions", "contracts"})
_INSTALLED_MAX_BYTES = 2 * 1024 * 1024


def prepare_installed_agent_dossier(
    selected: tuple[str, ...], *, destination: Path, is_current,
) -> _AgentDossierPlan:
    """Use only explicitly selected, installed Core metadata and public kit.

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
        else:
            from .capture_devkit import core_contract_kit

            try:
                kit = core_contract_kit()
            except VaultError:
                sections[name] = ("unavailable", {})
            else:
                sections[name] = ("available", kit)
    return prepare_agent_dossier(selected, sections, destination=destination,
                                 max_bytes=_INSTALLED_MAX_BYTES, is_current=is_current)


def export_installed_agent_dossier_cli(selected: tuple[str, ...], destination: Path) -> int:
    """Review a local installed-metadata export and obtain fresh confirmation."""
    plan = None
    active = True
    try:
        destination = destination.absolute()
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
