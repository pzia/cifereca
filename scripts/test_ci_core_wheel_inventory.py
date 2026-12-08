"""Positive and negative ZIP witnesses for the Core wheel boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from ci_core_wheel_inventory import REQUIRED, validate_wheel


class CoreWheelInventoryTests(unittest.TestCase):
    def wheel(self, directory, *, extra=(), missing=()):
        path = Path(directory) / 'cifereca-1.0-py3-none-any.whl'
        names = REQUIRED | {f'cifereca-1.0.dist-info/{p}' for p in
                            ('METADATA', 'WHEEL', 'RECORD', 'entry_points.txt')}
        with ZipFile(path, 'w') as archive:
            for name in sorted((names | set(extra)) - set(missing)):
                archive.writestr(name, b'fixture')
        return path

    def test_core_framework_and_builtin_ui_are_admitted(self):
        with TemporaryDirectory() as root:
            path = self.wheel(root, extra=('cifereca/plugins/manager.py', 'cifereca/builtin_ui/pages.py'))
            self.assertEqual(validate_wheel(path), len(REQUIRED) + 6)

    def test_foreign_namespaces_and_plugin_manifests_are_refused(self):
        for name in ('plugins/provider/test.py', 'plugins/provider/tests/test.py',
                     'src/plugins/provider/cifereca-plugin.json', 'foreign.py',
                     'cifereca/foreign/cifereca-plugin.json', 'cifereca/../plugins/p.py'):
            with self.subTest(name=name), TemporaryDirectory() as root:
                with self.assertRaisesRegex(ValueError, 'foreign wheel entries'):
                    validate_wheel(self.wheel(root, extra=(name,)))

    def test_missing_core_data_is_refused(self):
        with TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError, 'missing Core wheel entries'):
                validate_wheel(self.wheel(root, missing=('cifereca/_build_identity.json',)))


if __name__ == '__main__':
    unittest.main()
