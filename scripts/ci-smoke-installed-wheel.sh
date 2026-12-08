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

    # #6777 T3: the source producer is separate from the installed runtime.
    # Preserve B4 outcomes and run the independent branches even if one fails.
    prepare_t3() {
      local repo_dir
      repo_dir="$(cd "$script_dir/.." && pwd)" || return 1
      [[ "$(git -C "$repo_dir" rev-parse HEAD)" == "$CIFERECA_EXPECTED_BUILD_SHA" ]] || return 1
      [[ -z "$(git -C "$repo_dir" status --porcelain --untracked-files=no)" ]] || return 1
      cp "$repo_dir/tests/headless_t3_witness.py" "$scratch/t3-witness.py" || return 1
      cp "$repo_dir/tests/headless_t3_packages.py" "$scratch/t3-packages.py" || return 1
      sha256sum "$scratch/t3-witness.py" "$scratch/t3-packages.py" || return 1
      "$venv_dir/bin/python" -m py_compile "$scratch/t3-witness.py" "$scratch/t3-packages.py" || return 1
      "$venv_dir/bin/python" "$script_dir/package-all-in-one.py" --out "$scratch" --name t3-plugins.zip || return 1
      "$venv_dir/bin/python" -I - "$repo_dir" "$scratch/t3-plugins.zip" "$CIFERECA_EXPECTED_BUILD_SHA" <<'PY_INDEX'
import hashlib, json, sys
from pathlib import Path
repo, bundle, sha = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
packages = {}
plugin_ids = set()
for path in sorted((repo / 'src/plugins').glob('*/cifereca-plugin.json')):
    m = json.loads(path.read_text(encoding='utf-8'))
    p = m['package']
    assert p['id'] not in packages
    contributions = {d['id']: {'version': d.get('version', p['version']), 'type': d['type']} for d in m['plugins']}
    assert len(contributions) == len(m['plugins'])
    assert not plugin_ids.intersection(contributions)
    plugin_ids.update(contributions)
    packages[p['id']] = {'version': p['version'], 'contributions': contributions}
assert packages
index = {'source_sha': sha, 'bundle_sha256': hashlib.sha256(bundle.read_bytes()).hexdigest(), 'packages': packages}
sidecar = bundle.with_suffix('.source.json')
sidecar.write_text(json.dumps(index, sort_keys=True), encoding='utf-8')
print('T3 source package count', len(packages), 'contributions', len(plugin_ids),
      'bundle SHA256', index['bundle_sha256'], 'source index SHA256', hashlib.sha256(sidecar.read_bytes()).hexdigest())
PY_INDEX
    }
    run_t3() {
      local script="$1" phase="$2" target="$3" rc=0
      shift 3
      "${prefix[@]}" env -i PATH="$venv_dir/bin:/usr/bin:/bin" HOME="$scratch" LANG=C.UTF-8 TZ=UTC \
        CIFERECA_EXPECTED_BUILD_SHA="$CIFERECA_EXPECTED_BUILD_SHA" \
        timeout --kill-after=5s 180s "$venv_dir/bin/python" -I "$scratch/$script" "$phase" "$target" "$@" \
        > "$scratch/t3-$phase.log" 2>&1 || rc=$?
      cat "$scratch/t3-$phase.log"
      if [ "$rc" -eq 0 ] && "$venv_dir/bin/python" -I - "$scratch/t3-$phase.log" "$phase" "$CIFERECA_EXPECTED_BUILD_SHA" <<'PY_VERDICT'
import json, sys
from pathlib import Path
log, phase, sha = sys.argv[1:]
receipts = []
for line in Path(log).read_text(encoding='utf-8', errors='replace').splitlines():
    try:
        row = json.loads(line)
    except ValueError:
        continue
    if isinstance(row, dict) and 'phase' in row and 'sha' in row and 'status' in row:
        receipts.append(row)
assert len(receipts) == 1, receipts
r = receipts[0]
assert r['phase'] == phase and r['sha'] == sha and r['status'] == 'PASS', r
assert type(r.get('pid')) is int and r['pid'] > 0, r
PY_VERDICT
      then
        printf 'T3 %s exit=%s PASS\n' "$phase" "$rc"
        return 0
      fi
      printf 'T3 %s exit=%s FAIL\n' "$phase" "$rc"
      return 1
    }
    not_run_t3() {
      local phase
      for phase in "$@"; do
        printf 'T3 %s NOT RUN\n' "$phase"
      done
    }
    # The nominal graph can launch subprocesses: Python-only isolation is
    # insufficient. Never run T3 outside the OS namespace.
    if [ "${#prefix[@]}" -eq 0 ]; then
      echo 'T3 BLOCKED: OS network namespace unavailable' >&2
      not_run_t3 seed reopen nominal nominal-reopen quarantine consent consent-reopen
      fail=1
    elif ! prepare_t3; then
      echo 'T3 BLOCKED: exact-source bundle preparation failed' >&2
      not_run_t3 seed reopen nominal nominal-reopen quarantine consent consent-reopen
      fail=1
    else
      if run_t3 t3-witness.py seed "$scratch/t3"; then
        if run_t3 t3-witness.py reopen "$scratch/t3"; then
          if run_t3 t3-packages.py nominal "$scratch/t3" "$scratch/t3-plugins.zip"; then
            run_t3 t3-packages.py nominal-reopen "$scratch/t3" "$scratch/t3-plugins.zip" || fail=1
          else
            fail=1
            not_run_t3 nominal-reopen
          fi
        else
          fail=1
          not_run_t3 nominal nominal-reopen
        fi
      else
        fail=1
        not_run_t3 reopen nominal nominal-reopen
      fi
      run_t3 t3-packages.py quarantine "$scratch/t3-quarantine" "$scratch/t3-plugins.zip" || fail=1
      if run_t3 t3-packages.py consent "$scratch/t3-consent" "$scratch/t3-plugins.zip"; then
        run_t3 t3-packages.py consent-reopen "$scratch/t3-consent" "$scratch/t3-plugins.zip" || fail=1
      else
        fail=1
        not_run_t3 consent-reopen
      fi
    fi
    exit "$fail"
  )
fi
