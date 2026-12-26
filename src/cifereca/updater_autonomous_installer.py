"""Explicit fixture authority binding for #8771; legacy roots never enter here."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from .paths import config_dir
from .updater_snapshot import _absolute, _open_directory, _read_json_entry
from .updater_snapshot_transaction import _write_journal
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


def enable_autonomous_fixture(root: Path) -> None:
    from . import updater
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
    record = {"schema": 1, "authority": _AUTHORITY, "fixtures": True}
    try:
        _write_journal(root / _MARKER, record, exclude=True, limit=4096)
    except (OSError, ValueError):
        raise _update_error("autonomous_marker_write_failed") from None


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
    legacy = root / "transactions"
    if legacy.exists() or legacy.is_symlink():
        raise _update_error("autonomous_legacy_authority_conflict")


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
        "cleanup": {"removed": 0, "deferred": 1, "reason": "autonomous_retention_pending"},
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
            if record["state"] != "applied" or record["release"] != str(current):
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
