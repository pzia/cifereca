"""Build the full-install ZIP from committed sources and admitted wheels only.

No release publication. The official workflow signs the resulting exact bytes.
The Python/platform compatibility is that of the producer's wheelhouse.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
# Only install inputs from Git, never an arbitrary workspace or HOME tree.
SOURCE_PATHS = (
    "VERSION", "README.md", "pyproject.toml", "setup.py", "src",
    "scripts/package-dev-snapshot.py", "scripts/plugin_packaging.py",
)


def build_full_release(root: Path, output: Path) -> Path:
    from cifereca.wheelhouse_quarantine import MANIFEST, verify_wheelhouse

    root, output = root.resolve(), output.resolve()
    if output.exists():
        raise ValueError("Full release ZIP already exists")
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()
    if re.fullmatch(r"[a-f0-9]{40}", commit) is None:
        raise ValueError("Invalid producer commit")
    wheels = root / "offline-wheels"
    verified = verify_wheelhouse(wheels, core_version=version)
    core = [path for path in verified if path.name == f"cifereca-{version}-py3-none-any.whl"]
    if len(core) != 1:
        raise ValueError("Missing or ambiguous Core wheel")
    # Keep #3885 exact-build provenance: the admitted first-party wheel and
    # committed source must describe the same immutable revision.
    with zipfile.ZipFile(core[0]) as wheel:
        identity = json.loads(wheel.read("cifereca/_build_identity.json"))
        if identity.get("commit_sha") != commit or identity.get("build_version") != version:
            raise ValueError("Core wheel differs from the archived commit")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cifereca-full-", dir=output.parent) as tmp:
        staged = Path(tmp) / "release.zip"
        subprocess.run(
            ["git", "-C", str(root), "archive", "--format=zip", "--prefix=cifereca/",
             "--output", str(staged), commit, *SOURCE_PATHS],
            check=True, timeout=180, capture_output=True,
        )
        with zipfile.ZipFile(staged, "a", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in (*verified, wheels / MANIFEST):
                archive.write(path, "cifereca/offline-wheels/" + path.name)
        os.replace(staged, output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "src"))
    build_full_release(ROOT, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
