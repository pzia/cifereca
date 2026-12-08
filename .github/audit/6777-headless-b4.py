"""Candidate #6777 B4. Run each mode in a fresh installed-Core interpreter.
No external provider I/O; synthetic fixtures only. Not a qualified result.
"""
import hashlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from zipfile import ZipFile

EXPECTED = 'dcd05e7be76ece2da57190a99f75ac8e1ecb56c6'
mode, root_arg = sys.argv[1:]
assert mode in {'empty', 'disabled', 'inhibited', 'nominal'}
root = Path(root_arg).resolve()
assert not root.exists(), 'new isolated directory required'
root.mkdir(mode=0o700, parents=True)
for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
    directory = root / name
    directory.mkdir(mode=0o700)
    os.environ[name] = str(directory)
for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS'):
    os.environ.pop(name, None)
assert importlib.util.find_spec('gi') is None, 'GI installed'
forbidden = ('gi', 'cifereca.app', 'cifereca.gui', 'cifereca.builtin_ui')
violations = []
class NoUI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in forbidden):
            violations.append(fullname)
            raise ImportError('UI forbidden: ' + fullname)
sys.meta_path.insert(0, NoUI())
def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr', 'socket.sendto'):
        violations.append(event)
        raise RuntimeError('network forbidden: ' + event)
sys.addaudithook(audit)
import apsw
from packaging.version import Version
from cifereca.startup_revision import build_identity
from cifereca.config import Config
from cifereca.core import CiferecaCore, search_orchestration
from cifereca.core.notice_c_public_search import search_public_notice_c
from cifereca.models import SearchResult
from cifereca.plugin_api import ProviderSearchResponse, PublicSearchNotice
from cifereca.plugins import PackageStore, PackageInstaller, PluginStateStore
assert Version('3.54.0') <= Version(apsw.apswversion()) < Version('3.55')
assert build_identity()['commit_sha'] == EXPECTED
config_path, database_path = root / 'config.json', root / 'library.sqlite'
config = Config(config_path)
config.set('identities', [{'id': p, 'label': p} for p in ('alice', 'bob')])
config.set('library.directory', str(root / 'books'))
config.set('llm.enabled', False)
config.save()
store = PackageStore(root / 'plugins' / 'packages')
state = PluginStateStore(root / 'plugins-state.json')
pid, pkg = 'test.headless-b4', 'org.test.headless-b4'
sentinel = root / 'activated'
if mode != 'empty':
    archive = root / 'fixture.zip'
    manifest = {'manifest': 1, 'package': {'id': pkg, 'version': '1.0.0', 'name': 'Headless B4', 'publisher': 'tests', 'plugin_api': '>=1,<2'}, 'plugins': [{'id': pid, 'type': 'runtime.adapter', 'entrypoint': 'b4_fixture:PLUGIN', 'enabled_by_default': True}]}
    with ZipFile(archive, 'w') as bundle:
        bundle.writestr('cifereca-plugin.json', json.dumps(manifest))
        bundle.writestr('b4_fixture.py', f'from pathlib import Path\nPath({str(sentinel)!r}).touch()\nclass P:\n def activate(self, ctx): return "ready"\n def deactivate(self): pass\nPLUGIN=P()\n')
    PackageInstaller(store).install(archive, activate=True)
    state.set_enabled(pid, mode != 'disabled')

def open_core(inhibit=False):
    return CiferecaCore.open(config_path=config_path, database_path=database_path, builtin_ui=False, no_plugins=inhibit, force_plugins=())

def assert_lifecycle(core, ready, present):
    assert bool(store.all_packages()) == present
    assert {s.descriptor.id for s in core.plugins.statuses()} == ({pid} if present else set())
    if present:
        status = core.plugins.status(pid)
        assert status.enabled is ready, status
        assert status.state == ('ready' if ready else 'disabled'), status
    assert (core.plugins.service(pid) == 'ready') is ready
    assert sentinel.exists() is ready
    assert not violations, violations

content = b'synthetic offline epub bytes for scope test'
sha = hashlib.sha256(content).hexdigest()
aid = 'sha256:' + sha
placements = {}

def seed(core):
    db = core.storage
    db.artifact_put({'artifact_id': aid, 'sha256': sha, 'size': len(content), 'media_format': 'epub', 'mime_type': 'application/epub+zip', 'metadata': {}})
    for owner in ('alice', 'bob'):
        path = root / 'books' / owner / (owner + '.epub')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        placement = db.placement_put({'artifact_id': aid, 'path': str(path), 'identity_id': owner, 'provider_id': 'local', 'source_item_id': 'shared-book', 'state': 'present', 'metadata': {'placement_kind': 'library'}})
        placements[owner] = (placement, path)
        db.catalog_entry_put({'artifact_id': aid, 'placement_id': placement, 'title': 'Shared book', 'author': 'Fixture', 'identity_id': owner, 'provider_id': 'local', 'item_id': 'shared-book', 'local_state': 'local', 'media_format': 'epub', 'metadata': {'path': str(path)}})
        db.entitlement_put({'provider_id': 'local', 'credential_id': 'cred-' + owner, 'identity_id': owner, 'item_id': 'shared-book', 'entitlement_type': 'owned', 'state': 'active', 'metadata': {'title': 'Shared book'}})
    row = SearchResult(id='public-row', record_id='b4-record', docbase='digital-books', medium='digital', title='B4 witness public catalogue', author='Fixture', type='book', format='EPUB', publisher=None, published_at=None, description=None, thumbnail_url=None, friendly_url=None, scenario='search', source_provider='bnf', source_credential='__public__', source_collection='public_catalog', source_account_id=None, owned=False, downloadable=False, download_url=None, metadata={})
    response = ProviderSearchResponse(results=[row], public_notices=(PublicSearchNotice(row),))
    rows = search_orchestration._public_rows_from_response(response, NS(provider_id='bnf', credential_id='__public__', credentials={}, _accounts=[]))
    assert len(rows) == 1
    before = db.entitlements(), db.acquisitions()
    assert search_orchestration._mirror_remote_results(NS(storage=db), rows, identity_id='alice', require_public_cover_witness=True) == 1
    assert (db.entitlements(), db.acquisitions()) == before
    db.metadata_set('test:6777', 'retained')
    db.cache_put('test:6777', 'fixture', {'value': 1}, 3600)
    return rows[0]._core_notice_canonical_cover_document_ref, before

def check_corpus(core, doc, before):
    db = core.storage
    assert db.schema_version() == 17
    assert {i.identity_id for i in core.library.identities} == {'alice', 'bob'}
    assert core.library.registry.descriptors() == []
    for owner, (placement, path) in placements.items():
        assert path.read_bytes() == content
        book = core.brokers['library.read'].book('shared-book', identity_id=owner)
        assert book is not None
        assert {p.placement_id for p in book.placements} == {placement}
        assert {p.identity_id for p in book.possessions} == {owner}
        assert core.library.identity_statistics(owner)['local_books'] == 1
    assert core.brokers['library.read'].book('shared-book', identity_id='unrelated') is None
    assert any(hit.document == doc for hit in search_public_notice_c(db, 'B4 witness public catalogue').hits)
    assert (db.entitlements(), db.acquisitions()) == before
    assert db.metadata_get('test:6777') == 'retained'
    assert db.cache_get('test:6777', 'fixture') == {'value': 1}
    assert core.brokers['tasks'].submit(lambda control: 'local').result(timeout=10) == 'local'
    try:
        core.brokers['acquisition'].acquire(None, identity_id=None)
    except ValueError as exc:
        assert str(exc) == 'identity_id_required'
    else:
        raise AssertionError('missing identity admitted')
    assert not violations, violations

ready = mode == 'nominal'
present = mode != 'empty'
with open_core(mode == 'inhibited') as core:
    assert_lifecycle(core, ready, present)
    doc, before = seed(core)
    check_corpus(core, doc, before)
    if ready:
        core.plugins.set_enabled(pid, False)
        sentinel.unlink()
        assert_lifecycle(core, False, True)
        check_corpus(core, doc, before)
with open_core(mode == 'inhibited') as core:
    assert_lifecycle(core, False, present)
    check_corpus(core, doc, before)
if mode == 'nominal':
    package_path = store.package_root(pkg)
    parked = root / 'parked-package'
    package_path.rename(parked)
    with open_core() as core:
        assert_lifecycle(core, False, False)
        check_corpus(core, doc, before)
    parked.rename(package_path)
    with open_core() as core:
        assert_lifecycle(core, False, True)
        check_corpus(core, doc, before)
    assert PluginStateStore(state.path).enabled_override(pid) is False
assert not violations, violations
assert not any(any(n == p or n.startswith(p + '.') for p in forbidden) for n in sys.modules)
print(json.dumps({'mode': mode, 'sha': EXPECTED, 'apsw': apsw.apswversion(), 'status': 'PASS'}))
