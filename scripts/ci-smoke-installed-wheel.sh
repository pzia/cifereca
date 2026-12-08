#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "usage: $0 <wheel>" >&2
  exit 2
fi

wheel="$1"
if [ ! -f "$wheel" ]; then
  echo "wheel not found: $wheel" >&2
  exit 2
fi

wheel="$(realpath "$wheel")"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python "$script_dir/test_ci_core_wheel_inventory.py"
python "$script_dir/ci_core_wheel_inventory.py" "$wheel"

if [ -n "${CIFERECA_SMOKE_VENV:-}" ]; then
  venv_dir="$CIFERECA_SMOKE_VENV"
  rm -rf "$venv_dir"
  cleanup=false
else
  venv_dir="$(mktemp -d "${TMPDIR:-/tmp}/cifereca-installed.XXXXXX")"
  cleanup=true
fi

if [ "$cleanup" = true ]; then
  trap 'rm -rf "$venv_dir"' EXIT
fi

python -m venv "$venv_dir"
"$venv_dir/bin/python" -m pip install --disable-pip-version-check "$wheel"
"$venv_dir/bin/python" -m pip check

(
  unset PYTHONPATH
  cd "${TMPDIR:-/tmp}"
  "$venv_dir/bin/python" -I -c "import cifereca; print(cifereca.__file__)"
  # Validate the installed wheel, outside the source checkout. An expected
  # CI SHA must be identical to the immutable receipt, not merely to HEAD
  # observed in the producer workspace after installation.
  "$venv_dir/bin/python" -I - <<'PY'
import importlib.util
import json
import os
from pathlib import Path
import sys
import cifereca
from cifereca.startup_revision import build_identity

assert Path(cifereca.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert importlib.util.find_spec('gi') is None, 'GI installed in isolated wheel venv'
receipt = Path(cifereca.__file__).with_name("_build_identity.json")
assert receipt.is_file(), "missing packaged build receipt"
data = json.loads(receipt.read_text(encoding="utf-8"))
assert data["schema_version"] == 1
assert data["build_version"] == cifereca.__version__
identity = build_identity()
expected = os.environ.get("CIFERECA_EXPECTED_BUILD_SHA")
if expected:
    assert identity["status"] == "known", identity
    assert identity["commit_sha"] == expected.lower(), (identity, expected)
    assert data["commit_sha"] == expected.lower(), data
else:
    assert identity["status"] in ("known", "unavailable")
print("installed build_identity", identity["status"], identity["commit_sha"])
PY
  "$venv_dir/bin/cifereca-cli" --help >/dev/null
  "$venv_dir/bin/cifereca-update" --help >/dev/null
  "$venv_dir/bin/cifereca-update-dev" --help >/dev/null
  "$venv_dir/bin/cifereca-plugin-test" --help >/dev/null
)

# One integrated B4 replay on Python 3.11 per exact CI wheel campaign.
# Other Python versions retain the installed-wheel smoke and inventory guard.
if [ -n "${CIFERECA_EXPECTED_BUILD_SHA:-}" ] && \
   [ "$("$venv_dir/bin/python" -I -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" = 3.11 ]; then
  [[ "$CIFERECA_EXPECTED_BUILD_SHA" =~ ^[0-9a-f]{40}$ ]]
  (
    scratch="$(mktemp -d "${TMPDIR:-/tmp}/cifereca-headless.XXXXXX")"
    trap 'rm -rf "$scratch"' EXIT
    cp "$script_dir/ci-headless-core-witness.py" "$scratch/witness.py"
    sha256sum "$scratch/witness.py"
    cd "$scratch"
    prefix=()
    if command -v sudo >/dev/null && sudo -n unshare --net -- setpriv --reuid="$(id -u)" --regid="$(id -g)" --init-groups --no-new-privs -- true; then
      prefix=(sudo -n unshare --net -- setpriv --reuid="$(id -u)" --regid="$(id -g)" --init-groups --no-new-privs --)
      echo 'B4 network isolation: OS namespace + Python audit hook'
    else
      echo 'B4 network isolation: Python audit hook only (OS isolation unavailable)'
    fi
    fail=0
    for mode in empty disabled inhibited nominal; do
      rc=0
      "${prefix[@]}" env -i PATH="$venv_dir/bin:/usr/bin:/bin" HOME="$scratch" LANG=C.UTF-8 TZ=UTC \
        CIFERECA_EXPECTED_BUILD_SHA="$CIFERECA_EXPECTED_BUILD_SHA" \
        timeout 90s "$venv_dir/bin/python" -I "$scratch/witness.py" "$mode" "$scratch/$mode" \
        > "$scratch/$mode.log" 2>&1 || rc=$?
      cat "$scratch/$mode.log"
      if [ "$rc" -eq 0 ] && grep -F '"status": "PASS"' "$scratch/$mode.log" >/dev/null; then
        printf 'B4 %s exit=%s PASS\n' "$mode" "$rc"
      else
        printf 'B4 %s exit=%s FAIL\n' "$mode" "$rc"
        fail=1
      fi
    done
    exit "$fail"
  )
fi
