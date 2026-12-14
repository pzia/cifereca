"""Preserving-mode orchestration: real trees/journals, injected native gates.

This test is deliberately not a Sigstore/GTK/ABI migration witness. Native
qualification must run the same path with authentic archives and Bubblewrap.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

import pytest
from cifereca import updater as u
from cifereca import updater_runtime_reconstruction as r
from cifereca import updater_reconstruction_install as ri

PARENT = '20261214T091000Z-abcdef12'
COMMIT = 'a' * 40


def _identity(key, path):
    if not path.exists():
        return {'exists': False, 'active': None, 'versions': [], 'sha256': None, 'files': {}}
    assert path.is_dir() and not path.is_symlink()
    files = {f.relative_to(path).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
             for f in sorted(path.rglob('*')) if f.is_file()}
    active = json.loads((path / 'current.json').read_text())['active']
    return {'exists': True, 'active': active, 'versions': ['1'], 'sha256': hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(), 'files': files}


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    root = tmp_path / 'runtime'
    data = tmp_path / 'data'; config = tmp_path / 'config'; state = tmp_path / 'state'; bin_dir = tmp_path / 'bin'
    for key, path in {'CIFERECA_INSTALL_ROOT': root, 'CIFERECA_BIN_DIR': bin_dir,
                      'XDG_DATA_HOME': data, 'XDG_CONFIG_HOME': config, 'XDG_STATE_HOME': state}.items():
        monkeypatch.setenv(key, str(path))
    # The canonical package lease is used by repo tests. The extracted harness
    # substitutes it; multiprocess lock behaviour is not asserted here.
    old = root / 'releases/old'; prev = root / 'releases/prev'
    old.joinpath('.venv/bin').mkdir(parents=True); prev.mkdir()
    old.joinpath('.venv/bin/python').symlink_to(tmp_path / 'retired-python')
    root.joinpath('current').symlink_to(old); root.joinpath('previous').symlink_to(prev)
    package_root = u._plugin_packages_root()
    for key in ('fixture.shipped', 'fixture.thirdparty'):
        package = package_root / key
        package.joinpath('1').mkdir(parents=True)
        package.joinpath('1/module.py').write_text('payload = 1\n')
        package.joinpath('current.json').write_text('{"active":"1"}')
    marker = config / 'cifereca/credentials.json'; marker.parent.mkdir(parents=True); marker.write_text('fictional credential')
    settings = marker.parent / 'config.json'
    settings.write_text(json.dumps({'security': {'python_dependency_quarantine_hours': 168}, 'secret': 'fictional'}))
    monkeypatch.setattr(u, 'config_dir', lambda **kw: settings.parent, raising=False)
    library = data / 'cifereca/library.sqlite3'
    import sqlite3
    with sqlite3.connect(library) as con:
        con.execute('create table books(title text)'); con.execute("insert into books values('fixture')")
    def core_identity(path):
        if path is None: return None
        return {'path': str(path), 'name': path.name, 'version': '1.0', 'commit': COMMIT,
                'provenance': {'commit': COMMIT, 'verification': 'official_sigstore'}}
    monkeypatch.setattr(u, '_core_identity', core_identity)
    monkeypatch.setattr(u, '_package_identity_at', _identity)
    monkeypatch.setattr(u, '_package_identity', lambda key: _identity(key, package_root / key))
    inventory = ri._package_inventory(package_root)
    folder = root / 'transactions' / PARENT; folder.mkdir(parents=True)
    parent = {'schema': u.TRANSACTION_SCHEMA, 'id': PARENT, 'state': 'restoration_incomplete',
              'restoration_errors': ['runtime_smoke_failed'],
              'restoration_proof': {'structure': 'verified', 'core': 'failed', 'plugins': 'not_run'},
              'core': {'before_current': core_identity(old), 'before_previous': core_identity(prev)},
              'packages': {'fixture.shipped': {'before': inventory['fixture.shipped']}}}
    journal = folder / 'transaction.json'; journal.write_text(json.dumps(parent, indent=3)); raw = journal.read_bytes()
    monkeypatch.setattr(u._UPDATER_LOCK_DEPTH, 'count', 1, raising=False)
    monkeypatch.setattr(u, 'recovery_inspect', lambda _: {'incomplete_transactions': [
        {'id': PARENT, 'state': 'restoration_incomplete', 'reasons': ['unclassified_restoration_failure']}]})
    monkeypatch.setattr(u, '_verify_restored_transaction_state', lambda *_: None)
    plan = r.runtime_reconstruction_plan(root, PARENT)
    source = tmp_path / 'source'; source.joinpath('src/plugins').mkdir(parents=True); source.joinpath('offline-wheels').mkdir()
    source.joinpath('VERSION').write_text('1.0')
    # Real system Python path, but native venv creation and signature/wheel
    # checks are doubled; no actual dependency installation is attempted.
    python = '/usr/bin/python3'
    monkeypatch.setattr(u, '_python_version', lambda _: (3, 14, 0))
    monkeypatch.setattr(u, '_metadata', lambda _: ({}, '1.0'))
    events = []
    def venv(release, selected, *, environment, quarantine_hours):
        assert quarantine_hours == 168
        events.append('venv')
        assert environment['HOME'] != os.environ.get('HOME')
        assert environment['PIP_NO_INDEX'] == '1'
        release.joinpath('.venv/bin').mkdir(parents=True)
        release.joinpath('.venv/bin/python').symlink_to(Path(selected).resolve())
    def sandbox(stage, release, *, write_release, code, args):
        events.append('admit' if write_release else 'smoke')
        assert stage.is_relative_to(root / 'reconstruction-staging')
        assert not stage.joinpath('config/cifereca/credentials.json').exists()
        assert json.loads(stage.joinpath('config/cifereca/config.json').read_text()) == {'security': {'python_dependency_quarantine_hours': 168}}
        assert not stage.joinpath('data/cifereca/library.sqlite3').exists()
        assert ri._package_inventory(stage / 'data/cifereca/plugins/packages') == inventory
    def replace(link, target):
        temporary = link.with_name('.'+link.name+'.tmp'); temporary.symlink_to(target); os.replace(temporary, link)
        events.append(link.name)
    def launchers(_):
        events.append('launchers'); bin_dir.mkdir(exist_ok=True)
        path = bin_dir / 'cifereca'; path.write_text('#!/bin/sh\nexit 0\n'); path.chmod(0o755)
        return {'cifereca': str(path)}
    monkeypatch.setattr(u, '_create_venv', venv)
    monkeypatch.setattr(ri, '_sandbox', sandbox)
    monkeypatch.setattr(u, '_replace_symlink', replace)
    monkeypatch.setattr(u, '_write_launchers', launchers)
    monkeypatch.setattr(u, 'bin_dir', lambda: bin_dir)
    def forbidden(*args, **kwargs): raise AssertionError('ordinary restore, cleanup or live smoke invoked')
    for name in ('_gc', '_complete_transaction_restore', '_recover_incomplete_transactions', '_smoke', '_smoke_restored_plugins'):
        monkeypatch.setattr(u, name, forbidden)
    archive = tmp_path / 'release.zip'; archive.write_bytes(b'fixture signed archive')
    signature = tmp_path / 'bundle'; signature.write_bytes(b'fixture bundle')
    monkeypatch.setattr(u, 'resolve_archive', lambda path: path)
    def copy_bytes(src, dest, **kwargs): shutil.copyfile(src, dest); return hashlib.sha256(dest.read_bytes()).hexdigest()
    monkeypatch.setattr(u, '_copy_release_bytes', copy_bytes)
    monkeypatch.setattr(u, '_verify_official_release_signature', lambda *args: events.append('signature'))
    monkeypatch.setattr(u, '_extract_release', lambda *args: source)
    monkeypatch.setattr(u, '_release_plugin_manifest', lambda _: {'fixture.shipped': '1'})
    monkeypatch.setattr(u, '_official_archive_commit', lambda _: COMMIT)
    # This fixture tracks the actual live package/profile bytes, not just mocks.
    user_before = {p: p.read_bytes() for p in (marker, library, settings)}
    return {'root': root, 'old': old, 'prev': prev, 'journal': journal, 'raw': raw,
            'archive': archive, 'signature': signature, 'python': python, 'plan': plan,
            'source': source, 'events': events, 'inventory': inventory,
            'package_root': package_root, 'user_before': user_before, 'settings': settings}


def _install(s):
    return u.install_archive(s['archive'], python=s['python'], signature=s['signature'], require_official=True,
                             reconstruction=(PARENT, s['plan']['acknowledgement_sha256']))


def _assert_user_unchanged(s):
    assert ri._package_inventory(s['package_root']) == s['inventory']
    for path, raw in s['user_before'].items(): assert path.read_bytes() == raw
    assert s['old'].is_dir() and s['prev'].is_dir()


def _child(s):
    children = [p for p in (s['root'] / 'transactions').iterdir() if p.name != PARENT]
    assert len(children) == 1
    return children[0], json.loads((children[0] / 'transaction.json').read_text())


def test_signed_archive_canonical_install_preserves_user_bytes(recovery):
    s = recovery; result = _install(s)
    folder, child = _child(s)
    assert result['plugins']['store_preserved'] is True and result['cleanup']['removed'] == 0
    assert child['state'] == 'applied' and child['recovery_stage']['package_ids'] == sorted(s['inventory'])
    assert child['packages']['fixture.thirdparty']['before'] == child['packages']['fixture.thirdparty']['after']
    assert folder.joinpath('reconstruction-parent.json').read_bytes() == s['raw']
    assert json.loads(s['journal'].read_text())['state'] == 'runtime_reconstructed'
    assert s['root'].joinpath('current').resolve() == Path(result['release'])
    assert s['events'].index('signature') < s['events'].index('venv') < s['events'].index('admit') < s['events'].index('current')
    assert s['events'].index('smoke') < s['events'].index('current')
    _assert_user_unchanged(s)


@pytest.mark.parametrize('point', ['journal', 'previous', 'current', 'launchers', 'applied'])
def test_resume_from_each_durable_activation_boundary(recovery, monkeypatch, point):
    s = recovery
    if point == 'journal':
        original = ri.activate_prepared
        def fail(*args): raise KeyboardInterrupt()
        monkeypatch.setattr(ri, 'activate_prepared', fail)
    elif point in {'previous','current'}:
        original = u._replace_symlink
        def fail(link, target):
            original(link, target)
            if link.name == point: raise KeyboardInterrupt()
        monkeypatch.setattr(u, '_replace_symlink', fail)
    elif point == 'launchers':
        original = u._write_launchers
        def fail(root): original(root); raise KeyboardInterrupt()
        monkeypatch.setattr(u, '_write_launchers', fail)
    else:
        original = r.finish_child
        def fail(*args): raise KeyboardInterrupt()
        monkeypatch.setattr(r, 'finish_child', fail)
    with pytest.raises(KeyboardInterrupt): _install(s)
    folder, child = _child(s)
    assert s['journal'].read_bytes() == s['raw']
    _assert_user_unchanged(s)
    if point == 'journal': monkeypatch.setattr(ri, 'activate_prepared', original)
    elif point in {'previous','current'}: monkeypatch.setattr(u, '_replace_symlink', original)
    elif point == 'launchers': monkeypatch.setattr(u, '_write_launchers', original)
    else: monkeypatch.setattr(r, 'finish_child', original)
    result = u.resume_runtime_reconstruction(child['id'])
    assert result['state'] == 'runtime_reconstructed'
    assert result['child_id'] == child['id']
    assert u.resume_runtime_reconstruction(child['id']) == result
    assert s['events'].count('venv') == 1 and s['events'].count('admit') == 1
    _assert_user_unchanged(s)


@pytest.mark.parametrize('failure', ['unsigned', 'signature', 'commit', 'admission', 'smoke', 'wrong_ack'])
def test_refuses_before_activation(recovery, monkeypatch, failure):
    s = recovery
    if failure == 'unsigned':
        with pytest.raises(u.UpdateError):
            u.install_archive(s['archive'], python=s['python'], reconstruction=(PARENT, s['plan']['acknowledgement_sha256']))
    else:
        def fail(*args, **kwargs): raise u.UpdateError('injected')
        if failure == 'signature': monkeypatch.setattr(u, '_verify_official_release_signature', fail)
        elif failure == 'commit': monkeypatch.setattr(u, '_official_archive_commit', lambda _: 'b'*40)
        elif failure in {'admission','smoke'}:
            original = ri._sandbox
            def sandbox(*args, **kwargs):
                if kwargs['write_release'] == (failure == 'admission'): fail()
                return original(*args, **kwargs)
            monkeypatch.setattr(ri, '_sandbox', sandbox)
        else: s['plan']['acknowledgement_sha256'] = '0'*64
        with pytest.raises(u.UpdateError): _install(s)
    assert s['root'].joinpath('current').resolve() == s['old']
    assert s['journal'].read_bytes() == s['raw']
    assert 'current' not in s['events']
    assert len(list((s['root'] / 'transactions').iterdir())) == 1
    _assert_user_unchanged(s)


@pytest.mark.parametrize('tamper', ['candidate', 'package', 'backup', 'pointer', 'marker', 'other_tx'])
def test_resume_refuses_changed_evidence(recovery, monkeypatch, tamper):
    s = recovery; original = ri.activate_prepared
    def fail(*args): raise KeyboardInterrupt()
    monkeypatch.setattr(ri, 'activate_prepared', fail)
    with pytest.raises(KeyboardInterrupt): _install(s)
    monkeypatch.setattr(ri, 'activate_prepared', original)
    folder, child = _child(s); candidate = Path(child['core']['after']['path'])
    if tamper == 'candidate': candidate.joinpath('VERSION').write_text('tampered')
    elif tamper == 'package': s['package_root'].joinpath('fixture.thirdparty/1/module.py').write_text('changed')
    elif tamper == 'backup': folder.joinpath('plugins/fixture.shipped/1/module.py').write_text('changed')
    elif tamper == 'pointer': u._replace_symlink(s['root'] / 'previous', candidate)
    elif tamper == 'marker': candidate.joinpath(u.TRANSACTION_FILE).write_text('{}')
    else:
        other = s['root'] / 'transactions/20261214T101000Z-cccccccc'; other.mkdir()
        other.joinpath('transaction.json').write_text(json.dumps({'id': other.name, 'schema': u.TRANSACTION_SCHEMA, 'state': 'applying'}))
    with pytest.raises(u.UpdateError): u.resume_runtime_reconstruction(child['id'])
    assert s['root'].joinpath('current').resolve() == s['old']
    assert s['journal'].read_bytes() == s['raw']


def test_direct_source_cannot_claim_archive_verification(recovery):
    s = recovery
    with pytest.raises(u.UpdateError, match='verified_archive_required'):
        u.install_source(s['source'], python=s['python'], provenance={'verification': 'official_sigstore', 'commit': COMMIT},
                         _reconstruction=(PARENT, s['plan']['acknowledgement_sha256']))
    assert s['events'] == []


def test_seal_detects_mode_and_symlink_changes(tmp_path):
    release = tmp_path / 'release'; release.joinpath('.venv/bin').mkdir(parents=True)
    path = release / 'payload'; path.write_bytes(b'payload')
    release.joinpath('.venv/bin/python').symlink_to('/usr/bin/python3')
    digest = ri._generation_digest(release)
    path.chmod(0o700)
    assert ri._generation_digest(release) != digest
    release.joinpath('foreign').symlink_to(path)
    with pytest.raises(u.UpdateError, match='symlink_unsafe'): ri._generation_digest(release)


@pytest.mark.parametrize('hours', [0, -1, True, '168', None, 10**30])
def test_invalid_live_quarantine_refused_before_activation(recovery, hours):
    s = recovery
    s['settings'].write_text(json.dumps({'security': {'python_dependency_quarantine_hours': hours}}))
    with pytest.raises(u.UpdateError, match='dependency_quarantine_configuration_invalid'):
        _install(s)
    assert u._symlink_target(s['root'] / 'current') == s['old']
    assert s['journal'].read_bytes() == s['raw']
    assert 'venv' not in s['events']


def test_live_quarantine_symlink_refused(recovery):
    s = recovery
    settings = s['settings']; foreign = settings.with_name('foreign.json')
    settings.rename(foreign); settings.symlink_to(foreign)
    with pytest.raises(u.UpdateError, match='recovery_quarantine_configuration_unsafe'):
        _install(s)
    assert 'venv' not in s['events']
    assert u._symlink_target(s['root'] / 'current') == s['old']


def test_quarantine_change_prevents_resume(recovery, monkeypatch):
    s = recovery
    original = ri.activate_prepared
    def interrupt(*args):
        raise KeyboardInterrupt()
    monkeypatch.setattr(ri, 'activate_prepared', interrupt)
    with pytest.raises(KeyboardInterrupt):
        _install(s)
    folder, child = _child(s)
    assert child['state'] == 'prepared' and child['recovery_stage']['quarantine_hours'] == 168
    monkeypatch.setattr(ri, 'activate_prepared', original)
    s['settings'].write_text(json.dumps({'security': {'python_dependency_quarantine_hours': 336}}))
    with pytest.raises(u.UpdateError, match='recovery_quarantine_policy_changed'):
        u.resume_runtime_reconstruction(folder.name)
    assert u._symlink_target(s['root'] / 'current') == s['old']
    assert s['journal'].read_bytes() == s['raw']
