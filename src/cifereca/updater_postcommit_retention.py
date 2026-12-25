"""#5069: apply existing store policies after a successful Core update.

The transactional Core GC has already run. This ordered best-effort sweep
reuses each store's implemented 24h+2 plan/apply; it does not create new
retention rules or authorize cleanup outside updater-owned namespaces.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def postcommit_updater_retention(
    runtime_root: Path,
    package_root: Path,
    dev_backup_root: Path,
    core_backup_root: Path,
    *, strict_24h: bool = False, now: float | None = None,
) -> dict[str, dict[str, Any]]:
    """A failed optional sweep never turns a committed update into rollback."""
    from .updater_transaction_maintenance import transaction_maintenance
    from .updater_plugin_maintenance import plugin_history_maintenance
    from .updater_dev_backup_maintenance import dev_backup_maintenance
    from .updater_core_backup_maintenance import core_backup_maintenance
    from .updater_staging_maintenance import staging_maintenance

    # Release GC ran first. Releasing journals before historical versions
    # lets the plugin planner recognize fewer retained rollback pins.
    stores = (
        ("transactions", transaction_maintenance,
         (runtime_root,), "candidate_transactions"),
        ("plugins", plugin_history_maintenance,
         (runtime_root, package_root), "candidate_versions"),
        ("dev_backups", dev_backup_maintenance,
         (runtime_root, dev_backup_root), "candidate_backups"),
        ("core_backups", core_backup_maintenance,
         (runtime_root, core_backup_root), "candidate_backups"),
        ("staging", staging_maintenance,
         (runtime_root, package_root, core_backup_root), "candidate_stages"),
    )
    if strict_24h:
        import time
        now = time.time() if now is None else now
        from .updater_maintenance_all import _stores
        engines = _stores(runtime_root, package_root, dev_backup_root,
                          core_backup_root, keep=0, strict_24h=True)
    else:
        engines = tuple((name, executor, args, {}, key)
                        for name, executor, args, key in stores)
    results: dict[str, dict[str, Any]] = {}
    for store, executor, args, options, candidate_key in engines:
        count = None
        phase = "plan"
        try:
            kwargs = {**options, **({} if now is None else {"now": now})}
            plan = executor(*args, **kwargs)
            count = plan[candidate_key]
            if type(count) is not int or count < 0:
                raise ValueError("invalid postcommit plan")
            if not count and not (strict_24h and store in ("releases", "plugins")):
                results[store] = {"status": "complete", "removed": 0}
                continue
            phase = "apply"
            completed = executor(
                *args, apply=True,
                acknowledge=plan["acknowledgement_sha256"], **kwargs,
            )
            if type(completed.get("removed")) is not int:
                raise ValueError("unqualified postcommit result")
            results[store] = {
                "status": "deferred" if completed.get("deferred") else "complete",
                "removed": completed["removed"],
                **({"retired_rollbacks": completed["retired_rollbacks"]}
                   if "retired_rollbacks" in completed else {}),
            }
        except Exception as exc:
            # A post-success maintenance failure is a deferred cleanup,
            # never a reason to revert a Core/Plugin commit.
            results[store] = {"status": "deferred", "removed": None}
            if strict_24h:
                import re
                code = str(exc)
                results[store]["reason"] = (code if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code)
                                            else "store_unqualified")
        finally:
            if strict_24h and store in results:
                results[store]["candidates"] = count if type(count) is int and count >= 0 else None
                if results[store]["status"] == "deferred":
                    results[store].setdefault("reason", "collection_deferred")
                    results[store]["failure_phase"] = phase
    return results


__all__ = ["postcommit_updater_retention"]
