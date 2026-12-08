"""Candidate #6777 T3. Run seed then reopen in distinct installed-Core processes.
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

EXPECTED = os.environ['CIFERECA_EXPECTED_BUILD_SHA']
mode, root_arg = sys.argv[1:]
assert mode in {'seed', 'reopen'}
root = Path(root_arg).resolve()
if mode == 'seed':
    assert not root.exists(), 'new isolated directory required'
    root.mkdir(mode=0o700, parents=True)
else:
    assert root.is_dir() and (root / 't3-synthetic-receipt.json').is_file()
for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
    directory = root / name
    directory.mkdir(mode=0o700, exist_ok=(mode == 'reopen'))
    assert directory.is_dir() and not directory.is_symlink()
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
assert Version('3.54.0') <= Version(apsw.apswversion()) < Version('3.55')
assert build_identity()['commit_sha'] == EXPECTED
from dataclasses import asdict, replace
from io import BytesIO
from zipfile import ZIP_STORED, ZipInfo
from cifereca.core.canonical_publication import publish_completed_acquisition
from cifereca.core.source_convergence import SourceKey
from cifereca.plugin_api.provider_rights_observation import (
    ProviderRightsScope, ProviderRightObservation, ProviderRightsSnapshot,
)
from cifereca.plugin_api import AttentionRequired
from cifereca.providers import ProviderConfigurationError
from cifereca.providers.base import ProviderPlugin, ProviderDescriptor, ProviderCapabilities
from cifereca.logging_utils import configure_logging
from cifereca.paths import log_file
from cifereca.diagnostic_task_context import diagnostic_task_reference

PROFILES = ('alice', 'bob')
BOOKS, AMBIGUOUS = 't3-books', 't3-ambiguous'
STAMP = '2026-10-28T08:00:00+00:00'


def epub_bytes():
    # Valid, entirely synthetic EPUB 3; both profiles receive identical bytes.
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_STORED) as archive:
        def write(name, data):
            archive.writestr(ZipInfo(name, (2026, 10, 28, 8, 0, 0)), data)
        write('mimetype', 'application/epub+zip')
        write('META-INF/container.xml', '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        write('EPUB/book.opf', '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:67770000-0000-4000-8000-000000000003</dc:identifier><dc:title>T3 synthetic book</dc:title><dc:language>fr</dc:language><meta property="dcterms:modified">2026-10-28T08:00:00Z</meta></metadata><manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="chapter"/></spine></package>')
        write('EPUB/nav.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title></head><body><nav epub:type="toc"><ol><li><a href="chapter.xhtml">Chapter</a></li></ol></nav></body></html>')
        write('EPUB/chapter.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter</title></head><body><p>Synthetic T3.</p></body></html>')
    return buffer.getvalue()


def scope_rows(config):
    return sorted((r['provider'], r['id'], r['identity_id'], r['enabled'])
                  for r in config.provider_accounts())


def connections(db, provider):
    return sorted((r['identity_id'], r['credential_id'], r['enabled'])
                  for r in db.provider_connections() if r['provider_id'] == provider)


def ledger(db):
    # Read-only semantic projection; don't compare volatile maintenance timestamps.
    queries = (
        'SELECT artifact_id,sha256,size FROM artifacts ORDER BY artifact_id',
        'SELECT placement_id,artifact_id,identity_id,path,state FROM placements ORDER BY placement_id',
        'SELECT source_reference_id,identity_id,provider_id,credential_id,account_id,branch_id,edition_id,right_id,reference_kind,state,evidence_ref FROM source_references ORDER BY source_reference_id',
        'SELECT origin_link_id,identity_id,artifact_id,source_reference_id,origin_kind,evidence_ref FROM origin_links ORDER BY origin_link_id',
    )
    with db._lock, db._connect() as sql:
        return [[list(r) for r in sql.execute(q)] for q in queries]


def source(owner, account='same-upstream'):
    scope = ProviderRightsScope(owner, BOOKS, 'book-' + owner, account)
    key = SourceKey(scope, 'edition', 'purchase', 'purchase', 'purchases')
    row = ProviderRightObservation('edition', 'purchase', 'purchase', 'active',
        'provider_response', 't3-right-' + owner, STAMP, 'unknown')
    return key, ProviderRightsSnapshot(scope, (row,), status='partial', coverage='partial', branch='purchases')


def refuse(call, error, expected):
    try:
        call()
    except error as exc:
        assert expected in str(exc), repr(exc)
    else:
        raise AssertionError('missing refusal: ' + expected)


# Same fixture boundary as test_core_p0_5730_bootstrap_quarantine.py:
# a real ProviderPlugin descriptor with a manager double; no session may open.
class SyntheticProvider(ProviderPlugin):
    def __init__(self, limit):
        self.descriptor = ProviderDescriptor(id=AMBIGUOUS, display_name=AMBIGUOUS,
            description='offline fixture', state='ready', capabilities=ProviderCapabilities(),
            max_accounts_per_identity=limit)

    def create_session(self, **kwargs):
        raise AssertionError('must never connect a provider')


class SyntheticManager:
    def __init__(self, limit):
        self.provider = SyntheticProvider(limit)

    def candidates(self, category):
        return [NS(descriptor=NS(id=AMBIGUOUS))] if category == 'provider.library' else []

    def service(self, plugin_id):
        assert plugin_id == AMBIGUOUS
        return self.provider

    def subscribe_services(self, category, callback):
        return lambda: None


def check_local(core, receipt):
    db = core.storage
    assert ledger(db) == receipt['ledger']
    assert db.entitlements() == [] and db.acquisitions() == []
    assert {i.identity_id for i in core.library.identities} == set(PROFILES)
    assert scope_rows(core.config) == [tuple(r) for r in receipt['config']]
    for owner in PROFILES:
        path = Path(receipt['paths'][owner])
        assert path.is_relative_to(root / 'books')
        assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt['sha']
        placement = db.placement_for_path(path)
        assert placement['identity_id'] == owner
        assert placement['placement_id'] == receipt['placements'][owner]
        ref = core.brokers['library.read'].artifact(receipt['artifact'], identity_id=owner)
        assert ref is not None and ref.filename == path.name and ref.sha256 == receipt['sha']
    assert core.brokers['library.read'].artifact(receipt['artifact'], identity_id='unrelated') is None
    assert sorted((r['identity_id'], r['credential_id'], r['account_id']) for r in db.provider_accounts() if r['provider_id'] == BOOKS) == [(p, 'book-' + p, 'same-upstream') for p in PROFILES]
    assert db.metadata_get('test:6777:t3') == 'retained'
    assert any(asdict(hit.document) == receipt['document'] for hit in search_public_notice_c(db, 'T3 witness public catalogue').hits)
    assert not violations, violations


def task_event(core, reference):
    rows = core.brokers['diagnostics'].events(search=reference, limit=100)['events']
    found = [r for r in rows if r.get('task_ref') == reference and r['status'] == 'success'
             and r['message'] == 'TRACE task correlation task_ref=' + reference + ' status=success']
    assert len(found) == 1, found
    return found[0]['event_id']


config_path, database_path = root / 'config.json', root / 'library.sqlite'
receipt_path = root / 't3-synthetic-receipt.json'
if mode == 'seed':
    config = Config(config_path)
    config.set('identities', [{'id': p, 'label': p} for p in PROFILES])
    config.set('library.directory', str(root / 'books'))
    config.set('llm.enabled', False)
    config.set('providers.accounts', [
        {'id': 'book-' + p, 'provider': BOOKS, 'identity_id': p, 'enabled': True} for p in PROFILES
    ] + [
        {'id': p + '-amb-' + str(i), 'provider': AMBIGUOUS, 'identity_id': p, 'enabled': True}
        for p in PROFILES for i in range(2)
    ])
    config.save()
else:
    assert receipt_path.is_file() and not receipt_path.is_symlink()

configure_logging(verbose=True)
with CiferecaCore.open(config_path=config_path, database_path=database_path,
                       builtin_ui=False, diagnostics_level='detailed') as core:
    db = core.storage
    assert core.plugins.statuses() == []
    assert core.library.registry.descriptors() == []
    assert connections(db, AMBIGUOUS) == []
    assert connections(db, BOOKS) == [(p, 'book-' + p, True) for p in PROFILES]
    try:
        core.library._required_plugin_service('transport.http')
    except AttentionRequired as exc:
        assert exc.code == 'plugin_required'
    else:
        raise AssertionError('absent transport admitted')
    refuse(lambda: core.brokers['acquisition'].acquire(None, identity_id=None), ValueError, 'identity_id_required')
    if mode == 'seed':
        content = epub_bytes()
        sha = hashlib.sha256(content).hexdigest()
        result, paths = {}, {}
        for owner in PROFILES:
            key, snap = source(owner)
            connection = db.provider_connection_put({'identity_id': owner, 'provider_id': BOOKS,
                'credential_id': key.scope.credential_id, 'label': 'T3 synthetic'})
            db.provider_account_put({'identity_id': owner, 'provider_id': BOOKS,
                'credential_id': key.scope.credential_id, 'connection_id': connection,
                'account_id': key.scope.account_id, 'label': 'Same synthetic upstream'})
            path = root / 'books' / db.identity_get(owner)['directory_name'] / (owner + '.epub')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            paths[owner] = str(path)
            def publish(k=key, s=snap, **kwargs):
                return publish_completed_acquisition(db, library_root=root / 'books', path=path,
                    source=k, snapshot=s, final_sha256=sha, delivery_receipt_ref='t3-delivered-' + owner, **kwargs)
            before = ledger(db)
            refuse(lambda: publish(context_current=lambda: False), ValueError, 'canonical_publisher_context_rebound')
            refuse(lambda: publish(explicitly_confirmed_once=True), ValueError, 'canonical_explicit_transaction_guard_required')
            refuse(lambda: publish(s=source('bob' if owner == 'alice' else 'alice')[1]), ValueError, 'canonical_source_scope_mismatch')
            wrong_key, wrong_snap = source(owner, account='wrong-upstream')
            refuse(lambda: publish(k=wrong_key, s=wrong_snap), ValueError, 'canonical_account_not_registered')
            assert ledger(db) == before
            result[owner] = publish()
            assert result[owner].changed
            assert publish() == replace(result[owner], changed=False)
        assert result['alice'].artifact_id == result['bob'].artifact_id == 'sha256:' + sha
        for attr in ('placement_id', 'source_reference_id', 'origin_link_ids'):
            assert getattr(result['alice'], attr) != getattr(result['bob'], attr)
        canonical = ledger(db)
        assert [len(r) for r in canonical] == [1, 2, 2, 2]
        for owner in PROFILES:
            r = result[owner]
            assert [r.source_reference_id, owner, BOOKS, 'book-' + owner, 'same-upstream', 'purchases', 'edition', 'purchase', 'purchase', 'active', 't3-right-' + owner] in canonical[2]
            assert [r.origin_link_ids[0], owner, r.artifact_id, r.source_reference_id, 'provider', 't3-delivered-' + owner] in canonical[3]
        assert db.entitlements() == [] and db.acquisitions() == []
        row = SearchResult(id='public-row', record_id='t3-record', docbase='digital-books', medium='digital', title='T3 witness public catalogue', author='Fixture', type='book', format='EPUB', publisher=None, published_at=None, description=None, thumbnail_url=None, friendly_url=None, scenario='search', source_provider='bnf', source_credential='__public__', source_collection='public_catalog', source_account_id=None, owned=False, downloadable=False, download_url=None, metadata={})
        response = ProviderSearchResponse(results=[row], public_notices=(PublicSearchNotice(row),))
        rows = search_orchestration._public_rows_from_response(response, NS(provider_id='bnf', credential_id='__public__', credentials={}, _accounts=[]))
        before = ledger(db), db.entitlements(), db.acquisitions()
        assert len(rows) == 1
        assert search_orchestration._mirror_remote_results(NS(storage=db), rows, identity_id='alice', require_public_cover_witness=True) == 1
        assert (ledger(db), db.entitlements(), db.acquisitions()) == before
        db.metadata_set('test:6777:t3', 'retained')
        receipt = {'seed_pid': os.getpid(), 'ledger': ledger(db), 'config': scope_rows(core.config),
                   'sha': sha, 'artifact': result['alice'].artifact_id, 'paths': paths,
                   'placements': {p: result[p].placement_id for p in PROFILES},
                   'document': asdict(rows[0]._core_notice_canonical_cover_document_ref)}
        def read_task(control):
            control.check_cancelled()
            ref = diagnostic_task_reference()
            assert ref
            check_local(core, receipt)
            return ref
        receipt['task_ref'] = core.brokers['tasks'].submit(read_task, kind='library').result(timeout=30)
        receipt['event_id'] = task_event(core, receipt['task_ref'])
        assert log_file().stat().st_mode & 0o777 == 0o600
    else:
        receipt = json.loads(receipt_path.read_text())
        assert receipt['seed_pid'] != os.getpid()
        check_local(core, receipt)
        assert task_event(core, receipt['task_ref']) == receipt['event_id']
        expected = [(p, p + '-amb-' + str(i), True) for p in PROFILES for i in range(2)]
        original = SyntheticManager(2)
        assert core.library.attach_plugin_manager(original) == [AMBIGUOUS]
        assert connections(db, AMBIGUOUS) == expected
        before = db.provider_connections()
        refuse(lambda: core.library.attach_plugin_manager(SyntheticManager(1)), ProviderConfigurationError, 'limit exceeded')
        assert core.library._plugin_manager is original
        assert core.library.registry.get(AMBIGUOUS).descriptor.max_accounts_per_identity == 2
        assert db.provider_connections() == before
        check_local(core, receipt)
if mode == 'seed':
    receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
assert not violations, violations
assert not any(any(n == p or n.startswith(p + '.') for p in forbidden) for n in sys.modules)
print(json.dumps({'phase': mode, 'pid': os.getpid(), 'sha': EXPECTED, 'status': 'PASS'}))
