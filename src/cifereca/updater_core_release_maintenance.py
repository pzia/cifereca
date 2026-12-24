"""P0 #5069: supervised cleanup of existing Core releases without deploying.

The exact read-only retention plan grants a bounded allowlist to the existing
post-commit _gc implementation; no parallel release GC algorithm is created.
"""
from __future__ import annotations

from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time

from .updater_retention_inventory import (
    _name_id, _release_transaction_record, inspect_core_transaction_history,
)

_SHA = re.compile(r"[a-f0-9]{64}\Z")
_SCHEMA = "cifereca.updater.core-release-maintenance/1"
_ALLOWED_BLOCKERS = {"partial_store_coverage", "inventory_only_no_gc_implementation"}


def _plan(root: Path, *, now: float, keep: int, strict_24h: bool = False) -> tuple[tuple[str, ...], str]:
    from . import updater
    report = inspect_core_transaction_history(root, now=now, **({"strict_24h": True} if strict_24h else {}))
    allowed = _ALLOWED_BLOCKERS | ({"release_ownership_unqualified"} if strict_24h else set())
    plan = report.get("plan")
    if (set(report.get("blockers", ())) - allowed
            or type(plan) is not dict or type(plan.get("objects")) is not list):
        raise ValueError("core_release_gc_inventory_unqualified")
    rows = plan["objects"]
    candidates = {
        row["object_id"] for row in rows
        if type(row) is dict
        and row.get("decision") == "candidate"
        and type(row.get("object_id")) is str
        and row["object_id"].startswith("release:")
        and row.get("reasons") == []
    }
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise ValueError("core_release_gc_unsafe_runtime")
    releases = updater._releases(root)
    keep = 0 if strict_24h else max(updater.MIN_RETAINED_RELEASES, keep)
    ordered = sorted(
        releases,
        key=lambda item: (
            updater._release_installed_at(item) is not None,
            updater._release_installed_at(item) or 0,
            item.name,
        ),
        reverse=True,
    )
    retained_by_floor = {item.name for item in ordered[:keep]}
    selected = []
    for release in releases:
        if (_name_id("release", release.name) in candidates
                and release.name not in retained_by_floor):
            selected.append(release.name)
    if len(selected) > len(candidates):
        raise ValueError("core_release_gc_plan_inconsistent")
    names = tuple(sorted(selected))
    proof = sha256(
        (str(root) + "\n" + str(keep) + "\n" + "\n".join(names)).encode()
    ).hexdigest()
    if strict_24h:
        # Bind the approved physical candidates AND rollback-link state. A
        # zero-candidate plan can still retire a journal link, so a digest
        # over candidate names alone is insufficient in the strict policy.
        evidence = {
            "root": str(root), "names": names, "plan": report,
            "links": {name: os.readlink(root / name) if (root / name).is_symlink() else None
                      for name in ("current", "previous")},
            "pointers": {release.name: _release_transaction_record(root / "releases", release.name)
                         for release in sorted(releases)},
        }
        proof = sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"),
                                  allow_nan=False).encode()).hexdigest()
    return names, proof


def core_release_maintenance(
    runtime_root: Path, *, now: float | None = None,
    keep: int = 2, apply: bool = False,
    acknowledge: str | None = None, strict_24h: bool = False,
) -> dict:
    from . import updater
    root = Path(runtime_root)
    instant = time.time() if now is None else now
    if type(keep) is not int or (keep < 0 if strict_24h else keep < 2):
        raise ValueError("core_release_gc_invalid_floor")
    if strict_24h:
        keep = 0
    policy = {"strict_24h": True} if strict_24h else {}
    if not apply:
        names, proof = _plan(root, now=instant, keep=keep, **policy)
        return {
            "schema": _SCHEMA, "mode": "plan", "safe_to_apply": False,
            "candidate_releases": len(names), "minimum_generations": keep,
            "acknowledgement_sha256": proof,
        }
    if type(acknowledge) is not str or _SHA.fullmatch(acknowledge) is None:
        raise ValueError("core_release_gc_acknowledgement_required")
    from .updater_runtime_use import collection_lease
    with updater._exclusive_updater_lock(root):
        with updater._trusted_package_lease(), (collection_lease(root, updater._plugin_packages_root()) if strict_24h else nullcontext()):
            names, proof = _plan(root, now=instant, keep=keep, **policy)
            if proof != acknowledge:
                raise ValueError("core_release_gc_plan_changed")
            if strict_24h and root.is_dir():
                from .updater_rollback_retirement import retire_expired_core_rollback_links
                retire_expired_core_rollback_links(root, now=instant)
                fresh, _ = _plan(root, now=instant, keep=keep, **policy)
                if not set(fresh).issubset(names):
                    raise ValueError("core_release_gc_plan_changed")
            if not names:
                return {"schema": _SCHEMA, "mode": "apply", "removed": 0}
            result = updater._gc(
                root, keep, approved_release_names=frozenset(names),
                **({"strict_24h": True, "now": instant} if strict_24h else {}),
            )
            return {
                "schema": _SCHEMA, "mode": "apply",
                "removed": result["removed"],
                "deferred": max(result["deferred"], int(strict_24h and result["removed"] < len(names))),
            }


__all__ = ["core_release_maintenance"]
