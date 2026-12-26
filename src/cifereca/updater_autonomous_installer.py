"""Explicit fixture authority binding and conservative migration for #8771."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from .paths import config_dir
from .updater_snapshot import (
    _absolute, _open_directory, _read_json_entry, create_snapshot,
    materialize_snapshot, validate_snapshot,
)
from .updater_snapshot_transaction import _write_journal
from .updater_snapshot_runtime import _restored_rows
from . import updater_autonomous_transaction as transaction

_MARKER = "autonomous-snapshot.json"
_AUTHORITY = "cifereca.autonomous-snapshot-fixture/1"
AUTONOMOUS_FIXTURE_AUTHORITY = object()
_ACTIVE_STATES = {
    "rolling_back", "core_restoring", "packages_restoring", "links_restoring",
    "smoke_pending",
}


def _marker(root: Path) -> dict | None:
    root = _absolute(root)
    path = root / _MARKER
    try:
        os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("autonomous_marker_invalid") from None
    value, _ = _read_json_entry(root, Path(_MARKER), limit=4096,
                                code="autonomous_marker_invalid")
    if (type(value) is not dict or set(value) != {"schema", "authority", "fixtures"}
            or value["schema"] != 1 or value["authority"] != _AUTHORITY
            or value["fixtures"] is not True):
        raise ValueError("autonomous_marker_invalid")
    return value


def _write_marker(root: Path) -> None:
    record = {"schema": 1, "authority": _AUTHORITY, "fixtures": True}
    try:
        _write_journal(root / _MARKER, record, exclude=True, limit=4096)
    except (OSError, ValueError):
        raise _update_error("autonomous_marker_write_failed") from None


def enable_autonomous_fixture(root: Path) -> None:
    root = _absolute(root)
    descriptor = _open_directory(root)
    os.close(descriptor)
    if _marker(root) is not None:
        raise _update_error("autonomous_marker_exists")
    legacy = root / "transactions"
    if legacy.exists() or legacy.is_symlink():
        raise _update_error("autonomous_legacy_authority_conflict")
    if (root / "autonomous-transactions").exists() or \
            (root / "autonomous-transactions").is_symlink():
        raise _update_error("autonomous_transaction_store_exists")
    _write_marker(root)


def _valid_runtime(runtime: object) -> bool:
    python = getattr(runtime, "python", None)
    return (all(callable(getattr(runtime, name, None)) for name in (
        "enabled_plugins", "smoke", "write_launchers"))
        and (python is None or isinstance(python, Path) and python.is_absolute()))


def requested(root: Path, authority: object | None, runtime: object | None) -> bool:
    from . import updater
    try:
        marker = _marker(root)
    except ValueError:
        raise updater.UpdateError("autonomous_marker_invalid") from None
    if marker is None:
        if authority is not None or runtime is not None:
            raise updater.UpdateError("autonomous_marker_required")
        return False
    if authority is not AUTONOMOUS_FIXTURE_AUTHORITY or not _valid_runtime(runtime):
        raise updater.UpdateError("autonomous_fixture_authority_required")
    return True


def _update_error(message: str):
    from . import updater
    return updater.UpdateError(message)


def _recover_interrupted(root: Path, runtime: object) -> list[str]:
    from . import updater
    base = root / "autonomous-transactions"
    if not base.exists():
        return []
    if not base.is_dir() or base.is_symlink():
        raise _update_error("autonomous_transaction_store_invalid")
    recovered = []
    for journal in sorted(base.glob("*/transaction.json")):
        record = transaction._read(journal)
        transaction._validate_paths(journal, record)
        state = record["state"]
        if state in _ACTIVE_STATES:
            transaction.recover_autonomous_transaction(
                journal, python=getattr(runtime, "python", None),
                smoke=runtime.smoke, write_launchers=runtime.write_launchers)
            recovered.append(record["id"])
        elif state in {"prepared", "applying", "update_failed"}:
            transaction.recover_autonomous_update(
                journal, python=getattr(runtime, "python", None),
                smoke=runtime.smoke, write_launchers=runtime.write_launchers)
            recovered.append(record["id"])
        elif state == "restoration_incomplete":
            raise _update_error("autonomous_update_recovery_required")
    return recovered


def _check_legacy_absent(root: Path) -> None:
    from . import updater
    legacy = root / "transactions"
    if not legacy.exists():
        return
    if not legacy.is_dir() or legacy.is_symlink():
        raise _update_error("autonomous_legacy_authority_conflict")
    terminal = {
        "applied", "rolled_back", "update_failed_restored",
        "reconciled_degraded", "abandoned_unrecoverable_previous",
    }
    for path in legacy.iterdir():
        try:
            if not path.is_dir() or path.is_symlink():
                raise ValueError("unsafe")
            record = updater._read_transaction(path)
            if record.get("id") != path.name or record.get("state") not in terminal:
                raise ValueError("unfinished")
        except Exception:
            raise _update_error("autonomous_legacy_authority_conflict") from None


def migrate_legacy_fixture(root: Path, *, authority: object | None,
                           runtime: object | None, now: float | None = None) -> dict:
    from . import updater
    root = _absolute(root)
    if authority is not AUTONOMOUS_FIXTURE_AUTHORITY or not _valid_runtime(runtime):
        raise _update_error("autonomous_fixture_authority_required")
    if _marker(root) is not None:
        raise _update_error("autonomous_marker_exists")
    descriptor = _open_directory(root)
    os.close(descriptor)
    _check_legacy_absent(root)
    current = updater._symlink_target(root / "current")
    if current is None or not current.is_dir() or current.is_symlink():
        raise _update_error("autonomous_migration_requires_working_install")
    legacy_base = root / "transactions"
    inventory = []
    if legacy_base.exists():
        for path in sorted(legacy_base.iterdir()):
            record = updater._read_transaction(path)
            inventory.append({"id": path.name, "state": record["state"]})
        if len(inventory) > 128:
            raise _update_error("autonomous_legacy_inventory_limit")
    managed = transaction.package_restore._package_ids(
        sorted(updater._release_plugin_manifest(current)))
    package_root = updater._plugin_packages_root()
    technical = config_dir(create=False) / "plugins-state.json"
    python = getattr(runtime, "python", None)
    legacy_identities = {
        package_id: updater._package_identity(package_id) for package_id in managed
    }
    core_before = transaction._capture_core(current, python)
    links_before = transaction._capture_links(root)
    unmanaged_before = transaction._capture_unmanaged(package_root, managed)
    technical_before = transaction.package_restore.capture_technical_identity(technical)
    store = root / "snapshots"
    store.mkdir(mode=0o700, exist_ok=True)
    photo = create_snapshot(
        store, current, package_root, now=now, python=python, active_packages=True,
        enabled_plugins=runtime.enabled_plugins(), managed_packages=managed,
        technical_config=technical)
    manifest = validate_snapshot(photo, python=python)
    if (set(manifest.get("managed_packages", {})) != set(managed)
            or "qualification" not in manifest):
        raise _update_error("autonomous_migration_photo_invalid")
    with tempfile.TemporaryDirectory(prefix="cifereca-autonomous-migration-") as temporary:
        destination = Path(temporary) / "restored"
        materialize_snapshot(photo, destination, python=python)
        _restored_rows(destination / "core", destination / "plugins", manifest, python,
                       destination / "technical")
    if (legacy_identities != {
            package_id: updater._package_identity(package_id) for package_id in managed}
            or transaction._capture_core(current, python) != core_before
            or transaction._capture_links(root) != links_before
            or transaction._digest(transaction._capture_unmanaged(
                package_root, managed)) != transaction._digest(unmanaged_before)
            or transaction.package_restore.capture_technical_identity(technical) != technical_before):
        raise _update_error("autonomous_migration_source_changed")
    record = {
        "schema": 1, "id": manifest["id"], "state": "photo_verified",
        "photo": str(photo), "photo_id": manifest["id"],
        "created_at": manifest["created_at"], "managed": managed,
        "legacy_backup": False, "coverage": "active_functional_only",
        "legacy_transactions": inventory,
    }
    journal = root / "autonomous-migrations" / f"{manifest['id']}.json"
    journal.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if journal.exists() or journal.is_symlink():
        raise _update_error("autonomous_migration_journal_exists")
    try:
        _write_journal(journal, record, exclude=True, limit=65536)
    except (OSError, ValueError):
        raise _update_error("autonomous_migration_journal_write_failed") from None
    _write_marker(root)
    return {
        "ok": True, "state": "photo_verified", "snapshot": manifest["id"],
        "legacy_backup": False, "legacy_history_preserved": True,
        "legacy_transaction_count": len(inventory),
    }


def status(root: Path, *, details: bool = False, verify: bool = False,
           python: Path | None = None, now: float | None = None) -> dict[str, Any]:
    from . import updater
    from . import updater_autonomous_retention as autonomous_retention
    root = _absolute(root)
    stamp = updater.time.time() if now is None else now
    if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0):
        raise ValueError("autonomous_status_timestamp_invalid")
    current = updater._symlink_target(root / "current")
    previous = updater._symlink_target(root / "previous")
    references = autonomous_retention._references(root)
    records = [ref for ref in references if ref["kind"] == "transaction"]
    migrations = [ref for ref in references if ref["kind"] == "migration"]
    incomplete = [{"id": ref["record"]["id"], "state": ref["record"]["state"]}
                  for ref in records if ref["active"]]
    candidates = [ref for ref in records if ref["record"]["state"] == "applied"
                  and ref["record"]["release"] == str(current)]
    current_ref = max(candidates, key=lambda ref: (
        ref["record"]["created_at"], ref["record"]["id"])) if candidates else None
    current_record = current_ref["record"] if current_ref is not None else None
    rollback_candidate = False
    rollback_expired = False
    packages: dict[str, Any] = {}
    package_errors = 0
    differences = 0
    files_hashed = 0
    integrity: dict[str, Any] = {"state": "not_requested", "core": "metadata_only"}
    if current_record is not None:
        photo = Path(current_record["photo"])
        expired = (current_record.get("photo_expired") is True or not photo.is_dir()
                   or stamp - current_record["created_at"] >= 86400)
        rollback_expired = expired
        rollback_candidate = not expired
        if details or verify:
            for package_id in current_record["managed"]:
                try:
                    packages[package_id] = updater._package_observation(
                        package_id, details=details and not verify)
                except (OSError, ValueError, updater.UpdateError) as exc:
                    packages[package_id] = {"error": str(exc)}
                    package_errors += 1
        if verify:
            compared = 0
            if expired:
                integrity = {"state": "unavailable", "core": "metadata_only"}
            else:
                try:
                    evidence = transaction._capture_after(current_record, python)
                    transaction._require_after(current_record, evidence)
                    for package_id in current_record["managed"]:
                        identity = evidence["packages"][package_id]
                        files_hashed += len(identity["files"])
                        matching = (transaction._digest(identity)
                                    == current_record["packages_after"][package_id])
                        compared += 1
                        differences += int(not matching)
                        packages[package_id] = dict(identity, comparison=(
                            "match" if matching else "difference"))
                    files_hashed += sum(
                        row.get("kind") == "file"
                        for row in evidence["core"]["rows"].values()) if evidence["core"] else 0
                    files_hashed += sum(
                        row.get("kind") == "file" for row in evidence["unmanaged"].values())
                    integrity = {
                        "state": "difference" if differences or package_errors else "match",
                        "core": "sha256",
                        "coverage": "current_autonomous_transaction",
                        "reference": "recorded_after",
                        "consistency": "unlocked_observation",
                        "packages_compared": compared,
                        "packages_different": differences,
                        "packages_errors": package_errors,
                        "files_hashed": files_hashed,
                    }
                except (OSError, ValueError, updater.UpdateError):
                    integrity = {"state": "unavailable", "core": "metadata_only"}
                    package_errors += 1
    plan = autonomous_retention.plan_photo_retention(
        root, now=stamp, validate_photos=verify)
    plan.update({"max_age_hours": 24, "minimum_generations": 0})
    plan["last_automatic_attempt"] = updater._read_retention_attempt(root)
    current_summary = None
    if current_record is not None:
        current_summary = {
            "id": current_record["id"], "state": current_record["state"],
            "snapshot": current_record["photo_id"],
            "photo_expired": current_record.get("photo_expired") is True,
            "package_count": len(current_record["managed"]),
        }
        if details or verify:
            current_summary["packages"] = packages
    transaction_summaries = []
    if details:
        transaction_summaries = [{
            "id": ref["record"]["id"], "state": ref["record"]["state"],
            "snapshot": ref["record"]["photo_id"],
            "photo_expired": ref["record"].get("photo_expired") is True,
        } for ref in records]
    return {
        "ok": not package_errors and (not verify or integrity.get("state") == "match"),
        "status_schema": 3,
        "authority": "autonomous-snapshot/1",
        "mode": "verify" if verify else "details" if details else "observed",
        "integrity": integrity,
        "install_root": str(root),
        "current": str(current or "") or None,
        "previous": str(previous or "") or None,
        "core_current": updater._core_identity(current),
        "core_previous": updater._core_identity(previous),
        "rollback_candidate_present": rollback_candidate,
        **({"rollback_expired": True} if rollback_expired else {}),
        "releases": [str(path) for path in updater._releases(root)],
        "release_retention": plan,
        "launchers": {name: str(updater.bin_dir() / name)
                      for name in (*updater.PUBLIC_COMMANDS, updater.PYTHON_COMMAND)},
        "transaction": current_summary,
        "transactions": transaction_summaries,
        "incomplete_transactions": incomplete,
        "migration_count": len(migrations),
        "migrations": ([{"id": ref["record"]["id"], "state": ref["record"]["state"],
                         "photo_expired": ref["record"].get("photo_expired") is True}
                        for ref in migrations] if details else []),
    }


def _dry_run(source: Path, python: str | None, provenance: dict[str, str] | None) -> dict:
    from . import updater
    source = source.resolve()
    _, version = updater.step("metadata", updater._metadata, source)
    selected = updater.step("python_selection", updater.select_python, python)
    root = updater.install_root()
    result = {"ok": True, "version": version, "install_root": str(root),
              "python": selected, "dry_run": True}
    if provenance:
        result["provenance"] = dict(provenance)
    for skipped in (
        "recover", "source_copy", "venv", "smoke", "backup", "plugin_snapshot",
        "transaction_prepare", "core_activation", "plugin_activation",
        "transaction_finalize", "cleanup",
    ):
        updater.skip_update_phase(skipped)
    return result


def install_source(
        source: Path, *, python: str | None = None, keep: int = 0,
        dry_run: bool = False, provenance: dict[str, str] | None = None,
        backup_persistent: bool = False, authority: object | None = None,
        runtime: object | None = None) -> dict[str, Any]:
    from . import updater
    root = updater.install_root()
    if not requested(root, authority, runtime):
        raise _update_error("autonomous_marker_required")
    if dry_run:
        return _dry_run(source, python, provenance)
    if backup_persistent:
        raise _update_error("autonomous_persistent_backup_unsupported")
    _check_legacy_absent(root)
    recovered = _recover_interrupted(root, runtime)
    source = source.resolve()
    _, version = updater.step("metadata", updater._metadata, source)
    selected = updater.step("python_selection", updater.select_python, python)
    result: dict[str, Any] = {
        "ok": True, "version": version, "install_root": str(root),
        "python": selected, "dry_run": False, "authority": "autonomous-snapshot/1",
    }
    if provenance:
        result["provenance"] = dict(provenance)
    if recovered:
        result["recovered_transactions"] = recovered
    old_current = updater._symlink_target(root / "current")
    if old_current is None:
        raise _update_error("autonomous_initial_update_unsupported")
    releases = root / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    stamp = updater.time.strftime("%Y%m%dT%H%M%SZ", updater.time.gmtime())
    release = releases / f"{version}-{stamp}-{os.getpid()}"
    journal: Path | None = None
    record: dict | None = None
    launchers = {}
    try:
        updater.step("source_copy", updater._copy_source, source, release)
        updater.step("venv", updater._create_venv, release, selected)
        smoke = updater.step("smoke", updater._smoke, release) or {}
        with tempfile.TemporaryDirectory(prefix="cifereca-release-plugins-") as plugin_tmp:
            plugin_snapshot = updater.step(
                "plugin_snapshot", updater._build_release_plugin_snapshot,
                release, Path(plugin_tmp))
            metadata: dict[str, Any] = {
                "version": version,
                "installed_at": datetime.now(timezone.utc).isoformat(),
            }
            if provenance:
                metadata["provenance"] = dict(provenance)
            (release / ".cifereca-install.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            managed = (updater._snapshot_package_ids(plugin_snapshot)
                       if plugin_snapshot is not None else [])
            technical = config_dir(create=False) / "plugins-state.json"
            with updater._trusted_package_lease():
                journal, record = updater.step(
                    "transaction_prepare", transaction.prepare_autonomous_transaction,
                    root, old_current, release, managed_packages=managed,
                    enabled_plugins=runtime.enabled_plugins(),
                    technical_config=technical,
                    python=getattr(runtime, "python", None))
                transaction.mark_autonomous_applying(journal)
            updater._replace_symlink(root / "current", release)
            if old_current is not None:
                updater._replace_symlink(root / "previous", old_current)
            else:
                (root / "previous").unlink(missing_ok=True)
            with updater.update_phase("core_activation"):
                launchers = updater._write_launchers(root)
            plugins_result = None
            if plugin_snapshot is not None:
                plugins_result = updater.step(
                    "plugin_activation", updater._apply_release_plugin_snapshot,
                    release, plugin_snapshot)
            with updater._trusted_package_lease():
                updater.step("transaction_finalize",
                             transaction.complete_autonomous_transaction, journal,
                             python=getattr(runtime, "python", None))
    except (Exception, KeyboardInterrupt) as update_exc:
        current = updater._symlink_target(root / "current")
        if journal is not None and current == release:
            try:
                with updater._trusted_package_lease():
                    transaction.complete_autonomous_transaction(
                        journal, python=getattr(runtime, "python", None), update_failed=True)
                transaction.rollback_autonomous_transaction(
                    journal, python=getattr(runtime, "python", None),
                    smoke=runtime.smoke, write_launchers=runtime.write_launchers)
            except Exception as rollback_exc:
                raise _update_error(
                    "Mise à jour échouée et restauration autonome incomplète") from rollback_exc
        elif journal is not None:
            raise _update_error("autonomous_activation_state_unknown") from update_exc
        if current is None or current.resolve() != release.resolve():
            shutil.rmtree(release, ignore_errors=True)
        raise update_exc
    try:
        from . import updater_autonomous_retention as autonomous_retention
        cleanup_result = updater.step(
            "cleanup",
            lambda path: updater._run_retention_attempt(
                path, trigger="postcommit",
                operation=lambda: autonomous_retention.collect_expired_photos(
                    path, apply=True)),
            root)
    except Exception:
        cleanup_result = {"removed": None, "deferred": 1, "reason": "cleanup_failed"}
    result.update({
        "release": str(release),
        "current": str(updater._symlink_target(root / "current") or ""),
        "previous": str(updater._symlink_target(root / "previous") or "") or None,
        "launchers": launchers,
        "core_ready": smoke.get("core_ready", True),
        "desktop_ready": smoke.get("desktop_ready", False),
        "desktop_error": smoke.get("desktop_error", ""),
        "backup": None,
        "plugins": plugins_result,
        "cleanup": cleanup_result,
        "transaction": str(journal),
        "snapshot": record["photo_id"],
    })
    return result


def rollback(root: Path, to: str | None, *, authority: object | None,
             runtime: object | None) -> dict[str, Any]:
    from . import updater
    if not requested(root, authority, runtime):
        raise _update_error("autonomous_marker_required")
    _check_legacy_absent(root)
    recovered = _recover_interrupted(root, runtime)
    current = updater._symlink_target(root / "current")
    if recovered:
        return {
            "ok": True, "current": str(current or "") or None,
            "previous": str(updater._symlink_target(root / "previous") or "") or None,
            "launchers": {name: str(updater.bin_dir() / name)
                          for name in (*updater.PUBLIC_COMMANDS, updater.PYTHON_COMMAND)},
            "recovered_transactions": recovered,
            "authority": "autonomous-snapshot/1",
        }
    candidates = []
    base = root / "autonomous-transactions"
    if base.is_dir() and not base.is_symlink():
        for journal in sorted(base.glob("*/transaction.json")):
            record = transaction._read(journal)
            transaction._validate_paths(journal, record)
            if (record["state"] != "applied" or record["release"] != str(current)
                    or record.get("photo_expired") is True):
                continue
            target = Path(record["target"])
            if to and target.name != to and not target.name.startswith(f"{to}-"):
                continue
            candidates.append((record["created_at"], record["id"], journal, record))
    if not candidates:
        raise _update_error("Aucune photographie autonome de rollback disponible")
    _, _, journal, record = max(candidates, key=lambda row: (row[0], row[1]))
    receipt = transaction.rollback_autonomous_transaction(
        journal, python=getattr(runtime, "python", None),
        smoke=runtime.smoke, write_launchers=runtime.write_launchers)
    current = updater._symlink_target(root / "current")
    previous = updater._symlink_target(root / "previous")
    return {
        "ok": True, "current": str(current or "") or None,
        "previous": str(previous or "") or None,
        "launchers": {name: str(updater.bin_dir() / name)
                      for name in (*updater.PUBLIC_COMMANDS, updater.PYTHON_COMMAND)},
        "transaction": str(journal), "snapshot": record["photo_id"],
        "plugins_restored": list(record["managed"]),
        "rollback": receipt, "authority": "autonomous-snapshot/1",
    }
