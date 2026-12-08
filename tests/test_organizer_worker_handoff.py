"""#8665: real Storage and TaskRunner worker handoff, GTK delivery seam only.

All files/SQL writes are fixture setup or explicit synthetic drift. No writer
is admitted by Organizer; no network or supplier IO is exercised.
"""
from hashlib import sha256
from pathlib import Path
from queue import Queue
from threading import Event, get_ident
from types import SimpleNamespace as NS

import pytest

from cifereca.core.library_organizer_broker import LibraryOrganizerReadBrokerImpl
from cifereca.core.library_sqlite_freshness import sqlite_source_stamp
from cifereca.task_queue import TaskPriority
from tests.test_core_p0_981_task_coalescing import session
from tests.test_core_p0_3171_atomic_publication_v14 import store, register
from tests.test_core_p0_3176_organizer_review import _service, _put_epub, META
from tests.test_p1_4496_keeper_review import setup_copies


def _logical_snapshot(store):
    with store._lock, store._connect() as db:
        return tuple(db.iterdump())


def _files(root):
    return tuple(sorted((str(p.relative_to(root)), sha256(p.read_bytes()).digest())
                        for p in root.rglob('*') if p.is_file()))


def _image(path):
    def digest(p):
        try:
            return sha256(p.read_bytes()).digest()
        except FileNotFoundError:
            return None
    return tuple(digest(Path(str(path) + suffix)) for suffix in ('', '-wal', '-journal'))


class _Workers:
    def __init__(self, session, store):
        self.session, self.store = session, store
        self.blocks = []

    def block(self, *, warm=False):
        entered, release = Queue(), Event()

        def hold():
            if warm:
                self.store._connect()
            entered.put(get_ident())
            assert release.wait(60), 'worker barrier timed out'

        future = self.session.runner.pool.submit(TaskPriority.MAINTENANCE, hold)
        self.blocks.append((release, future))
        return entered.get(timeout=15), release, future

    def run(self, operation):
        delivered, errors = [], []

        def work():
            cold = getattr(self.store._thread_local, 'connection', None) is None
            stamp = sqlite_source_stamp(self.store.path)
            image = _image(self.store.path)
            result = operation()
            connection = getattr(self.store._thread_local, 'connection', None)
            return (get_ident(), cold, id(connection), result,
                    stamp == sqlite_source_stamp(self.store.path),
                    image == _image(self.store.path))

        self.session.runner.submit('Organizer synthetic review', work,
                                   ok=delivered.append, err=errors.append,
                                   priority=TaskPriority.MAINTENANCE,
                                   kind='maintenance-plan', origin='user')
        self.session.drain_until(lambda: delivered or errors, timeout=30)
        assert not errors, [type(e).__name__ for e in errors]
        return delivered[0]

    def close(self):
        for release, _ in self.blocks:
            release.set()
        for _, future in self.blocks:
            future.result(timeout=15)


@pytest.mark.parametrize('handoff', ['same', 'cold', 'warm'])
@pytest.mark.parametrize('action', ['next', 'select', 'confirm'])
def test_organizer_stable_worker_handoff(store, tmp_path, session, handoff, action):
    _exercise(store, tmp_path, session, handoff, action, 'stable')


@pytest.mark.parametrize('drift', ['sql', 'identity_aba', 'route_aba', 'cancel'])
def test_organizer_worker_handoff_revokes_old_plan(store, tmp_path, session, drift):
    _exercise(store, tmp_path, session, 'warm', 'confirm', drift)


def _exercise(store, tmp_path, session, handoff, action, drift):
    if action == 'next':
        root = tmp_path / 'library'
        register(store, 'A', 'seller', 'card-A')
        for i in range(5):
            _put_epub(store, root, f'Acquisitions/{i}.epub',
                      metadata=META.replace('Roman commun', f'Roman {i}'))
    else:
        root, _ = setup_copies(store, tmp_path, (
            'Acquisitions/opaque.pdf', 'Livres/Autrice/Autrice - Roman.pdf',
        ))
    service = _service(store, root)
    broker = LibraryOrganizerReadBrokerImpl(service)
    initial_files, initial_sql = _files(root), _logical_snapshot(store)
    workers = _Workers(session, store)
    try:
        # The existing TaskRunner fixture has four actual PriorityExecutor
        # workers; block three to force a deterministic first worker.
        blocked = [workers.block(warm=handoff == 'warm') for _ in range(3)]
        assert len({tid for tid, _, _ in blocked}) == 3
        first = workers.run(lambda: broker.preview(identity_id='A', confirmed=True))
        assert first[1] and first[3] is not None, 'initial preview failed'
        assert first[0] not in {tid for tid, _, _ in blocked}
        page = first[3]
        if action == 'next':
            assert page.has_more
            follow = broker.next_page
        elif action == 'select':
            assert page.eligible == 1
            follow = broker.select_all_advice
        else:
            assert page.eligible == 1
            prepared = workers.run(lambda: broker.prepare_dry_run(token=page.token, confirmed=True))
            assert prepared[0] == first[0] and prepared[2] == first[2]
            assert prepared[3] is not None and prepared[3].dry_run_state == 'prepared'
            page = prepared[3]
            follow = broker.confirm_dry_run
        assert _files(root) == initial_files and _logical_snapshot(store) == initial_sql

        if drift == 'sql':
            store.metadata_set('synthetic-organizer-worker-drift', 'yes')
        elif drift == 'identity_aba':
            owner = service.current_identity
            service.current_identity = NS(identity_id='B', directory_name='B')
            service._source_context_epoch += 1
            service.current_identity = owner
            service._source_context_epoch += 1
        elif drift == 'route_aba':
            service._account_context_epoch += 2
        elif drift == 'cancel':
            broker.cancel(token=page.token)
        expected_sql = _logical_snapshot(store)

        if handoff != 'same':
            # Pin the first worker, then release exactly one other worker.
            pinned, _, _ = workers.block()
            assert pinned == first[0]
            tid, release, future = blocked[0]
            release.set()
            future.result(timeout=15)
        else:
            tid = first[0]
        second = workers.run(lambda: follow(token=page.token, confirmed=True))
        assert second[0] == tid
        assert second[1] == (handoff == 'cold')
        assert _files(root) == initial_files and _logical_snapshot(store) == expected_sql
        if drift != 'stable':
            assert second[3] is None
            replay = workers.run(lambda: follow(token=page.token, confirmed=True))
            assert replay[3] is None
        else:
            value = second[3]
            assert value is not None, (
                f'Organizer stable {handoff}/{action} refused: '
                f'source_stamp_unchanged={second[4]}, image_bytes_unchanged={second[5]}'
            )
            assert value.mutation_authorized is False
            if action == 'next':
                assert value.page == 2 and value.token != page.token
            elif action == 'select':
                assert value.selected == 1
            else:
                assert value.dry_run_state == 'confirmed' and value.token != page.token
    finally:
        workers.close()
