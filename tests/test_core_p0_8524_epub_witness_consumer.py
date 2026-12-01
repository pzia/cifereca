"""#8524: explicit local EPUB witness cannot borrow a strict native lease."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from cifereca.core.notice_epub_witness import local_epub_witness, EpubWitnessProposal
from cifereca.core.search_orchestration import capture_search_read_scope
from cifereca.locking import InterProcessLock
from tests.test_core_p0_8524_pilot_manifest import pilot_core
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot


@pytest.mark.parametrize("other_thread", [False, True])
def test_epub_witness_refuses_strict_lease(pilot_core, other_thread):
    core, root, source, lock_path = pilot_core
    service = core.library
    owner = service.current_identity.identity_id
    placement = core.storage.placement_for_path(source)["placement_id"]
    scope = capture_search_read_scope(service, owner)
    before = _snapshot(core, root)
    lock_bytes = lock_path.read_bytes()

    def review():
        return local_epub_witness(service, placement_id=placement, scope=scope)

    with InterProcessLock(lock_path, existing_nofollow=True) as strict:
        if other_thread:
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(review).result(timeout=10) is None
        else:
            assert review() is None
        assert strict.strict_current()
        assert _snapshot(core, root) == before
        assert lock_path.read_bytes() == lock_bytes
    proposal = review()
    assert type(proposal) is EpubWitnessProposal
    assert _snapshot(core, root) == before
