"""Cold import must not depend on prior test collection ordering."""
import os
from pathlib import Path
import subprocess
import sys


def test_library_detail_import_does_not_cycle_with_provider_health():
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(root / "src"))
    subprocess.run(
        [sys.executable, "-c", "import cifereca.gui.library_detail_controller"],
        cwd=root, env=env, check=True, timeout=30,
    )
