"""Targeted Linux FS/SQLite checks, with a small contract test adapter.

The adapter deliberately does not pretend to be the production Storage or GTK
broker; full service/Storage integration is a separate qualification gate.
"""
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
from threading import RLock
from types import SimpleNamespace

import pytest

from cifereca.core import device_usb_import_staging as stage
from cifereca.core import device_usb_managed_scan as scan
from cifereca.core.device_usb_mount import observe_linux_usb_mount
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file, data_dir


def _epub(path, *, extra=None):
    from zipfile import ZipFile, ZIP_DEFLATED
    with ZipFile(path, 'w', compression=ZIP_DEFLATED) as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        z.writestr('book.opf', '<package><metadata><title>Titre témoin</title><creator>Auteur témoin</creator></metadata></package>')
        for name, value in (extra or {}).items():
            z.writestr(name, value)


class SQLiteAdapter:
    """Use a real SQLite DB with the necessary subset of v14 tables.

    Insert-only semantics, exact scope conflict and fresh readback follow the
    acquisition_put/acquisition_get contract. No production schema migration,
    storage class, catalogue or origin-link writer is being qualified here.
    """
    def __init__(self, path):
        self._lock = RLock()
        self.db = sqlite3.connect(path)
        self.db.executescript('''
            CREATE TABLE artifacts(artifact_id TEXT PRIMARY KEY, sha256 TEXT UNIQUE,
                size INTEGER, media_format TEXT);
            CREATE TABLE placements(placement_id TEXT PRIMARY KEY, artifact_id TEXT,
                identity_id TEXT, state TEXT);
            CREATE TABLE catalog_entries(catalog_entry_id TEXT PRIMARY KEY, placement_id TEXT,
                artifact_id TEXT, identity_id TEXT, title TEXT);
            CREATE TABLE acquisition_ledger(acquisition_id TEXT PRIMARY KEY,
                provider_id TEXT,credential_id TEXT,account_id TEXT,entitlement_id TEXT,
                identity_id TEXT,item_id TEXT,status TEXT,strategy TEXT,executor TEXT,
                artifact_id TEXT,metadata_json TEXT);
        ''')
        self.db.row_factory = sqlite3.Row

    def _connect(self):
        return self.db

    def acquisition_get(self, operation_id):
        with self._lock, self.db as db:
            row = db.execute('SELECT * FROM acquisition_ledger WHERE acquisition_id=?',
                             (operation_id,)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result['metadata'] = json.loads(result.pop('metadata_json'))
            return result

    def acquisition_put(self, record, *, insert_only=False):
        assert insert_only is True
        row = dict(record)
        row['metadata_json'] = json.dumps(row.pop('metadata'), sort_keys=True)
        with self._lock, self.db as db:
            columns = ','.join(row)
            cursor = db.execute(f'INSERT INTO acquisition_ledger ({columns}) VALUES '
                f'({",".join("?" for _ in row)}) ON CONFLICT(acquisition_id) DO NOTHING', tuple(row.values()))
            if cursor.rowcount == 0:
                existing = self.acquisition_get(row['acquisition_id'])
                assert all(existing[k] == row[k] for k in ('provider_id', 'credential_id', 'account_id',
                    'item_id', 'identity_id', 'entitlement_id'))
        return row['acquisition_id']

    def count(self, table):
        return self.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]


@dataclass(frozen=True)
class Scope:
    identity_id: str
    epoch: int
    device_id: str
    identity_root: Path
    binding: dict


class BrokerAdapter:
    def __init__(self, service, binding):
        self.service = service
        self.binding = binding
        self.epoch = 7
        self.owner = 'A'

    def _scope(self, identity_id, device_id):
        if identity_id != self.owner or device_id != self.binding['device_id'] or not self.binding['enabled']:
            return None
        return Scope(identity_id, self.epoch, device_id,
            self.service.library_dir()/identity_id, deepcopy(self.binding))

    def _current(self, scope):
        return self._scope(scope.identity_id, scope.device_id) == scope

    def _mount_attested(self, scope, mountpoint, *, mount_key):
        proof = observe_linux_usb_mount(identity_id=scope.identity_id, binding=scope.binding,
                                         mountpoint=mountpoint)
        return proof is not None and proof.scope_key()[2:] == mount_key and self._current(scope)


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path/'data'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path/'state'))
    data_dir().chmod(0o700)
    root = tmp_path/'reader'; root.mkdir()
    library = tmp_path/'library'; (library/'A').mkdir(parents=True)
    (library/'B').mkdir()
    st = root.stat()
    binding = {'identity_id': 'A', 'device_id': 'reader-A', 'enabled': True,
               'target_directory': 'Books/Cifereca', 'metadata': {
                   'reader_transport': 'local', 'local_root': str(root),
                   'local_inode': st.st_ino, 'local_device': st.st_dev,
                   'usb_fingerprint': 'local-test-1234'}}
    storage = SQLiteAdapter(tmp_path/'local.sqlite3')
    config = SimpleNamespace(identities=lambda: [{'id': 'A'}, {'id': 'B'}])
    from cifereca.core import library_audit_roots
    monkeypatch.setattr(library_audit_roots, 'configured_identity_roots',
                        lambda config, owner: {owner: (library / owner,)})
    service = SimpleNamespace(storage=storage, config=config, library_dir=lambda: library)
    broker = BrokerAdapter(service, binding)
    _epub(root/'book.epub')
    yield SimpleNamespace(root=root, library=library, storage=storage,
                          broker=broker, binding=binding)
    storage.db.close()


def plan(context):
    inv = scan.scan_reader_inventory(identity_id='A', binding=context.binding,
                                     mountpoint=context.root)
    assert inv is not None
    return stage.prepare_reader_import(context.broker, identity_id='A', device_id='reader-A',
        mountpoint=context.root, inventory=inv, entry=inv.entries[0])


def consent(p, **kwargs):
    callback = stage.admit_reader_import(p, confirmed=True, **kwargs)
    assert callable(callback)
    return callback


def receipt(context, result):
    row = context.storage.acquisition_get(result.operation_id)
    meta = row['metadata']
    return row, Path(meta['stage_root'])/meta['stage_directory']/meta['stage_name']


def test_read_only_plan_then_private_stage(context):
    p = plan(context)
    source = context.root/'book.epub'
    data, stamp = source.read_bytes(), scan._file_stamp(source.stat())
    assert p.comparison == 'no_match_observed'
    assert context.storage.count('acquisition_ledger') == 0
    assert not (data_dir()/'acquisition-work').exists()
    assert stage.admit_reader_import(p, confirmed=False) is None
    work = consent(p)
    assert stage.admit_reader_import(p, confirmed=True) is None
    result = work()
    assert result.status == 'staged'
    assert work().status == 'consent_consumed'
    row, path = receipt(context, result)
    assert row['status'] == 'reader_import_staged'
    assert row['entitlement_id'] is None and row['artifact_id'] is None
    assert row['account_id'] is None
    assert path.read_bytes() == data and path.stat().st_nlink == 1
    assert path.stat().st_ino != source.stat().st_ino or path.stat().st_dev != source.stat().st_dev
    assert path.stat().st_mode & 0o077 == 0
    assert source.read_bytes() == data and scan._file_stamp(source.stat()) == stamp
    assert context.storage.count('placements') == context.storage.count('artifacts') == 0
    assert list((context.library/'A').iterdir()) == []
    assert 'book.epub' not in repr(p) and 'book.epub' not in repr(result)


def test_fresh_consent_after_reconnect_reuses_only_verified_stage(context):
    first = consent(plan(context))()
    row, path = receipt(context, first)
    context.broker.epoch += 2
    second = consent(plan(context))()
    assert second.status == 'stage_reused' and second.operation_id == first.operation_id
    assert context.storage.count('acquisition_ledger') == 1
    assert receipt(context, second) == (row, path)
    assert len(list(path.parent.parent.iterdir())) == 1


@pytest.mark.parametrize('change', ['contents', 'same_bytes_replaced', 'hardlink', 'symlink', 'journal'])
def test_recovery_refuses_modified_stage(context, change):
    first = consent(plan(context))()
    row, path = receipt(context, first)
    if change == 'contents': path.write_bytes(b'altered')
    elif change == 'same_bytes_replaced':
        data = path.read_bytes(); path.rename(path.with_name('old')); path.write_bytes(data); path.chmod(0o600)
    elif change == 'hardlink': os.link(path, path.with_name('alias'))
    elif change == 'symlink':
        path.rename(path.with_name('old')); path.symlink_to(path.with_name('old'))
    else:
        row['metadata']['source']['identity_id'] = 'B'
        with context.storage.db as db:
            db.execute('UPDATE acquisition_ledger SET metadata_json=? WHERE acquisition_id=?',
                       (json.dumps(row['metadata']), first.operation_id))
    second = consent(plan(context))()
    assert second.status == 'reconciliation_required'
    assert context.storage.count('acquisition_ledger') == 1
    assert context.storage.count('placements') == 0


@pytest.mark.parametrize('change', ['profile', 'epoch', 'device', 'file', 'config', 'cancel'])
def test_admitted_scope_revocation(context, change):
    p = plan(context)
    flag = [False]
    work = consent(p, cancelled=lambda: flag[0])
    if change == 'profile': context.broker.owner = 'B'
    elif change == 'epoch': context.broker.epoch += 2
    elif change == 'device': context.binding['enabled'] = False
    elif change == 'file': (context.root/'book.epub').write_bytes(b'changed')
    elif change == 'config': context.broker.service.config = object()
    else: flag[0] = True
    assert work().status in ('scope_changed', 'source_changed')
    assert context.storage.count('acquisition_ledger') == 0
    assert not (data_dir()/'acquisition-work').exists()


def seed(context, p, *, owner='A', exact=True, fmt='epub', size=None, title='Titre témoin'):
    digest = p.entry.sha256 if exact else 'f'*64
    size = p.entry.size if size is None else size
    with context.storage.db as db:
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?)', ('artifact', digest, size, fmt))
        db.execute('INSERT INTO placements VALUES(?,?,?,?)', ('placement', 'artifact', owner, 'present'))
        db.execute('INSERT INTO catalog_entries VALUES(?,?,?,?,?)', ('catalog', 'placement', 'artifact', owner, title))


@pytest.mark.parametrize('fmt,size,status', [('epub', None, 'same_sha_review'), ('pdf', None, 'same_sha_conflict'), ('epub', 1, 'same_sha_conflict')])
def test_same_profile_duplicates_never_adopt(context, fmt, size, status):
    seed(context, plan(context), fmt=fmt, size=size)
    p = plan(context)
    assert p.comparison == status
    assert stage.admit_reader_import(p, confirmed=True, keep_distinct=True) is None
    assert context.storage.count('acquisition_ledger') == 0


def test_foreign_profile_is_not_a_duplicate_authority(context):
    seed(context, plan(context), owner='B')
    p = plan(context)
    assert p.comparison == 'no_match_observed'
    assert consent(p)().status == 'staged'
    assert context.storage.count('placements') == 1
    assert context.storage.db.execute('SELECT identity_id FROM placements').fetchone()[0] == 'B'


def test_same_title_requires_distinct_explicit_consent(context):
    seed(context, plan(context), exact=False)
    p = plan(context)
    assert p.comparison == 'same_title_review'
    assert stage.admit_reader_import(p, confirmed=True) is None
    assert consent(p, keep_distinct=True)().status == 'staged'
    assert context.storage.count('placements') == 1


def test_comparison_changed_after_click(context):
    p = plan(context)
    work = consent(p)
    seed(context, p)
    assert work().status == 'comparison_changed'
    assert context.storage.count('acquisition_ledger') == 0


def test_strict_native_lock_cannot_be_borrowed(context):
    p = plan(context)
    path = acquisition_lock_file()
    path.touch(mode=0o600)
    path.chmod(0o600)
    with InterProcessLock(path, existing_nofollow=True):
        assert consent(p)().status == 'busy'
    assert context.storage.count('acquisition_ledger') == 0
    assert not (data_dir()/'acquisition-work').exists()


def test_existing_private_root_symlink_is_not_followed(context, tmp_path):
    work = data_dir()/'acquisition-work'; work.mkdir(mode=0o700)
    outside = tmp_path/'outside'; outside.mkdir(mode=0o700)
    (work/'reader-import').symlink_to(outside, target_is_directory=True)
    assert consent(plan(context))().status == 'reconciliation_required'
    assert list(outside.iterdir()) == []
    assert context.storage.count('acquisition_ledger') == 0


def test_journal_failure_does_not_create_final_placement(context, monkeypatch, caplog):
    caplog.set_level('INFO', logger='cifereca')
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('interrupted')
    monkeypatch.setattr(context.storage, 'acquisition_put', fail)
    result = consent(plan(context))()
    assert result.status == 'reconciliation_required'
    assert 'reader-import phase=receipt_write verdict=reconciliation_required reason=unexpected_error' in caplog.messages
    assert context.storage.count('acquisition_ledger') == 0
    assert list((context.library/'A').iterdir()) == []
    root = data_dir()/'acquisition-work'/'reader-import'
    assert len(list(root.iterdir())) == 1
    assert (context.root/'book.epub').is_file()


def test_protected_entry_and_token_not_admitted(context):
    source = context.root/'book.epub'
    _epub(source, extra={'META-INF/rights.xml': '<license>private</license>'})
    assert plan(context) is None
    source.unlink()
    (context.root/'token.acsm').write_text('<fulfillmentToken/>')
    assert plan(context) is None
    assert context.storage.count('acquisition_ledger') == 0


def test_exact_title_candidate_set_must_not_change(context):
    seed(context, plan(context), exact=False)
    p = plan(context)
    work = consent(p, keep_distinct=True)
    with context.storage.db as db:
        db.execute("UPDATE artifacts SET sha256=? WHERE artifact_id='artifact'", ('a'*64,))
    assert plan(context).comparison == 'same_title_review'
    assert work().status == 'comparison_changed'
    assert context.storage.count('acquisition_ledger') == 0


def test_stage_publication_never_overwrites(context, monkeypatch):
    real = stage.publish_artifact_file
    def collision(source, destination, **kwargs):
        destination.write_bytes(b'foreign destination')
        return real(source, destination, **kwargs)
    monkeypatch.setattr(stage, 'publish_artifact_file', collision)
    assert consent(plan(context))().status == 'reconciliation_required'
    assert context.storage.count('acquisition_ledger') == 0
    path, = (data_dir()/'acquisition-work'/'reader-import').glob('stage-*/source.epub')
    assert path.read_bytes() == b'foreign destination'
    assert path.with_name('source.part').exists()
    assert list((context.library/'A').iterdir()) == []


def test_commit_response_lost_can_be_recovered_with_fresh_consent(context, monkeypatch):
    real = context.storage.acquisition_put
    def interrupted(*args, **kwargs):
        real(*args, **kwargs)
        raise sqlite3.OperationalError('response lost after commit')
    monkeypatch.setattr(context.storage, 'acquisition_put', interrupted)
    assert consent(plan(context))().status == 'reconciliation_required'
    assert context.storage.count('acquisition_ledger') == 1
    monkeypatch.setattr(context.storage, 'acquisition_put', real)
    result = consent(plan(context))()
    assert result.status == 'stage_reused'
    assert len(list(receipt(context, result)[1].parent.parent.iterdir())) == 1


def test_app_work_must_not_overlap_other_profile(context, monkeypatch):
    from cifereca.core import library_audit_roots
    monkeypatch.setattr(library_audit_roots, 'configured_identity_roots',
        lambda config, owner: {owner: (data_dir() if owner == 'B' else context.library/'A',)})
    assert consent(plan(context))().status == 'reconciliation_required'
    assert not (data_dir()/'acquisition-work').exists()


def test_ordinary_lock_contended_in_independent_process(context):
    import subprocess
    import sys
    lock_path = acquisition_lock_file()
    # Child holds the actual POSIX kernel lock until parent closes stdin.
    with subprocess.Popen([sys.executable, '-c',
            'import fcntl,sys; f=open(sys.argv[1],"a+"); fcntl.flock(f,fcntl.LOCK_EX); '
            'print("locked",flush=True); sys.stdin.read()', str(lock_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        try:
            assert proc.stdout.readline().strip() == 'locked'
            assert consent(plan(context))().status == 'busy'
            assert context.storage.count('acquisition_ledger') == 0
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)


def test_candidate_budget_refuses_without_stage(context):
    p = plan(context)
    with context.storage.db as db:
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?)', ('artifact', p.entry.sha256, p.entry.size, 'epub'))
        db.executemany('INSERT INTO placements VALUES(?,?,?,?)',
            [(f'placement-{n}', 'artifact', 'A', 'present') for n in range(33)])
    p = plan(context)
    assert p.comparison == 'comparison_unbounded'
    assert stage.admit_reader_import(p, confirmed=True) is None
    assert context.storage.count('acquisition_ledger') == 0


@pytest.mark.parametrize('point,error,phase,reason', [
    ('_stage_root', ValueError('reader_stage_root_overlap'), 'stage_root', 'reader_stage_root_overlap'),
    ('_stage_root', ValueError('injected'), 'stage_root', 'value_error'),
    ('_new_stage', OSError('injected'), 'stage_write', 'os_error'),
])
def test_import_failure_reports_actual_worker_phase(context, monkeypatch, caplog, point, error, phase, reason):
    caplog.set_level('INFO', logger='cifereca')
    p = plan(context)
    source = context.root/'book.epub'
    original = source.read_bytes()
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(stage, point, fail)
    result = consent(p)()
    assert result.status == 'reconciliation_required' and result.operation_id is None
    events = [m for m in caplog.messages if m.startswith('reader-import phase=')]
    assert events == [f'reader-import phase={phase} verdict=reconciliation_required reason={reason}']
    assert context.storage.count('acquisition_ledger') == context.storage.count('placements') == 0
    assert source.read_bytes() == original
