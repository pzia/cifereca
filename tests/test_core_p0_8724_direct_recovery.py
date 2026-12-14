"""Direct incident recovery; native gates doubled, actual fixture journals."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

import pytest
from cifereca import updater as u
from cifereca import updater_runtime_reconstruction as r
from cifereca import updater_reconstruction_install as ri
from cifereca import updater_direct_recovery as direct
from tests.test_core_p0_8724_reconstruction_install import recovery, _assert_user_unchanged, PARENT

TARGET = 'b' * 40


@pytest.fixture
def direct_case(recovery, monkeypatch):
    s = recovery
    # Remove only the synthetic parent, to model the original OS incident.
    shutil.rmtree(s['journal'].parent)
    _configure_new_core(s, monkeypatch)
    s['plan'] = r.runtime_reconstruction_plan(s['root'], 'direct', target_commit=TARGET, target_sha256=s['sha256'])
    return s


def _configure_new_core(s, monkeypatch):
    old_identity = u._core_identity
    def identity(path):
        if path is not None and '-recovery-' in path.name:
            record = json.loads((path / '.cifereca-install.json').read_text())
            return {'path': str(path), 'name': path.name, 'version': record['version'],
                    'commit': record['provenance']['commit'], 'provenance': record['provenance']}
        return old_identity(path)
    monkeypatch.setattr(u, '_core_identity', identity)
    monkeypatch.setattr(u, '_official_archive_commit', lambda _: TARGET)
    monkeypatch.setattr(u, '_metadata', lambda _: ({}, '2.0'))
    s['sha256'] = hashlib.sha256(s['archive'].read_bytes()).hexdigest()


def install(s):
    return u.install_archive(s['archive'], python=s['python'], signature=s['signature'], require_official=True,
                             reconstruction=('direct', s['plan']['acknowledgement_sha256']))


def journals(s):
    return {p.name: json.loads((p/'transaction.json').read_text()) for p in (s['root']/'transactions').iterdir()}


def test_direct_signed_new_core(direct_case):
    s = direct_case
    assert journals(s) == {}
    result = install(s)
    assert result['ok'] and result['version'] == '2.0'
    rows = journals(s)
    child = next(t for t in rows.values() if t['state']=='applied')
    parent = next(t for t in rows.values() if t['state']=='runtime_reconstructed')
    assert child['core']['after']['commit'] == TARGET
    assert child['core']['after']['provenance']['sha256'] == s['sha256']
    assert parent['direct_intent']['target'] == {'commit':TARGET,'sha256':s['sha256']}
    assert 'restoration_proof' not in parent
    assert r.validate_terminal_parent(s['root'], parent['id']) == child['id']
    r.guard_pending_reconstruction(s['root'])
    _assert_user_unchanged(s)
    assert not (s['old']/'.venv/bin/python').exists()


@pytest.mark.parametrize('change', ['target_commit','archive_bytes','packages','policy','healthy','pointer','pending'])
def test_direct_plan_change_refused(direct_case, monkeypatch, change):
    s = direct_case
    if change == 'target_commit': monkeypatch.setattr(u, '_official_archive_commit', lambda _: 'c'*40)
    elif change == 'archive_bytes': s['archive'].write_bytes(b'different signed fixture')
    elif change == 'packages': (s['package_root']/'fixture.shipped/1/module.py').write_text('different')
    elif change == 'policy': s['settings'].write_text('{"security":{"python_dependency_quarantine_hours":169}}')
    elif change == 'healthy':
        py=s['old']/'.venv/bin/python';py.unlink();py.symlink_to('/usr/bin/python3')
    elif change == 'pointer': u._replace_symlink(s['root']/'previous', s['old'])
    elif change == 'pending':
        folder=s['root']/'transactions'/PARENT;folder.mkdir();(folder/'transaction.json').write_text(json.dumps({'schema':u.TRANSACTION_SCHEMA,'id':PARENT,'state':'applying'}))
    with pytest.raises(u.UpdateError): install(s)
    assert (s['root']/'current').resolve()==s['old']
    assert not any(t.get('direct_intent') for t in journals(s).values())


def test_direct_crash_after_intent_retry(direct_case, monkeypatch):
    s=direct_case; create=u._create_update_transaction
    def crash(*a, **k): raise KeyboardInterrupt()
    monkeypatch.setattr(u,'_create_update_transaction',crash)
    with pytest.raises(KeyboardInterrupt): install(s)
    rows=journals(s);assert len(rows)==1
    identifier, parent=next(iter(rows.items()));assert parent['state']=='recovery_intent'
    original=(s['root']/'transactions'/identifier/'transaction.json').read_bytes()
    with pytest.raises(u.UpdateError): r.guard_pending_reconstruction(s['root'])
    assert direct.plan(s['root'],TARGET,s['sha256'])['existing_intent']==identifier
    monkeypatch.setattr(u,'_create_update_transaction',create)
    assert install(s)['ok']
    child=next(t for t in journals(s).values() if t['state']=='applied')
    assert (s['root']/'transactions'/child['id']/'reconstruction-parent.json').read_bytes()==original
    _assert_user_unchanged(s)


def test_direct_resume_after_child_prepared(direct_case, monkeypatch):
    s=direct_case; activate=ri.activate_prepared
    def crash(*a, **k): raise KeyboardInterrupt()
    monkeypatch.setattr(ri,'activate_prepared',crash)
    with pytest.raises(KeyboardInterrupt): install(s)
    child=next(t for t in journals(s).values() if t['state']=='prepared')
    with pytest.raises(u.UpdateError): install(s)
    monkeypatch.setattr(ri,'activate_prepared',activate)
    assert u.resume_runtime_reconstruction(child['id'])['ok']
    assert r.validate_terminal_parent(s['root'],child['runtime_reconstruction']['parent_id'])==child['id']
    _assert_user_unchanged(s)


def test_direct_resume_tampered_target_refused(direct_case, monkeypatch):
    s=direct_case; activate=ri.activate_prepared
    def crash(*a, **k): raise KeyboardInterrupt()
    monkeypatch.setattr(ri,'activate_prepared',crash)
    with pytest.raises(KeyboardInterrupt): install(s)
    child=next(t for t in journals(s).values() if t['state']=='prepared')
    child['core']['after']['provenance']['sha256']='f'*64
    path=s['root']/'transactions'/child['id']/'transaction.json';path.write_text(json.dumps(child))
    monkeypatch.setattr(ri,'activate_prepared',activate)
    with pytest.raises(u.UpdateError): u.resume_runtime_reconstruction(child['id'])
    assert (s['root']/'current').resolve()==s['old']


@pytest.mark.parametrize('altered', [False, True])
def test_existing_parent_with_explicit_new_signed_target(recovery, monkeypatch, altered):
    s = recovery
    _configure_new_core(s, monkeypatch)
    plan = r.runtime_reconstruction_plan(s['root'], PARENT, target_commit=TARGET, target_sha256=s['sha256'])
    if altered:
        s['archive'].write_bytes(b'different target archive')
    def run():
        return u.install_archive(s['archive'], python=s['python'], signature=s['signature'], require_official=True,
            reconstruction=(PARENT, plan['acknowledgement_sha256'], TARGET, s['sha256']))
    if altered:
        with pytest.raises(u.UpdateError): run()
        assert (s['root']/'current').resolve()==s['old']
        assert s['journal'].read_bytes()==s['raw']
    else:
        assert run()['ok']
        child = next(t for t in journals(s).values() if t['state']=='applied')
        assert child['runtime_reconstruction']['schema']==2
        assert child['runtime_reconstruction']['target']=={'commit':TARGET,'sha256':s['sha256']}
        assert r.validate_terminal_parent(s['root'], PARENT)==child['id']
    _assert_user_unchanged(s)


def test_direct_crash_during_unpublished_snapshot_can_retry(direct_case, monkeypatch):
    s = direct_case; original = u._package_identity
    # The full child journal has not been published; preserve partial snapshot
    # in staging without poisoning canonical transaction inventory.
    def interrupted(key):
        raise KeyboardInterrupt()
    monkeypatch.setattr(u, '_package_identity', interrupted)
    with pytest.raises(KeyboardInterrupt): install(s)
    assert len(journals(s)) == 1
    assert next(iter(journals(s).values()))['state'] == 'recovery_intent'
    partials = list((s['root']/'reconstruction-staging').glob('runtime-*/.*.tmp'))
    assert partials and all(p.is_dir() for p in partials)
    monkeypatch.setattr(u, '_package_identity', original)
    assert install(s)['ok']
    assert all(p.is_dir() for p in partials)
    _assert_user_unchanged(s)


def test_direct_locked_resume_requires_exact_verified_target(direct_case, monkeypatch):
    s=direct_case; activate=ri.activate_prepared
    def crash(*a, **k): raise KeyboardInterrupt()
    monkeypatch.setattr(ri,'activate_prepared',crash)
    with pytest.raises(KeyboardInterrupt): install(s)
    child=next(t for t in journals(s).values() if t['state']=='prepared')
    monkeypatch.setattr(ri,'activate_prepared',activate)
    with pytest.raises(u.UpdateError):
        u.resume_runtime_reconstruction(child['id'], expected_commit=TARGET, expected_sha256='0'*64)
    assert (s['root']/'current').resolve()==s['old']
    assert u.resume_runtime_reconstruction(child['id'], expected_commit=TARGET, expected_sha256=s['sha256'])['ok']
    _assert_user_unchanged(s)


def test_direct_preserves_applied_historical_journal(direct_case):
    s=direct_case
    root=s['root']; folder=root/'transactions'/PARENT;folder.mkdir()
    tx={'schema':u.TRANSACTION_SCHEMA,'id':PARENT,'state':'applied',
        'core':{'before_current':None,'before_previous':None,'after':u._core_identity(s['old'])},'packages':{}}
    journal=folder/'transaction.json'; journal.write_text(json.dumps(tx,indent=2)); original=journal.read_bytes()
    marker=s['old']/u.TRANSACTION_FILE;marker.write_text(json.dumps({'schema':1,'id':PARENT}))
    s['plan']=direct.plan(root,TARGET,s['sha256'])
    assert install(s)['ok']
    assert journal.read_bytes()==original and marker.is_file()
    assert len(journals(s))==3
    _assert_user_unchanged(s)


def test_direct_without_previous_pointer(direct_case):
    s=direct_case
    (s['root']/'previous').unlink()
    s['plan']=direct.plan(s['root'],TARGET,s['sha256'])
    assert install(s)['ok']
    parent=next(t for t in journals(s).values() if t['state']=='runtime_reconstructed')
    assert parent['core']['before_previous'] is None
    assert (s['root']/'previous').resolve()==s['old']
    _assert_user_unchanged(s)


@pytest.mark.parametrize('known', [True, False])
def test_direct_installed_github_provenance(direct_case, monkeypatch, known):
    s=direct_case; previous=u._core_identity
    def identity(path):
        row=previous(path)
        if row is not None and path==s['old']:
            row['provenance']={'type':'github','repository':'pzia/cifereca' if known else 'other/repository','commit':row['commit']}
        return row
    monkeypatch.setattr(u,'_core_identity',identity)
    if known:
        s['plan']=direct.plan(s['root'],TARGET,s['sha256'])
        assert install(s)['ok']
        _assert_user_unchanged(s)
    else:
        with pytest.raises(u.UpdateError): direct.plan(s['root'],TARGET,s['sha256'])
        assert journals(s)=={}


def _hold_package_lease(path, ready, release):
    from cifereca.core.plugin_package_mutation_lock import package_mutation_lease
    with package_mutation_lease(path):
        ready.set()
        if not release.wait(20):
            raise RuntimeError('lease test timeout')


def test_direct_real_multiprocess_package_lease_contention(direct_case, monkeypatch):
    from contextlib import contextmanager
    import multiprocessing
    from cifereca.core.plugin_package_mutation_lock import package_mutation_lease, PackageMutationLeaseError
    s=direct_case
    @contextmanager
    def canonical_lease():
        try:
            with package_mutation_lease(s['package_root']):
                yield
        except PackageMutationLeaseError:
            raise u.UpdateError('updater_package_mutation_lock_unavailable') from None
    # The extracted harnais supplies the wrapper; the lease is the unmodified
    # canonical kernel-backed implementation from the exact base blob.
    monkeypatch.setattr(u, '_trusted_package_lease', canonical_lease)
    ctx=multiprocessing.get_context('spawn'); ready=ctx.Event(); release=ctx.Event()
    writer=ctx.Process(target=_hold_package_lease,args=(s['package_root'],ready,release))
    writer.start()
    try:
        assert ready.wait(10)
        with pytest.raises(u.UpdateError, match='updater_package_mutation_lock_unavailable'): install(s)
        assert journals(s)=={}
        assert 'venv' not in s['events']
        assert (s['root']/'current').resolve()==s['old']
    finally:
        release.set();writer.join(10)
        if writer.is_alive(): writer.terminate();writer.join(5)
    assert writer.exitcode==0
    assert install(s)['ok']
    _assert_user_unchanged(s)
