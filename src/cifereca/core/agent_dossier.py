"""Compose already-authorized local evidence for the agents dossier (#8658).

This internal composition step has no collection, filesystem or network
access. Producers still own scope, admission, consent and freshness; callers
must bind the resulting bytes and destination to their explicit export review.
"""
from __future__ import annotations

from hashlib import sha256
import json

from .capture_export import build_capture_zip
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
