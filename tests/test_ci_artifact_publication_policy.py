"""P0 #1143: uploads must use reviewed, bounded artifact paths only.

This source-only check runs without network or YAML dependencies. A new upload
producer fails closed until its exact output path is explicitly reviewed.
"""
from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1] / ".github/workflows"

NODE24_ARTIFACT_WORKFLOWS = frozenset({
    "gtk-smoke.yml",
    "package-plugins.yml",
})
# E2E-only v7 experiment; all other artifact upload producers stay pinned.
EXACT_ARTIFACT_ACTIONS = {"e2e-smoke.yml": "v7.0.2"}

EXPECTED = {
    "release.yml": (
        (
            "${{ runner.temp }}/8724-unsigned/qualification.json",
            "${{ runner.temp }}/8724-unsigned/${{ steps.qualification_files.outputs.old_archive }}",
            "${{ runner.temp }}/8724-unsigned/${{ steps.qualification_files.outputs.archive }}",
            "${{ runner.temp }}/8724-unsigned/${{ steps.qualification_files.outputs.wheel }}",
        ),
        (
            "${{ runner.temp }}/8724-signed/qualification.json",
            "${{ runner.temp }}/8724-signed/${{ steps.boundary.outputs.old_archive }}",
            "${{ runner.temp }}/8724-signed/${{ steps.boundary.outputs.old_archive }}.sigstore.json",
            "${{ runner.temp }}/8724-signed/${{ steps.boundary.outputs.archive }}",
            "${{ runner.temp }}/8724-signed/${{ steps.boundary.outputs.archive }}.sigstore.json",
            "${{ runner.temp }}/8724-signed/${{ steps.boundary.outputs.wheel }}",
            "${{ runner.temp }}/8724-signed/${{ steps.boundary.outputs.wheel }}.sigstore.json",
        ),
    ),
    "provider-ast-inventory.yml": (
        ("provider-ast-responsibilities.json", "provider-core-loc.json",
         "provider-business-coupling.json"),
    ),
    "gtk-ubuntu24-cache-asset.yml": (
        (
            ".gtk-publish/gtk4-deb-cache-ubuntu24-noble-amd64.tar.gz",
            ".gtk-publish/SHA256SUMS",
        ),
    ),
    "gtk-debian13-cache-asset.yml": (
        (
            ".gtk-publish/gtk4-deb-cache-debian13-trixie-amd64.tar.gz",
            ".gtk-publish/SHA256SUMS",
        ),
    ),

    "p0-test-dependency-inventory.yml": (
        (
            "${{ runner.temp }}/cifereca-test-dependencies/core-plugin-consumers.json",
            "${{ runner.temp }}/cifereca-test-dependencies/core-test-provider-imports.json",
            "${{ runner.temp }}/cifereca-test-dependencies/provenance.json",
        ),
    ),
    "p0-bounded-test-baseline.yml": (
        (
            "${{ runner.temp }}/bounded-test-baseline/collection.json",
            "${{ runner.temp }}/bounded-test-baseline/execution.json",
            "${{ runner.temp }}/bounded-test-baseline/test-tree.txt",
            "${{ runner.temp }}/bounded-test-baseline/core-plugin-consumers.json",
            "${{ runner.temp }}/bounded-test-baseline/core-test-provider-imports.json",
        ),
    ),
    "p0-test-closure-mutations.yml": (
        ("${{ runner.temp }}/closure-mutations.json",),
    ),
    "e2e-smoke.yml": (
        ("${{ runner.temp }}/cifereca-e2e-public/summary.json",),
        ("${{ runner.temp }}/notice-matrix-receipt.json",),
    ),
    "gtk-smoke.yml": (
        ("${{ runner.temp }}/gtk-smoke-public/result.json",),
    ),
    "gtk-e2e-on-approval.yml": (
        (
            "/tmp/gtk4-debian13-rootless-offline.tar.gz",
            "/tmp/SHA256SUMS",
        ),
    ),
    "package-plugins.yml": (
        (
            "dist/cifereca-dev-plugins-${{ steps.archives.outputs.sha }}.zip",
            "dist/cifereca-plugins-all-in-one-${{ steps.archives.outputs.sha }}.zip",
        ),
    ),
}


def _uploads(source: str, *, action_version: str) -> tuple[tuple[tuple[str, ...], int], ...]:
    # Each step has six-space indentation. A new, differently laid out
    # artifact action must be reviewed rather than silently accepted.
    blocks = re.split(r"(?m)^      - ", source)[1:]
    all_mentions = source.count("actions/upload-artifact@")
    uploads = []
    for block in blocks:
        if "actions/upload-artifact@" not in block:
            continue
        assert re.search(rf"(?m)^\s*uses: actions/upload-artifact@{re.escape(action_version)}\s*$", block)
        assert block.count("actions/upload-artifact@") == 1
        lines = block.splitlines()
        pos = next(
            i for i, line in enumerate(lines)
            if re.match(r"^          path: ", line)
        )
        raw = lines[pos].strip().removeprefix("path: ").strip()
        if raw == "|":
            values = []
            for line in lines[pos + 1:]:
                if not line.startswith("            "):
                    break
                if line.strip():
                    values.append(line.strip())
            paths = tuple(values)
        else:
            paths = (raw,)
        retention = re.findall(r"(?m)^          retention-days: ([0-9]+)\s*$", block)
        assert len(retention) == 1
        assert paths and all(
            path and "*" not in path and ".." not in path and "\n" not in path
            for path in paths
        )
        uploads.append((paths, int(retention[0])))
    assert len(uploads) == all_mentions, "An artifact upload escaped the reviewed step parser"
    return tuple(uploads)


def test_all_workflow_uploads_have_fixed_allowlisted_paths_and_two_day_retention():
    seen = {}
    for workflow in (*ROOT.glob("*.yml"), *ROOT.glob("*.yaml")):
        version = EXACT_ARTIFACT_ACTIONS.get(
            workflow.name, "v6" if workflow.name in NODE24_ARTIFACT_WORKFLOWS else "v4"
        )
        uploads = _uploads(workflow.read_text(encoding="utf-8"), action_version=version)
        if uploads:
            seen[workflow.name] = tuple(paths for paths, days in uploads)
            assert all(days == 2 for _, days in uploads), workflow.name
    assert seen == EXPECTED


def test_package_upload_names_are_bound_to_exact_git_commit():
    content = (ROOT / "package-plugins.yml").read_text(encoding="utf-8")
    assert 'git rev-parse --short=12 HEAD' in content
    assert 'unzip -tqq "$archive"' in content
    assert 'echo "sha=$sha" >> "$GITHUB_OUTPUT"' in content
    assert "path: dist/*.zip" not in content


def test_no_untrusted_e2e_capture_reaches_actions():
    e2e = (ROOT / "e2e-smoke.yml").read_text(encoding="utf-8")
    assert 'scripts/ci-export-e2e-summary.py' in e2e
    assert 'cat "$RUNNER_TEMP/cifereca-e2e-public/summary.json"' in e2e


def test_official_core_release_rejects_unreviewed_assets_before_upload():
    workflow = (ROOT / "release.yml").read_text(encoding="utf-8")
    assert "Unexpected Core release artifact set; refusing publication." in workflow
    assert "find dist -mindepth 1 -maxdepth 1" in workflow
    assert "git rev-parse --short=12 HEAD" in workflow
    assert 'test ! -L "dist/$file"' in workflow
    for name in ("RELEASE_WHEEL", "RELEASE_FULL"):
        assert f'dist/${name}' in workflow
    assert 'sha256sum "$wheel" "$full" > SHA256SUMS' in workflow
    assert "RELEASE_DEV" not in workflow
    assert "RELEASE_BUNDLE" not in workflow
    assert 'gh release upload "$RELEASE_TAG" dist/*' not in workflow
    assert "Verify downloaded Core release draft assets" in workflow


def test_8724_qualification_has_disjoint_publication_and_signing_permissions():
    workflow = (ROOT / "release.yml").read_text(encoding="utf-8")
    header, jobs = workflow.split("\njobs:\n", 1)
    release, remainder = jobs.split("\n  qualification-build:\n", 1)
    build, sign = remainder.split("\n  qualification-sign:\n", 1)
    assert "contents: write" not in header and "id-token: write" not in header
    assert "inputs.qualification_only != true" in release
    assert "inputs.release_tag != '__8724_qualification_only__'" in release
    for part in (build, sign):
        assert "github.event_name == 'workflow_dispatch' && inputs.qualification_only == true" in part
        assert "contents: write" not in part
        assert "gh release " not in part
        assert "refs/heads/main" in part
        assert "protected" in part
    assert "id-token: write" not in build
    assert "id-token: write" in sign
    assert "environment: 8724-qualification-signing" in sign
    assert "CIFERECA_8724_SIGNING_ADMISSION" in sign
    assert "actions/checkout@" not in sign
    assert "--certificate-github-workflow-sha" in sign
    assert "cosign sign-blob" not in build
    assert "cosign sign-blob" in sign
    assert sign.index("SIGNING_ADMISSION") < sign.index("cosign sign-blob")
    assert sign.index("Validate artifact boundary") < sign.index("cosign sign-blob")
    assert "retention-days: 2" in build and "retention-days: 2" in sign
