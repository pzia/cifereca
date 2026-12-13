"""Offline acceptance of seeded libraries through the application CLI."""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import datasetctl
from e2e_fixtures import tree_digest


def catalog(prepared, *args):
    env = prepared["env"].copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    return json.loads(subprocess.check_output(
        [sys.executable, "-m", "cifereca.cli", *args], env=env, timeout=90,
    ))


class CatalogAcceptance(unittest.TestCase):
    def test_seed_scan_reopen_reset(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            datasetctl.RUNTIME_ENV: root,
            "CIFERECA_DATASET_PLUGIN_SOURCE": root + "/packages",
        }):
            Path(root, "packages").mkdir()
            for name, counts in [
                ("e2e-empty", {}),
                ("e2e-smoke", {"ux": 3}),
                ("ux-small", {"ux": 70, "ux-secondary": 30}),
            ]:
                with self.subTest(profile=name):
                    self.check_profile(name, counts)

    def check_profile(self, name, counts):
        _, profile = datasetctl.load_profile(name)
        services = datasetctl.load_catalog()
        previous = None
        for cycle in range(2):
            prepared = datasetctl.prepare(profile, services, rebuild_library=True)
            library = prepared["library"]
            digest = tree_digest(library)
            scan = catalog(prepared, "catalog-scan")
            self.assertEqual(scan["placements_new"], sum(counts.values()))
            self.assertEqual(scan["invalid"], 0)

            def snapshot():
                rows = catalog(prepared, "catalog-list", "--state", "local")
                self.assertEqual(Counter(row["identity_id"] for row in rows), counts)
                return sorted((r["identity_id"], r["artifact_id"], r["placement_id"])
                              for r in rows)

            before = snapshot()
            retry = catalog(prepared, "catalog-scan")
            self.assertEqual((retry["placements_new"], retry["artifacts_new"]), (0, 0))
            self.assertEqual(snapshot(), before)
            self.assertEqual(tree_digest(library), digest)
            if previous is not None:
                self.assertEqual(previous, digest)
            previous = digest
            datasetctl.reset_runtime(profile)
            self.assertFalse(library.exists())
            self.assertFalse(prepared["config"].exists())
            print(name, cycle + 1, counts, digest, flush=True)


if __name__ == "__main__":
    unittest.main()
