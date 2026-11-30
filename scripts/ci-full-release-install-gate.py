#!/usr/bin/env python3
"""P0 #857: real full-release install plus Core rollback on injected failure.

The success path retains plugin-release.json and installs all shipped plugins.
The negative path runs the real child and injects failure after plugin
mutation. The transaction must restore the Core and complete plugin store.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import mock


def check(ok: bool, description: str) -> None:
    if not ok:
        raise AssertionError(description)


def digest_tree(root: Path) -> str:
    digest = hashlib.sha256()
    for item in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(item.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def inventory(cli: Path, directory: Path) -> list[dict]:
    result = subprocess.run(
        [str(cli), "plugin", "list"], cwd=directory, text=True,
        capture_output=True, timeout=150, check=False,
    )
    check(result.returncode == 0, f"plugin list failed: {result.stderr[-1000:]}")
    parsed = json.loads(result.stdout)
    check(isinstance(parsed, list), "plugin list is not a JSON array")
    return parsed


def run_gate(source: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="cifereca-full-release-p0-") as tmp:
        root = Path(tmp)
        paths = {
            "CIFERECA_INSTALL_ROOT": root / "runtime",
            "CIFERECA_BIN_DIR": root / "bin",
            "XDG_DATA_HOME": root / "data",
            "XDG_CONFIG_HOME": root / "config",
            "XDG_STATE_HOME": root / "state",
            "XDG_CACHE_HOME": root / "cache",
        }
        for key, location in paths.items():
            os.environ[key] = str(location)
            location.mkdir(parents=True, exist_ok=True)

        from cifereca import updater
        from cifereca.plugins import PackageStore
        from package_full_release import build_full_release

        archive = build_full_release(source, root / "full-release.zip")
        with archive.open("rb") as stream:
            expected_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()

        def install():
            return updater.install_archive(archive, expected_sha256=expected_sha256, keep=3)

        expected = updater._release_plugin_manifest(source)
        check(bool(expected), "missing or empty original plugin-release.json")
        markers = {
            paths["XDG_DATA_HOME"] / "cifereca" / ".p0-user-data": b"keep data\n",
            paths["XDG_CONFIG_HOME"] / "cifereca" / ".p0-config": b"keep config\n",
            paths["XDG_STATE_HOME"] / "cifereca" / ".p0-state": b"keep state\n",
        }
        for path, value in markers.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)

        print(f"Full release install: {len(expected)} expected packages", flush=True)
        # A fresh bootstrap has no installed updater. Use only the admitted
        # wheelhouse from the exact locally produced ZIP and an empty venv.
        # The test producer is trusted here; the public bootstrap requires the
        # official Sigstore bundle, verified before any archive code executes.
        from cifereca.wheelhouse_quarantine import verify_wheelhouse
        bootstrap_source = updater._extract_release(archive, root / "bootstrap-source")
        _, version = updater._metadata(bootstrap_source)
        verify_wheelhouse(bootstrap_source / "offline-wheels", core_version=version)
        bootstrap = root / "bootstrap"
        subprocess.run([sys.executable, "-m", "venv", str(bootstrap)],
                       check=True, timeout=120)
        bootstrap_python = bootstrap / "bin/python"
        isolated_env = dict(os.environ)
        isolated_env.pop("PYTHONPATH", None)
        subprocess.run([
            str(bootstrap_python), "-m", "pip", "--isolated", "install",
            "--disable-pip-version-check", "--no-index",
            "--find-links", str(bootstrap_source / "offline-wheels"),
            f"cifereca=={version}",
        ], cwd=root, env=isolated_env, check=True, timeout=300)
        first = subprocess.run([
            str(bootstrap_python), "-c",
            "import json,sys; from pathlib import Path; from cifereca import updater; "
            "print(json.dumps(updater.install_archive(Path(sys.argv[1]), "
            "expected_sha256=sys.argv[2], keep=3)))",
            str(archive), expected_sha256,
        ], cwd=root, env=isolated_env, capture_output=True, text=True, timeout=1200)
        check(first.returncode == 0, "fresh ZIP bootstrap failed")
        result = json.loads(first.stdout)
        check(result.get("ok") is True, f"full install not confirmed: {result}")
        check(result.get("provenance", {}).get("sha256") == expected_sha256,
              "archive digest missing from install provenance")
        check(isinstance(result.get("plugins"), dict) and result["plugins"].get("ok") is True,
              "release plugins installation not confirmed")
        link = paths["CIFERECA_INSTALL_ROOT"] / "current"
        check(link.is_symlink(), "Core current symlink absent")
        installed_core = link.resolve(strict=True)
        check(installed_core == Path(result["current"]).resolve(),
              "Core current symlink points to wrong release")
        check(updater._release_plugin_manifest(installed_core) == expected,
              "full release manifest modified or omitted")

        store = PackageStore()
        packages = store.all_packages()
        check(bool(packages), "full release installed zero packages")
        # plugin-release.json is a frozen publication snapshot, not a pin
        # for everyday PR CI. Source installs package the current src/plugins/
        # manifests. Verify that actual source code is active; version drift
        # against the frozen publication list is only a release-time gate.
        source_versions = {}
        for path in sorted((source / "src/plugins").glob("*/cifereca-plugin.json")):
            package = json.loads(path.read_text(encoding="utf-8"))["package"]
            check(package["id"] not in source_versions,
                  f"duplicate package id in source: {package['id']}")
            source_versions[package["id"]] = str(package["version"])
        for package_id in expected:
            check(package_id in packages, f"missing release package {package_id}")
        # New source packages may not yet appear in the frozen publication
        # snapshot. Check completeness in both directions before inspecting
        # active versions, rather than accepting an installed subset.
        missing_source = sorted(set(source_versions) - set(packages))
        check(not missing_source, "missing source packages: " + ", ".join(missing_source))
        print("All source packages installed: " + ", ".join(sorted(source_versions)),
              flush=True)
        for package_id in packages:
            version = store.active_version(package_id)
            check(version is not None, f"inactive package after full install: {package_id}")
            check(version == source_versions.get(package_id),
                  f"installed package/source version mismatch: {package_id} "
                  f"got {version}, source {source_versions.get(package_id)}")
        drift = sorted(pid for pid, version in expected.items()
                       if version != source_versions.get(pid))
        if drift:
            print(f"Publication snapshot differs from current source for "
                  f"{len(drift)} packages (informational in PR CI): {', '.join(drift)}",
                  flush=True)
        cli = installed_core / ".venv" / "bin" / "cifereca-cli"
        original_rows = inventory(cli, root)
        visible = {
            (str(row.get("package_id")), str(row.get("plugin_id"))): row
            for row in original_rows if isinstance(row, dict)
        }
        count = 0
        missing_contributions = []
        broken_contributions = []
        for package_id in packages:
            version = store.active_version(package_id)
            check(version is not None, f"inactive package after full install: {package_id}")
            for descriptor in store.load(package_id, version).manifest.plugins:
                label = f"{package_id}/{descriptor.id} ({descriptor.type})"
                row = visible.get((package_id, descriptor.id))
                if row is None:
                    missing_contributions.append(label)
                    continue
                if row.get("package_version") != version or row.get("state") in ("error", "incompatible"):
                    broken_contributions.append(f"{label}: {row.get('state')}/{row.get('package_version')}")
                count += 1
        if missing_contributions:
            print("Missing installed contributions: " + "; ".join(missing_contributions), flush=True)
        if broken_contributions:
            print("Broken installed contributions: " + "; ".join(broken_contributions), flush=True)
        check(not missing_contributions and not broken_contributions,
              f"full release inventory invalid: {len(missing_contributions)} missing, "
              f"{len(broken_contributions)} broken")
        print(f"Installed inventory OK: {len(packages)} packages / {count} contributions", flush=True)

        # #2290: the clean first install is insufficient. Reproduce a second
        # full update with a real pre-existing 25-package store and one
        # intentionally disabled provider. Never alter a developer HOME.
        disabled_package = "org.cifereca.provider.gutenberg"
        check(disabled_package in packages, "test provider absent from full release")
        pointer = store.root / disabled_package / "current.json"
        payload = json.loads(pointer.read_text(encoding="utf-8"))
        check(payload.get("active") is not None, "test provider was not active")
        payload["active"] = None
        pointer.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
        check(store.active_version(disabled_package) is None,
              "disabled package remains active")
        prior_rows = inventory(cli, root)

        old_links = {
            name: updater._symlink_target(paths["CIFERECA_INSTALL_ROOT"] / name)
            for name in ("current", "previous")
        }
        old_releases = {p.resolve() for p in
                        (paths["CIFERECA_INSTALL_ROOT"] / "releases").iterdir() if p.is_dir()}
        old_plugins = digest_tree(store.root)
        old_markers = {p: p.read_bytes() for p in markers}

        # Run the REAL child through the 25 installed packages and smoke,
        # then synthesize a closed nonzero smoke result at the subprocess
        # boundary. Parent rollback must restore both Core and the complete
        # plugin store, including the original inactive activation pointer.
        real_child = updater.run_plugin_child
        def simulated_failed_smoke(command, *, timeout, on_line, **child_options):
            completed = real_child(
                command, timeout=timeout, on_line=on_line, **child_options,
            )
            check(completed.returncode == 0, "real plugin smoke already failed")
            return subprocess.CompletedProcess(
                command, 1, json.dumps({
                    "ok": False,
                    "error": {
                        "code": "dev_update_error",
                        "reason_code": "smoke_contributions_failed",
                        "smoke_counts": {
                            "contributions_error": 1,
                            "contributions_incompatible": 0,
                            "active_packages_missing": 0,
                        },
                    },
                }), "",
            )
        with mock.patch.object(
            updater, "run_plugin_child", side_effect=simulated_failed_smoke,
        ) as failed:
            try:
                install()
            except updater.ReleasePluginSmokeError as exc:
                check(exc.reason_code == "smoke_contributions_failed",
                      "wrong sanitized child smoke failure reason")
            else:
                raise AssertionError("failed full update unexpectedly returned success")
        check(failed.call_count == 1, "real child install did not run")
        for name, old in old_links.items():
            check(updater._symlink_target(paths["CIFERECA_INSTALL_ROOT"] / name) == old,
                  f"Core {name} not restored")
        releases_after = {p.resolve() for p in
                          (paths["CIFERECA_INSTALL_ROOT"] / "releases").iterdir() if p.is_dir()}
        check(releases_after == old_releases, "failed Core release directory remains")
        check(digest_tree(store.root) == old_plugins, "plugins changed after rollback")
        check(all(p.read_bytes() == b for p, b in old_markers.items()),
              "user XDG markers changed after rollback")
        check(inventory(cli, root) == prior_rows, "installed inventory changed after rollback")
        check(store.active_version(disabled_package) is None,
              "disabled plugin activation not restored after rollback")
        print("Real child + forced smoke failure: Core/plugins/activations rollback OK", flush=True)

        # After proving rollback on the same source SHA and isolated XDG
        # state, a normal second update with preserved activation MUST work.
        # Exercise the actual installed CLI and the actual GitHub acquisition
        # and wheelhouse admission for the SAME immutable source SHA. No fake
        # checkout, cached wheelhouse substitution or mocked install engine.
        commit = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "--verify", "HEAD"],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        github = subprocess.run([
            str(installed_core / ".venv/bin/cifereca-update"), "--github", commit,
            "--python", sys.executable, "--keep", "3", "--json",
        ], cwd=root, env=isolated_env, capture_output=True, text=True, timeout=1200)
        check(github.returncode == 0, f"GitHub re-update failed: {github.stderr[-1500:]}")
        repaired = json.loads(github.stdout)
        check(repaired.get("github_commit") == commit, "GitHub checkout not bound to exact source SHA")
        check(repaired.get("provenance", {}).get("commit") == commit,
              "GitHub provenance missing exact commit")
        check(repaired.get("ok") is True and repaired["plugins"].get("ok") is True,
              "full update over previous active/inactive state did not recover")
        check(store.active_version(disabled_package) is None,
              "successful update activated an intentionally disabled package")
        check(all(p.read_bytes() == b for p, b in old_markers.items()),
              "user XDG markers changed after recovery")
        new_core = Path(repaired["current"])
        receipt = subprocess.run([
            str(new_core / ".venv/bin/python"), "-c",
            "import json; from cifereca.startup_revision import build_identity; print(json.dumps(build_identity()))",
        ], cwd=root, env=isolated_env, capture_output=True, text=True, check=True, timeout=30)
        identity = json.loads(receipt.stdout)
        check(identity.get("commit_sha") == commit, "installed Core wheel differs from GitHub SHA")
        rows = inventory(new_core / ".venv/bin/cifereca-cli", root)
        def contribution_identities(values):
            return sorted((str(row.get("package_id")), str(row.get("plugin_id")),
                           str(row.get("package_version")), str(row.get("state")))
                          for row in values)
        check(contribution_identities(rows) == contribution_identities(prior_rows),
              "installed contribution identities differ after GitHub re-update")
        print("GitHub exact SHA re-update OK: Core receipt, inventory, inactive state and data", flush=True)


if __name__ == "__main__":
    try:
        run_gate(Path.cwd().resolve())
    except (AssertionError, ValueError, OSError, KeyError, TypeError) as exc:
        print(f"P0 full-release gate FAILED: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1) from exc
