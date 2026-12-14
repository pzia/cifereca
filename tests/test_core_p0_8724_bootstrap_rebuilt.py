"""Synthetic wheel fixture. Signature and Core are deliberately simulated."""
import importlib.util
import json
from pathlib import Path
import sys
import zipfile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/recovery-bootstrap.py"
spec = importlib.util.spec_from_file_location("recovery_bootstrap", SCRIPT)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


@pytest.fixture
def artifacts(tmp_path):
    wheel = tmp_path / "cifereca-1.0-py3-none-any.whl"
    identity = {"origin": "git_clean_checkout", "build_version": "1.0", "commit_sha": "a" * 40}
    core = '''import os, json
from pathlib import Path

def install_archive(archive, **kwargs):
    assert kwargs['require_official'] and kwargs['dry_run']
    assert kwargs['python'] == __import__('sys').executable
    assert 'CIFERECA_TEST_LIVE' not in os.environ
    assert not Path(os.environ['CIFERECA_INSTALL_ROOT']).exists()
    return {'ok':True,'dry_run':True,'version':'1.0', 'provenance': {
        'commit':archive.read_text(), 'verification':'official_sigstore'}}
'''
    with zipfile.ZipFile(wheel, "w") as z:
        files = {"cifereca/__init__.py": "", "cifereca/updater.py": core,
                 "cifereca/_build_identity.json": json.dumps(identity),
                 "cifereca-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: cifereca\nVersion: 1.0\n",
                 "cifereca-1.0.dist-info/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
        for path, content in files.items():
            z.writestr(path, content)
        z.writestr("cifereca-1.0.dist-info/RECORD", "\n".join(f"{path},," for path in files) + "\ncifereca-1.0.dist-info/RECORD,,\n")
    archive = tmp_path / "fixture.zip"
    archive.write_text("a" * 40)
    wb, zb = tmp_path / "wheel.bundle", tmp_path / "zip.bundle"
    wb.write_text("synthetic signature")
    zb.write_text("synthetic signature")
    cosign = tmp_path / "cosign"
    # This is not a real Cosign signature check. Do not use outside pytest.
    cosign.write_text("#!/bin/sh\nexit 0\n")
    cosign.chmod(0o755)
    return dict(python=Path(sys._base_executable), cosign=cosign, wheel=wheel,
                wheel_bundle=wb, archive=archive, archive_bundle=zb)


def test_real_venv_synthetic_signed_wheel_inspection(artifacts, monkeypatch, tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    marker = live / "keep"
    marker.write_text("unchanged")
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(live))
    monkeypatch.setenv("CIFERECA_TEST_LIVE", "forbidden")
    receipt = b.bootstrap(**artifacts)
    assert receipt["commit"] == "a" * 40
    assert receipt["activated"] is False and receipt["native_staging"] is False
    assert list(live.iterdir()) == [marker]
    assert marker.read_text() == "unchanged"


def test_mismatched_identity_refused(artifacts):
    artifacts["archive"].write_text("b" * 40)
    with pytest.raises(b.BootstrapError, match="canonical_updater_fixture_failed"):
        b.bootstrap(**artifacts)


@pytest.mark.parametrize("bad", ["wheel", "archive"])
def test_both_verifications_precede_venv(artifacts, monkeypatch, bad):
    calls = []
    def run(command, cwd, env, timeout, error):
        calls.append(error)
        if error == "explicit_python_unavailable":
            return json.dumps({"version": [3, 14, 0], "base": True})
        if error == "official_signature_failed":
            is_wheel = command[2].endswith(".whl")
            if is_wheel == (bad == "wheel"):
                raise b.BootstrapError(error)
            return ""
        pytest.fail("executed installation before successful verification")
    monkeypatch.setattr(b, "_run", run)
    with pytest.raises(b.BootstrapError, match="official_signature_failed"):
        b.bootstrap(**artifacts)
    assert calls == (["explicit_python_unavailable", "official_signature_failed"] if bad == "wheel"
                     else ["explicit_python_unavailable", "official_signature_failed", "official_signature_failed"])


def test_explicit_interpreter_no_fallback(artifacts, tmp_path):
    artifacts["python"] = tmp_path / "unavailable"
    with pytest.raises(b.BootstrapError, match="explicit_python_required"):
        b.bootstrap(**artifacts)


def test_symlink_artifact_refused(artifacts, tmp_path):
    alias = tmp_path / "alias.zip"
    alias.symlink_to(artifacts["archive"])
    artifacts["archive"] = alias
    with pytest.raises(b.BootstrapError, match="artifact_snapshot_failed"):
        b.bootstrap(**artifacts)


@pytest.fixture
def recovery_target(artifacts, tmp_path, monkeypatch):
    # Synthetic signed updater distinct from the target archive. The real
    # venv/pip boundary is exercised; updater and Cosign are test doubles.
    identity = {"origin": "git_clean_checkout", "build_version": "1.0", "commit_sha": "c" * 40}
    core = '''import os, json, sys
from pathlib import Path

def install_root():
    return Path(os.environ['CIFERECA_INSTALL_ROOT'])

def install_archive(archive, **kwargs):
    assert kwargs['require_official'] and kwargs['signature'].is_file()
    assert Path(kwargs['python']).resolve() == Path(sys._base_executable).resolve()
    assert 'CIFERECA_TEST_LIVE' not in os.environ
    if kwargs.get('dry_run'):
        return {'ok': True, 'dry_run': True, 'version': '1.0', 'provenance': {
            'verification': 'official_sigstore', 'commit': archive.read_text(), 'sha256': 'e'*64}}
    assert kwargs['reconstruction'] in [('20261214T091000Z-abcdef12', 'd'*64, 'a'*40, 'e'*64), ('direct', 'd'*64)]
    (install_root() / 'install-fixture').write_text('canonical install called')
    return {'ok':True, 'dry_run':False, 'core_ready':True, 'desktop_ready':True,
            'plugins':{'store_preserved':True}, 'cleanup':{'removed':0},
            'reconstruction':{'child_id':'20261214T091100Z-abcdef34'}}

def resume_runtime_reconstruction(identifier, *, expected_commit, expected_sha256):
    assert expected_commit == 'a'*40 and expected_sha256 == 'e'*64
    assert identifier == '20261214T091100Z-abcdef34'
    (install_root() / 'resume-fixture').write_text('canonical resume called')
    return {'ok':True, 'state':'runtime_reconstructed'}
'''
    plan = '''from pathlib import Path

def runtime_reconstruction_plan(root, identifier, *, target_commit, target_sha256):
    assert identifier in ['20261214T091000Z-abcdef12', 'direct']
    assert target_commit == 'a'*40 and target_sha256 == 'e'*64
    assert (root / 'keep').read_text() == 'unchanged'
    return {'ok':True, 'read_only':True, 'activation_authorized':False,
            'acknowledgement_sha256':'d'*64}
'''
    files = {"cifereca/__init__.py": "", "cifereca/updater.py": core,
             "cifereca/updater_runtime_reconstruction.py": plan,
             "cifereca/_build_identity.json": json.dumps(identity),
             "cifereca-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: cifereca\nVersion: 1.0\n",
             "cifereca-1.0.dist-info/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    with zipfile.ZipFile(artifacts['wheel'], 'w') as archive:
        for path, content in files.items():
            archive.writestr(path, content)
        archive.writestr("cifereca-1.0.dist-info/RECORD", "\n".join(f"{path},," for path in files) + "\ncifereca-1.0.dist-info/RECORD,,\n")
    roots = {f'target_{name}': tmp_path / name for name in ('root','data_home','config_home','bin_dir')}
    for path in roots.values(): path.mkdir()
    (roots['target_root'] / 'keep').write_text('unchanged')
    monkeypatch.setenv('CIFERECA_INSTALL_ROOT', str(tmp_path / 'not-selected'))
    monkeypatch.setenv('CIFERECA_TEST_LIVE', 'must-not-be-inherited')
    return {**artifacts, **roots, 'target_commit': 'a'*40}


@pytest.mark.parametrize('mode,identifier', [('plan','20261214T091000Z-abcdef12'),
                                             ('install','20261214T091000Z-abcdef12'),
                                             ('resume','20261214T091100Z-abcdef34'), ('plan','direct'), ('install','direct')])
def test_independent_explicit_recovery_delegates_to_canonical_wheel(recovery_target, mode, identifier):
    opts = dict(recovery_target, recovery_mode=mode, recovery_id=identifier)
    if mode == 'install': opts['acknowledgement'] = 'd'*64
    receipt = b.bootstrap(**opts)
    assert receipt['mode'] == 'recovery_'+mode and receipt['bootstrap_commit'] == 'c'*40
    assert receipt['target_commit'] == 'a'*40
    root = opts['target_root']
    assert (root / 'keep').read_text() == 'unchanged'
    assert (root / 'install-fixture').exists() == (mode == 'install')
    assert (root / 'resume-fixture').exists() == (mode == 'resume')


def test_independent_recovery_refuses_mismatched_target_commit(recovery_target):
    opts = dict(recovery_target, recovery_mode='install', recovery_id='20261214T091000Z-abcdef12',
                acknowledgement='d'*64, target_commit='b'*40)
    with pytest.raises(b.BootstrapError, match='canonical_updater_recovery_failed'):
        b.bootstrap(**opts)
    assert not (opts['target_root'] / 'install-fixture').exists()


@pytest.mark.parametrize('bad', ['acknowledgement','target_root','target_alias','mode'])
def test_independent_recovery_arguments_fail_before_signature(recovery_target, monkeypatch, bad):
    opts = dict(recovery_target, recovery_mode='install', recovery_id='20261214T091000Z-abcdef12',
                acknowledgement='d'*64)
    if bad == 'acknowledgement': opts['acknowledgement'] = None
    elif bad == 'target_root': opts['target_root'] = None
    elif bad == 'target_alias': opts['target_bin_dir'] = opts['target_root']
    else: opts['recovery_mode'] = None
    monkeypatch.setattr(b, '_run', lambda *args: pytest.fail('verification or execution before target validation'))
    with pytest.raises(b.BootstrapError): b.bootstrap(**opts)
