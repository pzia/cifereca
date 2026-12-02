"""P1 #6168: attest a local book-to-cover source independently from N3 bytes.

Only Core's library projection, AFTER local_book_path() admitted the exact
owner's Artifact+Placement, may publish this packet. GUI can convert it to
a DocumentCoverService snapshot, but cannot infer a Placement from a title,
ISBN, matching URL, shared hash or foreign descriptive metadata.

The packet is private to the scoped owner projection. The global Library
read-only adapter must never carry it across identities.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re
from typing import Mapping

from .book_cover_projection import CoverDocumentScope
from .covers import CoverCandidate, candidate
from .epub_cover_source import (
    AttestedEmbeddedCover, project_exact_embedded_cover,
)

_SHA = re.compile(r"[a-f0-9]{64}\Z")
_MAX_PUBLIC_CANDIDATES = 256


@dataclass(frozen=True, slots=True)
class VerifiedLocalCoverEvidence:
    """One exact Core placement and its documentary, not physical, sources.

    The embedded resource has source_revision=0 as a neutral producer packet:
    the owning N2 adapter issues a monotonically increasing generation when
    evidence changes. Image/ZIP member are Core-inspected Artifact facts.
    """

    scope: CoverDocumentScope
    artifact_sha256: str
    verified_path: Path
    candidates: tuple[CoverCandidate, ...]
    embedded: AttestedEmbeddedCover | None
    # Private, Core-owned OriginLink coordinates, never supplied by a provider DTO.
    canonical_sources: tuple[tuple[str, str, str, str, str], ...] = ()


def project_verified_local_cover_evidence(
    *,
    identity_id: str,
    book_key: str,
    artifact_id: str,
    placement_id: str,
    artifact_sha256: str,
    artifact_metadata: Mapping[str, object],
    verified_path: Path,
    candidates: tuple[CoverCandidate, ...] = (),
) -> VerifiedLocalCoverEvidence | None:
    """Build N1 evidence from the ALREADY-openable Core Placement.

    verified_path must be the result of Core.local_book_path for the
    same identity and placement. This pure function is not that admission
    check: a caller cannot use it to grant filesystem or borrower rights.
    The Core library projection holds the path proof before invoking it.
    """
    if (type(identity_id) is not str or not identity_id
            or type(book_key) is not str or not book_key
            or type(artifact_id) is not str or not artifact_id
            or type(placement_id) is not str or not placement_id
            or type(artifact_sha256) is not str
            or _SHA.fullmatch(artifact_sha256) is None
            or type(artifact_metadata) is not dict
            or not isinstance(verified_path, Path)
            or not verified_path.is_absolute()
            or type(candidates) is not tuple
            or len(candidates) > _MAX_PUBLIC_CANDIDATES):
        return None
    if (artifact_id.startswith("sha256:")
            and artifact_id[7:] != artifact_sha256):
        return None
    try:
        scope = CoverDocumentScope(
            kind="placement", identity_id=identity_id,
            source_key=book_key, artifact_id=artifact_id,
            placement_id=placement_id,
        )
    except ValueError:
        return None

    public: list[CoverCandidate] = []
    for proof in candidates:
        if type(proof) is not CoverCandidate or proof.tier not in ("origin", "catalog"):
            return None
        checked = candidate(
            proof.url, tier=proof.tier, source=proof.source,
            evidence_id=proof.evidence_id,
            evidence_strength=proof.evidence_strength,
        )
        if checked != proof:
            return None
        if proof not in public:
            public.append(proof)

    embedded = None
    if verified_path.suffix.lower() in (".epub", ".kepub"):
        embedded = project_exact_embedded_cover(
            scope, revision=0, artifact_sha256=artifact_sha256,
            artifact_metadata=dict(artifact_metadata),
        )
    if embedded is None and not public:
        return None
    return VerifiedLocalCoverEvidence(
        scope=scope, artifact_sha256=artifact_sha256,
        verified_path=verified_path, candidates=tuple(public),
        embedded=embedded,
    )


def _source_coordinates(value):
    """Exact owner/provider/credential/account/edition; no display aliases."""
    return (
        type(value) is tuple and len(value) == 5
        and all(type(part) is str and len(part) <= 512 for part in value)
        and all(value[index] for index in (0, 1, 2, 4))
        and all(not part or part.isprintable() for part in value)
    )


def _row_facts(row, owner):
    if (type(row) is not dict or row.get("local") is not True
            or row.get("identity_id") != owner
            or row.get("_library_view_owner") not in (None, owner)):
        return None
    facts = row.get("_exact_local_cover_evidence")
    if type(facts) is not VerifiedLocalCoverEvidence:
        return None
    scope = facts.scope
    if (scope.kind != "placement" or scope.identity_id != owner
            or scope.source_key != row.get("key")
            or scope.artifact_id != row.get("artifact_id")
            or scope.placement_id != row.get("placement_id")):
        return None
    return facts


def bind_canonical_local_cover_sources(rows, aliases, *, identity_id):
    """Enrich only the existing private, admitted Placement packet.

    aliases comes exclusively from the verified OriginLink query. Each
    five-coordinate source is mapped to ALL (row key, Artifact) pairs,
    across reference kinds. Ambiguity is a denial, not first-wins.
    """
    if type(identity_id) is not str or not identity_id:
        return
    by_row = {}
    for coordinates, targets in aliases.items():
        if (not _source_coordinates(coordinates)
                or coordinates[0] != identity_id or len(targets) != 1):
            continue
        key, artifact_id = next(iter(targets))
        row = rows.get(key)
        facts = _row_facts(row, identity_id)
        if facts is None or facts.scope.artifact_id != artifact_id:
            continue
        by_row.setdefault(key, []).append(coordinates)
    for key, sources in by_row.items():
        # Fail closed for excessive aliases. The existing private packet is
        # retained for local views; no extra right is created by this step.
        if len(sources) <= 128:
            facts = _row_facts(rows[key], identity_id)
            rows[key]["_exact_local_cover_evidence"] = replace(
                facts, canonical_sources=tuple(sorted(sources)),
            )


def exact_canonical_local_cover(coordinates, rows):
    """Resolve only a current owner-scoped projection supplied by a caller.

    This is not a rights check or a cache read. A GUI caller must separately
    verify its live occurrence and projection epochs before each bind.
    """
    if (not _source_coordinates(coordinates)
            or type(rows) not in (tuple, list) or len(rows) > 10000):
        return None
    selected = None
    for row in rows:
        facts = _row_facts(row, coordinates[0])
        if (facts is None or type(facts.canonical_sources) is not tuple
                or len(facts.canonical_sources) > 128
                or coordinates not in facts.canonical_sources):
            continue
        if selected is not None:
            return None
        selected = facts
    return selected


__all__ = [
    "VerifiedLocalCoverEvidence", "project_verified_local_cover_evidence",
    "bind_canonical_local_cover_sources", "exact_canonical_local_cover",
]
