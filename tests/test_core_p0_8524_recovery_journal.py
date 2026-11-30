"""Durable journal and read-only recovery classification on disposable Core.

The interrupted states are staged deliberately, not claimed as actual process
crashes. The native writer's positive receipt is exercised separately.
"""
import os
from types import SimpleNamespace

import pytest

from cifereca.core.library_organizer_disposable import disposable_organizer_runtime
from cifereca.core.library_organizer_recovery_journal import (
    acknowledge_clean_recovery, begin_relocation, inspect_disposable_recovery,
    resolve_disposable_recovery,
)
from cifereca.core.library_organizer_review import admit_organizer_review
from cifereca.locking import InterProcessLock
from cifereca.paths import acquisition_lock_file
from tests.test_core_p0_2835_epub_layout import _book
from tests.test_core_p0_3176_classified_path import TYPED
from tests.test_core_p0_8524_pilot_consumer_contention import _snapshot


@pytest.mark.parametrize("case", ["unstarted", "staged_before_commit",
                                  "committed_cleanup_pending", "committed_clean",
                                  "ambiguous", "corrupt"])
def test_pending_journal_blocks_new_intents_and_classifies_without_mutation(monkeypatch, case):
    with disposable_organizer_runtime() as (base, open_core):
        with monkeypatch.context() as environment:
            for name in ("CONFIG", "DATA", "CACHE", "STATE"):
                environment.setenv("XDG_" + name + "_HOME", str(base / name.lower()))
            with open_core() as core:
                service = core.library
                owner = service.current_identity
                root = base / "library"
                folder = root / owner.directory_name / "Acquisitions"
                folder.mkdir(parents=True, exist_ok=True)
                old, new = folder / "opaque.epub", folder / "new.epub"
                body = _book(TYPED).getvalue()
                old.write_bytes(body)
                assert service.catalog_index_path(
                    old, title="Roman commun", item_id="isolated-local-occurrence",
                    identity_id=owner.identity_id, provider_id="local")["status"] == "indexed"
                row = core.storage.placement_for_path(old)
                scope = admit_organizer_review(service)
                assert scope is not None
                entry = SimpleNamespace(placement_id=row["placement_id"], operation="rename",
                    current="Acquisitions/opaque.epub", proposed="Acquisitions/new.epub")
                lock_path = acquisition_lock_file()
                with InterProcessLock(lock_path):
                    pass
                with InterProcessLock(lock_path, existing_nofollow=True) as lease:
                    assert inspect_disposable_recovery(scope, lease) == ()
                    token = begin_relocation(scope, lease, entry, row, len(body))
                    intent = base / "organizer-recovery" / (token + ".intent")
                    assert intent.is_file()
                    if case in ("staged_before_commit", "committed_cleanup_pending", "committed_clean"):
                        os.link(old, new)
                    if case in ("committed_cleanup_pending", "committed_clean"):
                        core.storage.relocate_local_path(
                            old, new, identity_id=owner.identity_id, provider_id="local")
                    if case == "committed_clean":
                        old.unlink()
                    elif case == "ambiguous":
                        new.write_bytes(body)  # matching bytes but foreign inode
                    elif case == "corrupt":
                        intent.write_bytes(b"partial")
                    before = _snapshot(core, root)
                    journal = intent.read_bytes()
                    expected = None if case == "corrupt" else ((token, case),)
                    assert inspect_disposable_recovery(scope, lease) == expected
                    with pytest.raises(ValueError):
                        begin_relocation(scope, lease, entry, row, len(body))
                    assert _snapshot(core, root) == before
                    assert intent.read_bytes() == journal
                    assert not list(intent.parent.glob("*.complete"))
                    assert lease.strict_current()
                    assert acknowledge_clean_recovery(
                        scope, lease, token, confirmed_token="0" * 64) is False
                    assert not list(intent.parent.glob("*.complete"))
                    resolved = acknowledge_clean_recovery(
                        scope, lease, token, confirmed_token=token)
                    assert resolved is (case == "committed_clean")
                    if resolved:
                        receipt, = intent.parent.glob("*.complete")
                        assert receipt.stem == token and receipt.read_text() == token
                        assert inspect_disposable_recovery(scope, lease) == ()
                        assert not acknowledge_clean_recovery(
                            scope, lease, token, confirmed_token=token)
                    else:
                        assert not list(intent.parent.glob("*.complete"))
                    assert _snapshot(core, root) == before
                    assert intent.read_bytes() == journal
                    assert lease.strict_current()


                    if case == "unstarted":
                        # Abort the exact clean precommit intent, not the
                        # source itself. A future review of the unchanged
                        # file must obtain a different journal digest.
                        assert resolve_disposable_recovery(
                            scope, lease, token, confirmed_token=token,
                            confirmed_state="unstarted")
                        assert (intent.parent / (token + ".aborted")).read_text() == token
                        assert inspect_disposable_recovery(scope, lease) == ()
                        retry = begin_relocation(scope, lease, entry, row, len(body))
                        assert retry != token
                        assert inspect_disposable_recovery(scope, lease) == ((retry, "unstarted"),)
                        assert not resolve_disposable_recovery(
                            scope, lease, retry, confirmed_token=token,
                            confirmed_state="unstarted")
                        assert _snapshot(core, root) == before
