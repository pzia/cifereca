"""Candidate #2433 qualification: source and installed provider modules.

The native tests use the real factories/connect methods and synthetic clients.
The package test exercises the real package store and backup/restore helpers
using the exact historical source tree. No real provider or managed runtime
upgrade is claimed; run on an isolated checkout with full Git history.
"""
from contextvars import ContextVar
import hashlib
import importlib
import io
import json
import os
import socket
import subprocess
import tarfile
from pathlib import Path
import sys
from threading import Event, get_ident
from types import SimpleNamespace as NS

import pytest

from cifereca.models import Account
from tests.test_core_p1_2433_startup_parallel_connect import _pair, _run

ROOT = Path(__file__).resolve().parents[1]
BASELINE = '7660dbbecedb50c24aa7fa1fb79adff9492dc9fb'
PLUGIN_SPECS = (
    ('provider-paris', 'org.cifereca.provider.paris', 'cifereca_paris'),
    ('provider-bnf-pret', 'org.cifereca.provider.bnf-pret', 'cifereca_bnf_pret'),
)
ROOTS_ENV = 'CIFERECA_2433_QUALIFICATION_ROOTS'


def _native_modules(monkeypatch):
    raw = os.environ.get(ROOTS_ENV)
    if raw is None:
        roots = [ROOT / 'src/plugins' / spec[0] for spec in PLUGIN_SPECS]
    else:
        roots = [Path(p) for p in json.loads(raw)]
    assert len(roots) == len(PLUGIN_SPECS)
    for directory in reversed(roots):
        monkeypatch.syspath_prepend(str(directory))
    modules = []
    for directory, (_, _, name) in zip(roots, PLUGIN_SPECS):
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve() == (directory / (name + '.py')).resolve()
        modules.append(module)
    return modules


def _deny_network(*args, **kwargs):
    raise AssertionError('Network forbidden in #2433 qualification')

BNF_HTML = ('<section class="active-loans"><div class="js-loan">'
            '<a href="/resources/book-a">Synthetic novel</a>'
            '<a href="/loans/loan-a">Synthetic action</a>'
            '</div></section>')


@pytest.mark.parametrize(('fail_bnf', 'legacy_enabled', 'multi_paris'), [
    (False, False, False), (True, False, False), (False, True, False),
    (False, False, True),
])
def test_native_startup_pair(monkeypatch, fail_bnf, legacy_enabled, multi_paris):
    """Native factory/connect, concurrent or legacy serial login, ordered publication."""
    monkeypatch.setattr(socket.socket, 'connect', _deny_network)
    monkeypatch.setattr(socket.socket, 'connect_ex', _deny_network)
    paris_module, bnf_module = _native_modules(monkeypatch)
    coordinator = get_ident()
    paris_entered, bnf_entered = Event(), Event()
    context = ContextVar('synthetic_startup_context', default=None)
    clients = {'paris': []}

    class ParisClient:
        def __init__(self, **kwargs):
            self.ordinal = len(clients['paris'])
            clients['paris'].append(self)
            self.calls = []
            self.closed = False
            self.last_pairing_errors = []
            assert get_ident() == coordinator

        def login(self, username, password):
            self.calls.append('login')
            assert (username, password) == ('synthetic', 'synthetic')
            assert (get_ident() == coordinator) is (legacy_enabled or self.ordinal > 0)
            assert context.get() == 'startup'
            paris_entered.set()
            if not legacy_enabled:
                assert bnf_entered.wait(5)

        def summary(self, upstream, borrower):
            self.calls.append(('summary', upstream, borrower))
            return {'DisplayName': 'Synthetic principal', 'IsActive': True}

        def pairings(self):
            self.calls.append('pairings')
            return [Account(unique_id='linked', is_primary=False)]

        def close(self):
            self.closed = True

    class BnfClient:
        def __init__(self, **kwargs):
            clients['bnf-pret'] = self
            self.calls = []
            self.closed = False
            self._catalogue_principal = None
            assert get_ident() == coordinator

        def login(self, username, password):
            self.calls.append('login')
            assert (username, password) == ('synthetic', 'synthetic')
            assert (get_ident() == coordinator) is legacy_enabled
            assert context.get() == 'startup'
            bnf_entered.set()
            assert paris_entered.wait(5)
            if fail_bnf:
                raise RuntimeError('synthetic login failure')
            return BNF_HTML

        def clear(self):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(paris_module, 'ParisClient', ParisClient)
    monkeypatch.setattr(bnf_module, 'ReaderHTTPClient', BnfClient)
    service, _, rows = _pair({'paris': None, 'bnf-pret': None})
    plugins = {'paris': paris_module.ParisProviderPlugin(),
               'bnf-pret': bnf_module.BnfProviderPlugin()}
    for row in rows:
        row['credentials'] = {'username': 'synthetic', 'password': 'synthetic'}
    if multi_paris:
        rows.insert(1, dict(rows[0], id='paris-other-card'))
    if legacy_enabled:
        # Config's documented default accepts a missing legacy enabled flag;
        # the parallel contract intentionally falls back to serial.
        rows[0].pop('enabled')
    service.config.get = lambda key, default=None: default
    service.registry.all = lambda: list(plugins.values())
    service.registry.maybe_get = plugins.get
    service._direct_provider_manager = NS(
        service=plugins.get, status=lambda p: NS(enabled=True, state='ready'))
    service._attached_direct_providers = {
        p: (p, plugin, 'multiple') for p, plugin in plugins.items()}
    token = context.set('startup')
    try:
        result = _run(service)
        assert paris_entered.is_set() and bnf_entered.is_set()
        assert len(clients['paris']) == (2 if multi_paris else 1)
        assert all(client is not clients['bnf-pret'] for client in clients['paris'])
        assert all(client.calls == ['login', ('summary', 'SYRACUSE', ''), 'pairings']
                   for client in clients['paris'])
        assert clients['bnf-pret'].calls == ['login']
        expected = ['paris:paris-card']
        if multi_paris:
            expected.append('paris:paris-other-card')
        if not fail_bnf:
            expected.append('bnf-pret:bnf-pret-card')
        assert result['connected'] == expected
        expected_ids = ['', 'linked'] * (2 if multi_paris else 1)
        if not fail_bnf:
            expected_ids.append('bnf-pret-card')
        assert [a.unique_id for a in result['accounts']] == expected_ids
        assert result['accounts'][0].is_primary is True
        assert result['accounts'][1].is_primary is False
        assert service.primary is result['accounts'][0]
        registered = [c.args[0] for c in service.storage.provider_account_put.call_args_list]
        assert [r['account_id'] for r in registered] == [a.unique_id for a in result['accounts']]
        assert all(r['identity_id'] == 'identity-private' for r in registered)
        assert clients['bnf-pret'].closed is fail_bnf
        service.refresh_identity_loans.assert_not_called()
    finally:
        try:
            service.disconnect_configured()
        finally:
            context.reset(token)


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _package_tree(root):
    return {p.relative_to(root).as_posix(): _digest(p)
            for p in sorted(root.rglob('*')) if p.is_file()}


def test_exact_baseline_package_replacement_and_native_import(tmp_path, monkeypatch):
    """Real ZIPs/store and restored bytes, followed by a fresh native import.

    This is a package-level upgrade/restore test, not the full managed CLI
    transaction. Existing full install/rollback proofs remain distinct.
    Missing baseline history fails rather than falling back to fabricated bytes.
    """
    from cifereca import dev_updater
    from cifereca.plugins.errors import PackageInstallError
    from cifereca.plugins.packages import PackageInstaller, PackageStore
    from scripts.plugin_packaging import build_plugin_zip

    assert ROOTS_ENV not in os.environ, 'Do not recursively invoke package test'
    monkeypatch.setattr(socket.socket, 'connect', _deny_network)
    monkeypatch.setattr(socket.socket, 'connect_ex', _deny_network)
    baseline = tmp_path / 'baseline'
    baseline.mkdir()
    plugin_paths = ['src/plugins/' + spec[0] for spec in PLUGIN_SPECS]
    archive = subprocess.check_output(
        ['git', '-C', str(ROOT), 'archive', '--format=tar', BASELINE, '--', *plugin_paths],
        timeout=30,
    )
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as tar:
        tar.extractall(baseline, filter='data')

    store = PackageStore(tmp_path / 'data/plugins/packages')
    installer = PackageInstaller(store)
    monkeypatch.setattr(dev_updater, '_plugin_store_root', lambda: store.root)
    ids = [spec[1] for spec in PLUGIN_SPECS]
    before = {}
    new_archives = {}
    for directory, package_id, module in PLUGIN_SPECS:
        old_dir = baseline / 'src/plugins' / directory
        new_dir = ROOT / 'src/plugins' / directory
        old_zip = build_plugin_zip(old_dir, tmp_path / 'old-zips')
        new_zip = build_plugin_zip(new_dir, tmp_path / 'new-zips')
        installed = installer.install(old_zip)
        assert installed.manifest.package.id == package_id
        assert installed.sha256 == _digest(old_zip)
        assert store.active_version(package_id) == installed.manifest.package.version
        assert _digest(installed.root / (module + '.py')) == _digest(old_dir / (module + '.py'))
        assert 'startup_parallel_connect_v1' not in (installed.root / (module + '.py')).read_text()
        before[package_id] = _package_tree(store.package_root(package_id))
        new_archives[package_id] = (new_zip, new_dir, module)

    backup = tmp_path / 'backup'
    dev_updater._backup_plugins(ids, backup)
    for package_id in ids:
        assert _package_tree(backup / package_id) == before[package_id]

    roots = []
    for package_id in ids:
        new_zip, new_dir, module = new_archives[package_id]
        old = store.load(package_id)
        manifest = installer.inspect(new_zip)
        assert old.sha256 != _digest(new_zip)
        if old.manifest.package.version == manifest.package.version:
            with pytest.raises(PackageInstallError, match='different SHA-256'):
                installer.install(new_zip)
            assert _package_tree(store.package_root(package_id)) == before[package_id]
        installed = installer.install(new_zip, replace=True)
        assert installed.sha256 == _digest(new_zip)
        assert store.active_version(package_id) == manifest.package.version
        assert _digest(installed.root / (module + '.py')) == _digest(new_dir / (module + '.py'))
        roots.append(str(installed.root))

    # A fresh process prevents module cache from accidentally proving source
    # files instead of the active, installed plugin package. The child runs
    # only the native test, never this package transaction again.
    home = tmp_path / 'child-home'
    home.mkdir()
    env = {
        'PATH': os.defpath, 'HOME': str(home),
        'PYTHONPATH': os.pathsep.join((str(ROOT / 'src'), str(ROOT))),
        'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
        'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
        ROOTS_ENV: json.dumps(roots),
    }
    for name in ('CONFIG', 'DATA', 'CACHE', 'STATE', 'RUNTIME'):
        path = home / name.lower()
        path.mkdir(mode=0o700)
        env['XDG_' + name + ('_DIR' if name == 'RUNTIME' else '_HOME')] = str(path)
    try:
        child = subprocess.run(
            [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
             str(Path(__file__).resolve()) + '::test_native_startup_pair'],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=90,
        )
        assert child.returncode == 0, child.stdout + child.stderr
        assert '4 passed' in child.stdout, child.stdout
    finally:
        dev_updater._restore_plugins(ids, backup)
        for package_id in ids:
            assert _package_tree(store.package_root(package_id)) == before[package_id]
