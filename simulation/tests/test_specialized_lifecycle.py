from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import datasetctl
import plugin_scenarios


class SpecializedLifecycleTests(unittest.TestCase):
    def profile(self, name="specialized-test", seed=20261008, enabled=True):
        return {
            "name": name,
            "library": {"epubs": 0},
            "cifereca": {"copy_installed_plugins": False},
            "services": {},
            "specialized": {"enabled": enabled, "seed": seed},
        }

    def test_profiles_enable_specialized_data_and_two_enable_ebooksgratuits(self):
        catalog = datasetctl.load_catalog()
        for name in ("ux-small", "ux-all", "ux-errors"):
            _, profile = datasetctl.load_profile(name)
            self.assertTrue(profile["specialized"]["enabled"])
            self.assertEqual(profile["specialized"]["seed"], plugin_scenarios.SEED)
            if name in ("ux-small", "ux-all"):
                self.assertIn("ebooksgratuits", datasetctl.enabled_service_configs(profile))
                self.assertIn("provider.ebooksgratuits", datasetctl.derived_plugins(profile, catalog))

    def test_generated_files_are_reproducible_repaired_and_removed_on_reset(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            datasetctl.RUNTIME_ENV: tmp, "CIFERECA_DATASET_PLUGIN_SOURCE": str(Path(tmp)/"empty")
        }):
            profile = self.profile()
            catalog = datasetctl.load_catalog()
            first = datasetctl.prepare(profile, catalog)
            root = first["specialized"]
            self.assertEqual(root, Path(tmp) / "specialized-test" / "specialized")
            self.assertTrue(root.is_dir())
            self.assertEqual(first["env"]["CIFERECA_UX_SPECIALIZED_DATA"], str(root))
            self.assertTrue(datasetctl.summary_payload(profile, catalog)["specialized"]["complete"])
            manifest = json.loads((root / "manifest.json").read_text())
            self.assertEqual(len(manifest["files"]), 16)
            self.assertEqual(manifest["version"], plugin_scenarios.SCHEMA_VERSION)

            # Older manifests must not hide newly introduced fixtures.
            for previous_version in (1, 2, 3, 4, 5):
                old_manifest = dict(manifest, version=previous_version)
                (root / "manifest.json").write_text(json.dumps(old_manifest), encoding="utf-8")
                self.assertFalse(datasetctl.specialized_status(profile)["complete"])
                refreshed = datasetctl.prepare(profile, catalog)
                self.assertEqual(
                    json.loads((refreshed["specialized"] / "manifest.json").read_text()),
                    manifest,
                )

            second = datasetctl.prepare(profile, catalog)
            self.assertEqual(json.loads((second["specialized"] / "manifest.json").read_text()), manifest)
            (root / "youth.json").write_text("CORROMPU", encoding="utf-8")
            self.assertFalse(datasetctl.specialized_status(profile)["complete"])
            datasetctl.prepare(profile, catalog)
            self.assertTrue(datasetctl.specialized_status(profile)["complete"])
            self.assertEqual(json.loads((root / "manifest.json").read_text()), manifest)

            (root / "publication-scan.pdf").unlink()
            self.assertFalse(datasetctl.specialized_status(profile)["complete"])
            datasetctl.prepare(profile, catalog)
            self.assertEqual(json.loads((root / "manifest.json").read_text()), manifest)
            self.assertEqual((root / "publication-scan.pdf").read_bytes(),
                             plugin_scenarios.synthetic_pdf(scan=True))

            (root / "publication-cases.json").unlink()
            self.assertFalse(datasetctl.specialized_status(profile)["complete"])
            datasetctl.prepare(profile, catalog)
            self.assertEqual(json.loads((root / "manifest.json").read_text()), manifest)

            # A current-version manifest omitting a known fixture is incomplete
            # even if every remaining listed SHA is valid.
            truncated = dict(manifest, files=dict(manifest["files"]))
            del truncated["files"]["optimizer-compact.epub"]
            (root / "manifest.json").write_text(json.dumps(truncated), encoding="utf-8")
            self.assertFalse(datasetctl.specialized_status(profile)["complete"])
            datasetctl.prepare(profile, catalog)
            self.assertEqual(json.loads((root / "manifest.json").read_text()), manifest)

            (root / "optimizer-protected.epub").unlink()
            self.assertFalse(datasetctl.specialized_status(profile)["complete"])
            datasetctl.prepare(profile, catalog)
            self.assertEqual(json.loads((root / "manifest.json").read_text()), manifest)

            new_seed_profile = self.profile(seed=20261009)
            datasetctl.prepare(new_seed_profile, catalog)
            updated = json.loads((root / "manifest.json").read_text())
            self.assertEqual(updated["seed"], 20261009)
            self.assertNotEqual(manifest["files"]["optimizer-valid.epub"],
                                updated["files"]["optimizer-valid.epub"])

            with zipfile.ZipFile(root / "optimizer-valid.epub") as z:
                self.assertTrue(all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in z.infolist()))

            datasetctl.reset_runtime(profile)
            self.assertFalse(root.exists())
            self.assertFalse(datasetctl.specialized_status(profile)["complete"])

    def test_disabled_mode_does_not_create_or_export_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = datasetctl.load_catalog()
            profile = self.profile(enabled=False)
            with patch.dict(os.environ, {datasetctl.RUNTIME_ENV: tmp}):
                previous = datasetctl.prepare(self.profile(name="previous"), catalog)
            with patch.dict(os.environ, previous["env"]):
                prepared = datasetctl.prepare(profile, catalog)
                self.assertEqual(os.environ["CIFERECA_UX_SPECIALIZED_DATA"],
                                 str(previous["specialized"]))
                read_specialized = [
                    sys.executable, "-c",
                    "import os; print(os.environ.get('CIFERECA_UX_SPECIALIZED_DATA', 'absent'))",
                ]
                datasetctl_command = [sys.executable, str(datasetctl.ROOT / "datasetctl.py")]
                export = subprocess.check_output(
                    [*datasetctl_command, "env", "e2e-empty"], text=True, timeout=10,
                )
                dry_run = subprocess.check_output(
                    [*datasetctl_command, "exec", "--dry-run", "e2e-empty", "--", *read_specialized],
                    text=True, timeout=10,
                )
                shell_commands = {
                    "env": export + shlex.join(read_specialized),
                    "exec --dry-run": dry_run,
                }
                for entry_point, script in shell_commands.items():
                    with self.subTest(entry_point=entry_point):
                        output = subprocess.check_output(["sh", "-ec", script], text=True, timeout=10)
                        self.assertEqual(output.strip(), "absent")
            self.assertIsNone(prepared["specialized"])
            self.assertIsNone(prepared["env"].get("CIFERECA_UX_SPECIALIZED_DATA"))
            self.assertFalse((root / profile["name"] / "specialized").exists())
            self.assertTrue((previous["specialized"] / "manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
