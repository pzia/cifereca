"""Static Core/active-package qualification for isolated #8771 fixtures."""
from __future__ import annotations

from collections.abc import Iterable
import os
from pathlib import Path
import re

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from .updater_snapshot import (
    _Budget, _absolute, _active_package_projection, _open_directory,
)

_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,127}$")


def _enabled_set(value: Iterable[str]) -> frozenset[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError("snapshot_qualification_invalid")
    rows = list(value)
    if (any(type(row) is not str or _ID.fullmatch(row) is None for row in rows)
            or len(set(rows)) != len(rows)):
        raise ValueError("snapshot_qualification_invalid")
    return frozenset(rows)


def _qualify_with_plan(core: Path, plugins: Path, enabled: Iterable[str], plan) -> dict:
    enabled_ids = _enabled_set(enabled)
    core = _absolute(core)
    plugins = _absolute(plugins)
    for path in (core, plugins):
        fd = _open_directory(path)
        os.close(fd)
    try:
        from .updater import _metadata
        core_name, core_version = _metadata(core)
    except Exception:
        raise ValueError("snapshot_core_qualification_failed") from None
    _, metadata, copies = plan
    try:
        from cifereca.plugin_api import PLUGIN_API_VERSION
        from .plugins.categories import CategoryRegistry
        from .plugins.dependency import topological_order, validate_dependencies
        from .plugins.loader import package_namespace_conflicts
        from .plugins.packages import PackageStore
    except Exception:
        raise ValueError("snapshot_plugin_qualification_failed") from None
    expected_roots = {item["package_id"]: item["source"] for item in copies}
    try:
        store = PackageStore(plugins)
    except Exception:
        raise ValueError("snapshot_plugin_qualification_failed") from None
    manifests = []
    for package_id in sorted(metadata):
        try:
            installed = store.load(package_id)
        except Exception:
            raise ValueError("snapshot_plugin_qualification_failed") from None
        if (installed.root != expected_roots.get(package_id)
                or installed.manifest.package.id != package_id
                or installed.manifest.package.version != metadata[package_id]["version"]):
            raise ValueError("snapshot_plugin_qualification_failed")
        manifests.append(installed.manifest)
    descriptors = {}
    package_for = {}
    try:
        registry = CategoryRegistry()
        for manifest in manifests:
            for category in manifest.categories:
                registry.register(category)
        for manifest in manifests:
            for descriptor in manifest.plugins:
                if descriptor.id in descriptors:
                    raise ValueError("snapshot_plugin_qualification_failed")
                descriptors[descriptor.id] = descriptor
                package_for[descriptor.id] = manifest.package.id
    except ValueError:
        raise
    except Exception:
        raise ValueError("snapshot_plugin_qualification_failed") from None
    if any(plugin_id not in descriptors for plugin_id in enabled_ids):
        raise ValueError("snapshot_plugin_qualification_failed")
    if any(registry.maybe_get(descriptors[plugin_id].type) is None
           for plugin_id in enabled_ids):
        raise ValueError("snapshot_plugin_qualification_failed")
    try:
        issues = validate_dependencies(descriptors)
    except Exception:
        raise ValueError("snapshot_dependency_failed") from None
    if any(issue.plugin_id in enabled_ids for issue in issues):
        raise ValueError("snapshot_dependency_failed")
    for plugin_id in enabled_ids:
        for dependency in descriptors[plugin_id].requires:
            if dependency.plugin not in enabled_ids:
                raise ValueError("snapshot_dependency_disabled")
    try:
        order = topological_order(descriptors, set(enabled_ids))
    except Exception:
        raise ValueError("snapshot_dependency_cycle") from None
    for plugin_id in enabled_ids:
        for conflict in descriptors[plugin_id].conflicts:
            target = descriptors.get(conflict.plugin)
            if (target is not None and target.id in enabled_ids
                    and (not conflict.version
                         or Version(target.version) in SpecifierSet(conflict.version))):
                raise ValueError("snapshot_plugin_conflict")
    roots = {
        package_for[plugin_id]: expected_roots[package_for[plugin_id]]
        for plugin_id in enabled_ids if descriptors[plugin_id].entrypoint
    }
    try:
        conflicts = package_namespace_conflicts(roots)
    except Exception:
        raise ValueError("snapshot_namespace_conflict") from None
    if conflicts:
        raise ValueError("snapshot_namespace_conflict")
    return {
        "schema": 1,
        "mode": "static",
        "runtime": "unverified",
        "core": {"name": core_name, "version": core_version},
        "plugin_api": PLUGIN_API_VERSION,
        "enabled": sorted(enabled_ids),
        "packages": {package_id: dict(metadata[package_id])
                     for package_id in sorted(metadata)},
        "descriptors": {
            plugin_id: {
                "package": package_for[plugin_id],
                "version": descriptors[plugin_id].version,
                "type": descriptors[plugin_id].type,
            }
            for plugin_id in sorted(enabled_ids)
        },
        "order": order,
    }


def qualify_active_installation(core: Path, plugins: Path, *, enabled: Iterable[str]) -> dict:
    """Return deterministic static evidence; runtime activation remains unverified."""
    enabled_ids = _enabled_set(enabled)
    plan = _active_package_projection(_absolute(plugins), _Budget())
    return _qualify_with_plan(core, plugins, enabled_ids, plan)
