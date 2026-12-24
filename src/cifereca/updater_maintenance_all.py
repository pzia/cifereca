"""#5069: one explicit plan/apply across the updater-owned history stores.

This is orchestration of the existing per-store executors, not a second
retention policy. A source object not present in the exact acknowledged
per-store plan can never become authorized mid-sweep.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Callable

_SHA = re.compile(r"[a-f0-9]{64}\Z")
_SCHEMA = "cifereca.updater.maintenance-all/1"


def _stores(runtime: Path, packages: Path, dev_backups: Path,
            core_backups: Path, *, keep: int, strict_24h: bool = False):
    from .updater_core_release_maintenance import core_release_maintenance
    from .updater_transaction_maintenance import transaction_maintenance
    from .updater_plugin_maintenance import plugin_history_maintenance
    from .updater_dev_backup_maintenance import dev_backup_maintenance
    from .updater_core_backup_maintenance import core_backup_maintenance
    from .updater_staging_maintenance import staging_maintenance
    # Order matters: a release must disappear before its journal can be
    # discarded, and a journal before the historical plugin version it pins.
    stores = (
        ("releases", core_release_maintenance, (runtime,), {"keep": keep},
         "candidate_releases"),
        ("transactions", transaction_maintenance, (runtime,), {},
         "candidate_transactions"),
        ("plugins", plugin_history_maintenance, (runtime, packages), {},
         "candidate_versions"),
        ("dev_backups", dev_backup_maintenance, (runtime, dev_backups), {},
         "candidate_backups"),
        ("core_backups", core_backup_maintenance, (runtime, core_backups), {},
         "candidate_backups"),
        ("staging", staging_maintenance,
         (runtime, packages, core_backups), {}, "candidate_stages"),
    )
    if strict_24h:
        from .updater_rollback_retirement import rollback_dependency_maintenance
        return (("rollback_dependencies", rollback_dependency_maintenance,
                 (runtime, packages), {}, "candidate_rollbacks"),) + tuple((name, executor, args,
                      {**options, **({"strict_24h": True} if name != "staging" else {})}, key)
                     for name, executor, args, options, key in stores)
    return stores


def _plans(stores, now: float | None, *, strict_24h: bool = False) -> dict[str, dict[str, Any]]:
    results = {}
    for name, executor, args, options, count_key in stores:
        try:
            result = executor(*args, **options,
                              **({} if now is None else {"now": now}))
            if (type(result) is not dict
                    or result.get("mode") != "plan"
                    or type(result.get(count_key)) is not int
                    or result[count_key] < 0
                    or type(result.get("acknowledgement_sha256")) is not str
                    or _SHA.fullmatch(result["acknowledgement_sha256"]) is None):
                raise ValueError("maintenance_all_unqualified_plan")
            results[name] = {
                "candidates": result[count_key],
                "sha256": result["acknowledgement_sha256"],
            }
        except (ValueError, OSError, RuntimeError) as exc:
            if not strict_24h:
                raise
            code = str(exc)
            if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) is None:
                code = "store_unqualified"
            results[name] = {"status": "blocked", "candidates": None,
                             "sha256": None, "reason": code}
    return results


def _digest(runtime: Path, packages: Path, dev_backups: Path,
            core_backups: Path, keep: int, plans: dict) -> str:
    payload = {
        "schema": _SCHEMA,
        "roots": tuple(str(p.absolute()) for p in
                       (runtime, packages, dev_backups, core_backups)),
        "keep": keep, "plans": plans,
    }
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"))
                  .encode()).hexdigest()


def maintenance_all(
    runtime_root: Path, package_root: Path, dev_backup_root: Path,
    core_backup_root: Path, *, apply: bool = False,
    acknowledge: str | None = None, now: float | None = None,
    keep: int = 2, strict_24h: bool = False,
) -> dict[str, Any]:
    """Plan a complete bounded sweep, or apply an exact user-acknowledged plan.

    One updater/package lease is held through the full sweep. A store whose
    dependencies change as preceding stores are deleted is deferred to the
    next invocation; it does not inherit permission from earlier candidates.
    """
    from . import updater
    if type(keep) is not int or (keep < 0 if strict_24h else keep < 2):
        raise ValueError("maintenance_all_invalid_minimum")
    if strict_24h:
        keep = 0
    policy = {"strict_24h": True} if strict_24h else {}
    runtime, packages, dev_backups, core_backups = map(
        Path, (runtime_root, package_root, dev_backup_root, core_backup_root),
    )
    stores = _stores(runtime, packages, dev_backups, core_backups, keep=keep, **policy)
    if not apply:
        plans = _plans(stores, now, **policy)
        return {
            "schema": _SCHEMA, "mode": "plan", "safe_to_apply": False,
            "acknowledgement_sha256": _digest(
                runtime, packages, dev_backups, core_backups, keep, plans),
            "stores": {name: {k: v for k, v in item.items() if k != "sha256"}
                       for name, item in plans.items()},
        }
    if type(acknowledge) is not str or _SHA.fullmatch(acknowledge) is None:
        raise ValueError("maintenance_all_acknowledgement_required")
    from .core.plugin_package_mutation_lock import package_mutation_lease
    with updater._exclusive_updater_lock(runtime):
        with (package_mutation_lease(packages) if strict_24h else updater._trusted_package_lease()):
            plans = _plans(stores, now, **policy)
            expected = _digest(
                runtime, packages, dev_backups, core_backups, keep, plans)
            if acknowledge != expected:
                raise ValueError("maintenance_all_plan_changed")
            outcome = {}
            for name, executor, args, options, count_key in stores:
                initial = plans[name]
                if initial.get("status") == "blocked":
                    outcome[name] = {"status": "blocked", "removed": 0, "reason": initial["reason"]}
                    continue
                # Replan after earlier deletions, retaining the full shared
                # lease. Never dispose a newly eligible unapproved object.
                try:
                    fresh = executor(*args, **options,
                                     **({} if now is None else {"now": now}))
                    if (fresh.get("acknowledgement_sha256") != initial["sha256"]
                            or fresh.get(count_key) != initial["candidates"]):
                        outcome[name] = {"status": "deferred", "removed": 0,
                                         "reason": "plan_changed"}
                        continue
                    if not initial["candidates"] and not (strict_24h and name in ("releases", "plugins")):
                        outcome[name] = {"status": "complete", "removed": 0}
                        continue
                    result = executor(
                        *args, **options, apply=True,
                        acknowledge=initial["sha256"],
                        **({} if now is None else {"now": now}),
                    )
                    if type(result.get("removed")) is not int:
                        raise ValueError("maintenance_all_unqualified_result")
                    outcome[name] = {
                        "status": "deferred" if result.get("deferred") else "complete",
                        "removed": result["removed"],
                        **({"retired_rollbacks": result["retired_rollbacks"]}
                           if "retired_rollbacks" in result else {}),
                    }
                except (ValueError, OSError, updater.UpdateError):
                    outcome[name] = {"status": "deferred", "removed": 0,
                                     "reason": "store_unqualified"}
            return {"schema": _SCHEMA, "mode": "apply",
                    "stores": outcome,
                    "removed": sum(x["removed"] for x in outcome.values())}


__all__ = ["maintenance_all"]
