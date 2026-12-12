"""#6777 T3 complement: real package loader, source consent, nominal headless.
Standalone installed-wheel witness; no provider network, no production data.
Arguments: phase, isolated root, exact-source all-in-one ZIP.
Reopen phases reuse an existing receipt; nominal reuses the B1 root.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
import hashlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import sys
from zipfile import ZipFile

EXPECTED = os.environ['CIFERECA_EXPECTED_BUILD_SHA']
phase, root_arg, bundle_arg = sys.argv[1:]
assert phase in {'quarantine', 'consent', 'consent-reopen', 'nominal', 'nominal-reopen'}
assert len(EXPECTED) == 40 and all(c in '0123456789abcdef' for c in EXPECTED)
root, bundle = Path(root_arg).resolve(), Path(bundle_arg).resolve()
reuse = phase in {'consent-reopen', 'nominal', 'nominal-reopen'}
if reuse:
    marker = 't3-consent-receipt.json' if phase == 'consent-reopen' else 't3-synthetic-receipt.json'
    assert (root / marker).is_file() and not (root / marker).is_symlink()
else:
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
             'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
    path = root / name
    path.mkdir(mode=0o700, exist_ok=reuse)
    assert path.is_dir() and not path.is_symlink()
    os.environ[name] = str(path)
for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS'):
    os.environ.pop(name, None)
assert importlib.util.find_spec('gi') is None
violations = []
FORBIDDEN = ('gi', 'cifereca.app', 'cifereca.gui', 'cifereca.builtin_ui')

class NoUI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in FORBIDDEN):
            violations.append(fullname)
            raise ImportError('UI forbidden: ' + fullname)

sys.meta_path.insert(0, NoUI())

def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',
                 'socket.gethostbyaddr', 'socket.sendto'):
        violations.append(event)
        raise RuntimeError('network forbidden: ' + event)

sys.addaudithook(audit)
import apsw
from packaging.version import Version
import cifereca
from cifereca.config import Config
from cifereca.core import CiferecaCore
from cifereca.core.notice_c_public_search import search_public_notice_c
from cifereca.core.source_sync_consent import read_policy, scope_for_account
from cifereca.core.sync_coordination import synchronize_account_source
from cifereca.logging_utils import configure_logging
from cifereca.plugins import PackageInstaller, PackageStore, PluginManager, PluginStateStore
from cifereca.providers import ProviderConfigurationError
from cifereca.plugin_api import AttentionRequired
from cifereca.plugin_api.provider_rights_observation import ProviderRightsScope
from cifereca.startup_revision import build_identity

identity = build_identity()
assert identity['status'] == 'known' and identity['commit_sha'] == EXPECTED
assert Path(cifereca.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert Version('3.54.0') <= Version(apsw.apswversion()) < Version('3.55')
configure_logging(verbose=True)
PROFILES = ('alice', 'bob')
AMB = 't3-ambiguous'


def refuse(call, error, expected):
    try:
        call()
    except error as exc:
        assert expected in str(exc), repr(exc)
    else:
        raise AssertionError('missing refusal: ' + expected)


def configure(provider, credentials):
    config = Config(root / 'config.json')
    config.set('identities', [{'id': p, 'label': p} for p in PROFILES])
    config.set('library.directory', str(root / 'books'))
    config.set('llm.enabled', False)
    config.set('providers.accounts', [
        {'id': cred, 'provider': provider, 'identity_id': owner, 'enabled': True,
         'options': {'scenario': 'bulk', 'accounts': 'one', 'bulk_count': 1}}
        for owner, cred in credentials
    ])
    config.save()


def open_core():
    return CiferecaCore.open(config_path=root / 'config.json',
        database_path=root / 'library.sqlite', builtin_ui=False,
        diagnostics_level='detailed')


def ledger(db):
    queries = (
        'SELECT artifact_id,sha256,size FROM artifacts ORDER BY artifact_id',
        'SELECT placement_id,artifact_id,identity_id,path,state FROM placements ORDER BY placement_id',
        'SELECT source_reference_id,identity_id,provider_id,credential_id,account_id,branch_id,edition_id,right_id,reference_kind,state,evidence_ref FROM source_references ORDER BY source_reference_id',
        'SELECT origin_link_id,identity_id,artifact_id,source_reference_id,origin_kind,evidence_ref FROM origin_links ORDER BY origin_link_id',
    )
    with db._lock, db._connect() as sql:
        return [[list(r) for r in sql.execute(q)] for q in queries]


def make_archive(limit):
    # Separate module names prevent a shared module cache from impersonating a replacement.
    module = 't3_cardinality_' + str(limit)
    version = str(3-limit) + '.0.0'
    manifest = {'manifest': 1, 'package': {'id': 'org.test.t3.cardinality',
        'version': version, 'name': 'T3 offline cardinality', 'publisher': 'tests',
        'plugin_api': '>=1,<2'}, 'plugins': [{'id': 'provider.t3-ambiguous',
        'type': 'provider.library', 'version': version, 'entrypoint': module + ':PLUGIN',
        'enabled_by_default': True}]}
    source = f'''from cifereca.plugin_api import ProviderPlugin, ProviderDescriptor, ProviderCapabilities
class Fixture(ProviderPlugin):
    descriptor = ProviderDescriptor(id={AMB!r}, display_name='T3 synthetic', description='Offline', state='ready', capabilities=ProviderCapabilities(), max_accounts_per_identity={limit})
    def __init__(self): self.open_attempts = 0
    def activate(self, context): return self
    def deactivate(self): pass
    def create_session(self, **kwargs):
        self.open_attempts += 1
        raise AssertionError('quarantine validation must not create sessions')
PLUGIN = Fixture()
'''
    path = root / (module + '.zip')
    with ZipFile(path, 'w') as archive:
        archive.writestr('cifereca-plugin.json', json.dumps(manifest))
        archive.writestr(module + '.py', source)
    return path


def quarantine():
    coords = [(p, p + '-' + str(i)) for p in PROFILES for i in range(2)]
    configure(AMB, coords)
    with open_core() as core:
        db = core.storage
        original = core.plugins
        config_before = core.config.provider_accounts()
        assert db.provider_connections() == []
        assert core.library.registry.descriptors() == []
        good = original.installer.install(make_archive(2), activate=True)
        original.activate()
        old = original.service('provider.t3-ambiguous')
        assert old is not None and original.status('provider.t3-ambiguous').state == 'ready'
        assert core.library.attach_plugin_manager(original) == [AMB]
        assert sorted((r['identity_id'], r['credential_id']) for r in db.provider_connections()) == coords
        before = db.provider_connections()

        def epochs():
            return [
                db.provider_connection_epoch(
                    row['provider_id'], row['credential_id'], row['identity_id']
                )
                for row in before
            ]

        before_epochs = epochs()
        assert all(type(epoch) is int and epoch > 0 for epoch in before_epochs)
        # Real loader, distinct store: validate the new manager before replacing
        # the working publication. This does not claim atomic manager.install rollback.
        alternative = PluginManager(headless=True, builtin_ui=False,
            package_store=PackageStore(root / 'replacement-packages'),
            state_store=PluginStateStore(root / 'replacement-state.json'),
            brokers=core.brokers, diagnostics=core.diagnostics)
        try:
            bad = alternative.installer.install(make_archive(1), activate=True)
            alternative.activate()
            new = alternative.service('provider.t3-ambiguous')
            assert new is not None and new is not old
            assert new.descriptor.max_accounts_per_identity == 1
            refuse(lambda: core.library.attach_plugin_manager(alternative),
                   ProviderConfigurationError, 'limit exceeded')
            assert core.library._plugin_manager is original
            assert core.library.registry.get(AMB) is old
            assert db.provider_connections() == before
            assert epochs() == before_epochs
            assert core.config.provider_accounts() == config_before
            assert original.packages.active_version(good.manifest.package.id) == '1.0.0'
            assert old.open_attempts == new.open_attempts == 0
            assert bad.manifest.package.version == '2.0.0'
        finally:
            alternative.close()
        original.set_enabled('provider.t3-ambiguous', False)
        original.activate()
        core.library.attach_plugin_manager(original)
        assert original.service('provider.t3-ambiguous') is None
        assert core.library.registry.descriptors() == []
        assert original.packages.active_version(good.manifest.package.id) == '1.0.0'
        assert core.config.provider_accounts() == config_before
        assert epochs() == before_epochs, 'quarantine rewrote connection epochs'
        assert db.provider_connections() == before  # quarantine does not erase historical bindings
        assert ledger(db) == [[], [], [], []]
        assert db.entitlements() == [] and db.acquisitions() == []
    print(json.dumps({'quarantine': 'actual_loader', 'bindings': len(before),
                      'replacement': 'refused', 'sessions': 0}))


def install_bundle(store, only=None):
    # Independently recorded from current source manifests by the packaging
    # producer, BEFORE installation. The existing official builder supplies ZIPs.
    source_index = json.loads(bundle.with_suffix('.source.json').read_text())
    assert source_index['source_sha'] == EXPECTED
    assert source_index['bundle_sha256'] == hashlib.sha256(bundle.read_bytes()).hexdigest()
    source_packages = source_index['packages']
    assert source_packages  # compare complete current manifest inventory, not frozen count
    with ZipFile(bundle) as archive:
        manifest = json.loads(archive.read('cifereca-plugins.json'))
        assert manifest['kind'] == 'cifereca-plugin-bundle'
        assert manifest['source_git_commit'] == EXPECTED[:12]
        records = manifest['plugins']
        assert len(records) == len({r['package_id'] for r in records}) == len(source_packages)
        assert len({r['filename'] for r in records}) == len(source_packages)
        assert {r['package_id']: r['version'] for r in records} == {p: d['version'] for p, d in source_packages.items()}
        expected = {}
        for record in records:
            if only is not None and record['package_id'] != only:
                continue
            name = record['filename']
            assert Path(name).name == name and name.endswith('.zip')
            raw = archive.read('packages/' + name)
            assert len(raw) == record['size']
            assert hashlib.sha256(raw).hexdigest() == record['sha256']
            path = root / name
            assert not path.exists()
            path.write_bytes(raw)
            try:
                installed = PackageInstaller(store).install(path, activate=True)
            finally:
                path.unlink()
            pkg = installed.manifest.package
            assert (pkg.id, pkg.version) == (record['package_id'], record['version'])
            actual = {d.id: {'version': d.version, 'type': d.type}
                      for d in installed.manifest.plugins}
            assert actual == source_packages[pkg.id]['contributions'], pkg.id
            expected[pkg.id] = (pkg.version, tuple(installed.manifest.plugins))
    assert len(expected) == (1 if only else len(source_packages))
    assert store.all_packages() == {p: [v] for p, (v, _) in expected.items()}
    assert {p: store.active_version(p) for p in expected} == {p: v for p, (v, _) in expected.items()}
    return expected


def consent():
    configure('reference', [(p, 'ref-' + p) for p in PROFILES])
    store = PackageStore(root / 'plugins' / 'packages')
    install_bundle(store, only='org.cifereca.provider.reference')
    with open_core() as core:
        core.plugins.set_enabled('provider.reference', True)
        core.plugins.activate()
        core.library.attach_plugin_manager(core.plugins)
        assert core.plugins.status('provider.reference').state == 'ready'
        core.library.connect_configured()
        accounts = {a.identity_id: a for a in core.library.accounts if a.provider_id == 'reference'}
        assert set(accounts) == set(PROFILES)
        assert all(a.unique_id == 'reader-a' and a.credential_id == 'ref-' + p
                   for p, a in accounts.items())
        sync = core.brokers['sync']
        ids = {p: sync._source_id(a) for p, a in accounts.items()}
        assert ids['alice'] != ids['bob']
        sessions = {p: core.library._session_for_account(a) for p, a in accounts.items()}
        def attempts(owner):
            return sessions[owner].diagnostic_state()['staged_attempts']
        def run(owner):
            return synchronize_account_source(core.library, accounts[owner])['canonical_execution']
        def change(owner, enabled, revision=None):
            return sync.set_source_sync_consent(ids[owner], enabled=enabled, expected_revision=revision)
        for p in PROFILES:
            assert not sync.source_sync_consent(ids[p])['enabled']
            assert run(p)['downloaded'] == 0 and attempts(p) == 0
        assert core.storage.placements() == []
        first = change('alice', True)
        assert first['enabled'] and len(first['revision']) == 32
        assert run('alice')['downloaded'] == 1 and attempts('alice') == 1
        assert run('bob')['downloaded'] == 0 and attempts('bob') == 0
        assert {r['identity_id'] for r in core.storage.placements()} == {'alice'}
        off = change('alice', False, first['revision'])
        assert off['revision'] != first['revision']
        refuse(lambda: change('alice', True, first['revision']), ValueError, 'source_sync_consent_changed')
        second = change('bob', True)
        assert second['enabled']
        # The existing Reference fixture exposes this deterministic pre-write
        # hook. Revoke and re-opt-in during the actual admitted delivery: the
        # previous lease must not publish, even though the final policy is ON.
        cycles = []
        prior = ledger(core.storage)
        def revoke_in_flight():
            revoked = change('bob', False, second['revision'])
            fresh = change('bob', True, revoked['revision'])
            assert fresh['revision'] != second['revision']
            cycles.append(fresh)
        sessions['bob']._before_write = revoke_in_flight
        try:
            assert run('bob')['downloaded'] == 0
        finally:
            sessions['bob']._before_write = None
        assert len(cycles) == 1 and attempts('bob') == 1
        assert ledger(core.storage) == prior
        assert {r['identity_id'] for r in core.storage.placements()} == {'alice'}
        # Explicit NEW operation only, never automatic replay of ambiguous I/O.
        assert run('bob')['downloaded'] == 1 and attempts('bob') == 2
        assert run('alice')['downloaded'] == 0 and attempts('alice') == 1
        bob_off = change('bob', False, cycles[0]['revision'])
        placements = core.storage.placements(state='present')
        assert len(placements) == 2 and {r['identity_id'] for r in placements} == set(PROFILES)
        assert len({r['artifact_id'] for r in placements}) == 1
        state = ledger(core.storage)
        assert len(state[0]) == 1 and len(state[3]) == 2
        for p in PROFILES:
            assert any(r[1] == p and r[4] == 'provider' for r in state[3])
        assert core.storage.entitlements() == []
        policies = {p: asdict(read_policy(core.storage, scope_for_account(a))) for p, a in accounts.items()}
        assert policies['alice'] == {'mode': 'off', 'revision': off['revision']}
        assert policies['bob'] == {'mode': 'off', 'revision': bob_off['revision']}
        scopes = {p: asdict(scope_for_account(a)) for p, a in accounts.items()}
        receipt = {'pid': os.getpid(), 'ledger': state, 'policies': policies,
                   'scopes': scopes, 'config': core.config.provider_accounts()}
    (root / 't3-consent-receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    print(json.dumps({'consent': 'reference_real_delivery', 'staged_attempts': 3,
                      'revoked_in_flight': 1, 'published_deliveries': 2,
                      'profiles': 2, 'policies': 'off', 'artifacts': 1, 'placements': 2}))


def consent_reopen():
    receipt = json.loads((root / 't3-consent-receipt.json').read_text())
    assert receipt['pid'] != os.getpid()
    with open_core() as core:
        assert ledger(core.storage) == receipt['ledger']
        assert core.config.provider_accounts() == receipt['config']
        assert core.plugins.status('provider.reference').state == 'ready'
        assert core.library._sessions == {}, 'unexpected provider connection at boot'
        for p in PROFILES:
            scope = ProviderRightsScope(**receipt['scopes'][p])
            assert asdict(read_policy(core.storage, scope)) == receipt['policies'][p]
        for row in core.storage.placements(state='present'):
            artifact = core.storage.artifact_get(row['artifact_id'])
            assert hashlib.sha256(Path(row['path']).read_bytes()).hexdigest() == artifact['sha256']
        assert core.storage.entitlements() == []


def check_nominal_local(core, receipt):
    assert ledger(core.storage) == receipt['ledger']
    assert core.storage.entitlements() == [] and core.storage.acquisitions() == []
    assert sorted((r['provider'], r['id'], r['identity_id'], r['enabled'])
                  for r in core.config.provider_accounts()) == [tuple(r) for r in receipt['config']]
    for owner in PROFILES:
        path = Path(receipt['paths'][owner])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt['sha']
        ref = core.brokers['library.read'].artifact(receipt['artifact'], identity_id=owner)
        assert ref is not None and ref.filename == path.name and ref.sha256 == receipt['sha']
    assert core.brokers['library.read'].artifact(receipt['artifact'], identity_id='unrelated') is None
    assert any(asdict(hit.document) == receipt['document'] for hit in
               search_public_notice_c(core.storage, 'T3 witness public catalogue').hits)
    rows = core.brokers['diagnostics'].events(search=receipt['task_ref'], limit=100)['events']
    assert any(r.get('event_id') == receipt['event_id'] for r in rows)
    assert core.brokers['tasks'].submit(lambda control: len(core.storage.placements()),
                                        kind='library').result(timeout=30) == 2
    assert not violations, violations


def requires_http(descriptor):
    return any(dep.plugin == 'transport.http' for dep in descriptor.requires) or any(
        req.mode == 'required' and req.category == 'transport'
        and req.contract == 'cifereca.transport' and 'transport.http' in req.capabilities
        for req in descriptor.requires_contracts
    )


def nominal():
    receipt = json.loads((root / 't3-synthetic-receipt.json').read_text())
    store = PackageStore(root / 'plugins' / 'packages')
    expected = install_bundle(store)
    descriptors = {d.id: (p, version, d.type) for p, (version, ds) in expected.items() for d in ds}
    assert len(descriptors) == sum(len(ds) for _, ds in expected.values())
    with open_core() as core:
        statuses = core.plugins.statuses()
        assert not core.plugins.errors(), core.plugins.errors()
        assert {s.descriptor.id for s in statuses} == set(descriptors)
        counts = Counter()
        broken = []
        for s in statuses:
            d = s.descriptor
            assert (d.package_id, d.package_version, d.type) == descriptors[d.id]
            counts[s.state] += 1
            print(json.dumps({'package': d.package_id, 'version': d.package_version,
                'plugin': d.id, 'category': d.type, 'state': s.state, 'enabled': s.enabled,
                'reason': s.reason, 'reason_code': s.reason_code,
                'reason_detail': s.reason_detail, 'requirements_failed': [
                    {'type': r.requirement.type, 'name': r.requirement.name or r.requirement.path}
                    for r in s.requirements if not r.ok]}, sort_keys=True))
            if d.type.startswith('ui.'):
                assert s.state == 'disabled' and not s.enabled and s.reason == 'headless_ui_excluded'
                assert core.plugins.service(d.id) is None
            elif s.state in ('ready', 'degraded'):
                assert s.enabled
                if d.entrypoint:
                    assert core.plugins.service(d.id) is not None
            elif s.state == 'blocked':
                assert s.reason_code, d.id
                # The receipt retains causes; acceptance still requires review
                # of every blocked/degraded contribution. Never treat error as
                # an optional dependency merely because Core survived.
                if s.reason_code in ('binary_missing', 'python_dependency_missing', 'system_resource_missing'):
                    assert any(not r.ok for r in s.requirements), d.id
            elif s.state == 'disabled':
                assert not s.enabled and core.plugins.service(d.id) is None
                assert not d.enabled_by_default or s.reason == 'maintenance_safety_hold', d.id
            else:
                broken.append(d.id)
        print(json.dumps({'packages': len(expected), 'contributions': len(descriptors),
                          'states': dict(counts), 'unexpected': broken}, sort_keys=True))
        assert not broken, broken
        assert counts['ready'] > 0
        check_nominal_local(core, receipt)
        assert core.plugins.status('transport.http').state == 'ready'
        core.plugins.set_enabled('transport.http', False)
        core.plugins.activate()
        core.library.attach_plugin_manager(core.plugins)
        assert core.plugins.status('transport.http').state == 'disabled'
        assert core.plugins.service('transport.http') is None
        try:
            core.library._required_plugin_service('transport.http')
        except AttentionRequired as exc:
            assert exc.code in ('plugin_required', 'plugin_not_ready')
        else:
            raise AssertionError('disabled transport admitted')
        for s in core.plugins.statuses():
            if requires_http(s.descriptor):
                assert s.state not in ('ready', 'degraded'), s.descriptor.id
        check_nominal_local(core, receipt)
        inventory = {p: v for p, (v, _) in expected.items()}
    (root / 't3-nominal-receipt.json').write_text(json.dumps({'pid': os.getpid(),
        'inventory': inventory, 'contributions': len(descriptors)}), encoding='utf-8')
    assert not violations, violations


def nominal_reopen():
    receipt = json.loads((root / 't3-synthetic-receipt.json').read_text())
    nominal_receipt = json.loads((root / 't3-nominal-receipt.json').read_text())
    assert nominal_receipt['pid'] != os.getpid()
    with open_core() as core:
        assert not core.plugins.errors(), core.plugins.errors()
        assert core.plugins.packages.all_packages() == {p: [v] for p, v in nominal_receipt['inventory'].items()}
        assert len(core.plugins.statuses()) == nominal_receipt['contributions']
        assert core.plugins.status('transport.http').state == 'disabled'
        assert core.plugins.service('transport.http') is None
        assert core.plugins.state.enabled_override('transport.http') is False
        for s in core.plugins.statuses():
            if s.descriptor.type.startswith('ui.'):
                assert s.reason == 'headless_ui_excluded' and not s.enabled
                assert core.plugins.service(s.descriptor.id) is None
            if requires_http(s.descriptor):
                assert s.state not in ('ready', 'degraded')
        check_nominal_local(core, receipt)


{'quarantine': quarantine, 'consent': consent, 'consent-reopen': consent_reopen,
 'nominal': nominal, 'nominal-reopen': nominal_reopen}[phase]()
assert not violations, violations
assert not any(any(n == p or n.startswith(p + '.') for p in FORBIDDEN) for n in sys.modules)
print(json.dumps({'phase': phase, 'sha': EXPECTED, 'pid': os.getpid(), 'status': 'PASS'}))
