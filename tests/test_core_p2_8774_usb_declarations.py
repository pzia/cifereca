"""Core-owned USB declaration commands and stale-context refusal (#8774)."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from cifereca.core.device_usb_declarations import (
    commit_library_usb_intent,
    commit_reader_usb_intent,
    declare_local_reader,
    declare_usb_reader,
    forget_usb_reader,
    reserve_usb_reader_target,
    set_usb_reader_directory,
    set_usb_reader_examination,
    set_usb_reader_formats,
)
from cifereca.core.device_usb_target_proposal import propose_usb_target
from cifereca.identities import Identity
from cifereca.storage import Storage


def _environment(tmp_path: Path, *, with_binding: bool = True):
    db = Storage(tmp_path / "library.sqlite3")
    for owner in ("alice", "bob"):
        db.identity_put(Identity(owner, owner))
    values = {
        "library.directory": str(tmp_path / "library"),
        "kobo_backup.directory": "",
    }
    identities = [
        {"id": "alice", "directory_name": "Alice"},
        {"id": "bob", "directory_name": "Bob"},
    ]
    config = NS(
        identities=lambda: identities,
        get=lambda key, default=None: values.get(key, default),
    )

    def local_book_path(placement_id, *, identity_id):
        row = db.placement_get(placement_id)
        if (type(row) is not dict or row.get("identity_id") != identity_id
                or row.get("state") != "present"):
            raise ValueError("foreign or absent placement")
        path = Path(row["path"])
        if path.is_symlink() or not path.is_file():
            raise ValueError("local source is not a regular file")
        return path

    service = NS(
        storage=db,
        config=config,
        current_identity=NS(identity_id="alice"),
        local_book_path=local_book_path,
    )
    source = tmp_path / "library" / "Alice" / "book.epub"
    source.parent.mkdir(parents=True)
    payload = b"core-usb-declaration-test"
    source.write_bytes(payload)
    digest = sha256(payload).hexdigest()
    artifact_id = "sha256:" + digest
    db.artifact_put({
        "artifact_id": artifact_id,
        "sha256": digest,
        "size": len(payload),
        "media_format": "epub",
        "metadata": {"artifact_kind": "file"},
    })
    placement_id = db.placement_put({
        "artifact_id": artifact_id,
        "path": str(source),
        "identity_id": "alice",
        "provider_id": "local",
        "source_item_id": "imported",
        "state": "present",
        "metadata": {},
    })
    if with_binding:
        db.device_usb_binding_declare(
            identity_id="alice", device_id="reader-a", label="Reader",
            usb_fingerprint="volume-a", enabled=False,
        )
    return NS(
        db=db, service=service, source=source, artifact_id=artifact_id,
        placement_id=placement_id, device_id="reader-a", fingerprint="volume-a",
    )


def _binding(env):
    return env.db.device_binding_get(env.device_id)


def _choice(env):
    return env.db.device_usb_send_choice(
        identity_id="alice", device_id=env.device_id,
        source_placement_id=env.placement_id,
    )


def _target_proposal(env):
    return propose_usb_target(
        identity_id="alice", binding=_binding(env),
        intention=env.db.device_placement_get(env.device_id, env.artifact_id),
        artifact=env.db.artifact_get(env.artifact_id), selected_format="epub",
        other_intentions=env.db.device_placements(device_id=env.device_id),
        source_path=str(env.source),
    )


def test_pairing_declaration_and_examination_refuse_foreign_duplicate_and_aba(tmp_path):
    env = _environment(tmp_path, with_binding=False)
    proposal = declare_usb_reader(
        env.service, identity_id="alice", label="Reader", usb_fingerprint="volume-a",
    )
    assert proposal.identity_id == "alice"
    device_id = proposal.device_id
    env.device_id = device_id
    assert _binding(env)["identity_id"] == "alice"
    assert not _binding(env)["enabled"]

    with pytest.raises(ValueError):
        declare_usb_reader(
            env.service, identity_id="bob", label="Other", usb_fingerprint="volume-a",
        )
    assert len(env.db.device_bindings()) == 1

    assert set_usb_reader_examination(
        env.service, identity_id="alice", device_id=device_id,
    ) is True
    assert _binding(env)["enabled"]
    snapshot = _binding(env)
    with pytest.raises(ValueError):
        set_usb_reader_examination(
            env.service, identity_id="bob", device_id=device_id,
        )
    assert _binding(env) == snapshot

    context = NS(profile="alice", generation=1)
    expected = (context.profile, context.generation)
    context.profile = "bob"
    context.profile = "alice"
    context.generation += 1
    assert set_usb_reader_examination(
        env.service, identity_id="alice", device_id=device_id,
        current=lambda: (context.profile, context.generation) == expected,
    ) is None
    assert _binding(env) == snapshot


def test_local_reader_preserves_root_guards_and_stale_refusal(tmp_path):
    env = _environment(tmp_path, with_binding=False)
    overlap = tmp_path / "library" / "Alice" / "reader"
    overlap.mkdir()
    with pytest.raises(ValueError, match="local reader overlaps library"):
        declare_local_reader(env.service, identity_id="alice", root=overlap)
    assert env.db.device_bindings() == []

    root = tmp_path / "reader"
    root.mkdir()
    with pytest.raises(ValueError, match="reader_context_changed"):
        declare_local_reader(
            env.service, identity_id="alice", root=root, current=lambda: False,
        )
    assert env.db.device_bindings() == []

    device_id = declare_local_reader(env.service, identity_id="alice", root=root)
    binding = env.db.device_binding_get(device_id)
    assert binding["identity_id"] == "alice"
    assert binding["metadata"]["reader_transport"] == "local"
    assert not binding["enabled"]

    nested = root / "nested"
    nested.mkdir()
    with pytest.raises(ValueError):
        declare_local_reader(env.service, identity_id="alice", root=nested)
    assert len(env.db.device_bindings()) == 1


def test_formats_commit_exact_snapshot_and_refuse_stale_binding(tmp_path):
    env = _environment(tmp_path)
    expected = _binding(env)
    set_usb_reader_formats(
        env.service, identity_id="alice", device_id=env.device_id,
        usb_fingerprint=env.fingerprint, supported_formats=("epub", "pdf"),
        preferred_format="epub", expected_binding=expected,
        options={"transfer_profile": "source-v1"},
    )
    changed = _binding(env)
    assert changed["metadata"]["reader_formats"] == ["epub", "pdf"]
    assert changed["metadata"]["reader_preferred_format"] == "epub"
    assert changed["metadata"]["reader_transfer_profile"] == "source-v1"

    with pytest.raises(ValueError, match="reader_binding_changed"):
        set_usb_reader_formats(
            env.service, identity_id="alice", device_id=env.device_id,
            usb_fingerprint=env.fingerprint, supported_formats=("pdf",),
            preferred_format="pdf", expected_binding=expected,
        )
    assert _binding(env) == changed
    with pytest.raises(ValueError):
        set_usb_reader_formats(
            env.service, identity_id="bob", device_id=env.device_id,
            usb_fingerprint=env.fingerprint, supported_formats=("epub",),
            preferred_format=None, expected_binding=changed,
        )
    assert _binding(env) == changed


def test_reader_intent_commits_keep_and_refuses_cross_profile_or_stale_previous(tmp_path):
    env = _environment(tmp_path)
    binding = _binding(env)
    choice = _choice(env)
    selected = commit_reader_usb_intent(
        env.service, identity_id="alice", device_id=env.device_id,
        placement_id=env.placement_id, artifact_id=env.artifact_id,
        previous_state="none", desired_state="keep", fingerprint=env.fingerprint,
        expected_binding=binding, expected_choice=choice,
    )
    assert selected == env.artifact_id
    saved = env.db.device_placement_get(env.device_id, env.artifact_id)
    assert saved["desired_state"] == "keep"
    assert saved["target_relative_path"] is not None

    with pytest.raises(ValueError):
        commit_reader_usb_intent(
            env.service, identity_id="bob", device_id=env.device_id,
            placement_id=env.placement_id, artifact_id=env.artifact_id,
            previous_state="keep", desired_state="remove", fingerprint=env.fingerprint,
            expected_binding=binding,
        )
    assert env.db.device_placement_get(env.device_id, env.artifact_id) == saved

    with pytest.raises(ValueError, match="reader_intent_scope_changed"):
        commit_reader_usb_intent(
            env.service, identity_id="alice", device_id=env.device_id,
            placement_id=env.placement_id, artifact_id=env.artifact_id,
            previous_state="none", desired_state="remove", fingerprint=env.fingerprint,
            expected_binding=_binding(env),
        )
    assert env.db.device_placement_get(env.device_id, env.artifact_id) == saved


def test_reader_intent_refuses_stale_binding_before_any_mutation(tmp_path):
    env = _environment(tmp_path)
    expected = _binding(env)
    choice = _choice(env)
    env.db.device_usb_reader_formats_set(
        identity_id="alice", device_id=env.device_id,
        usb_fingerprint=env.fingerprint, supported_formats=("epub",),
    )
    with pytest.raises(ValueError, match="reader send choice changed"):
        commit_reader_usb_intent(
            env.service, identity_id="alice", device_id=env.device_id,
            placement_id=env.placement_id, artifact_id=env.artifact_id,
            previous_state="none", desired_state="keep", fingerprint=env.fingerprint,
            expected_binding=expected, expected_choice=choice,
        )
    assert env.db.device_placement_get(env.device_id, env.artifact_id) is None


def test_library_intent_validates_local_file_choice_and_previous_state(tmp_path):
    env = _environment(tmp_path)
    selected = commit_library_usb_intent(
        env.service, identity_id="alice", device_id=env.device_id,
        placement_id=env.placement_id, artifact_id=env.artifact_id,
        desired_state="keep", fingerprint=env.fingerprint, previous=None,
        expected_binding=_binding(env), expected_choice=_choice(env),
    )
    assert selected == env.artifact_id
    saved = env.db.device_placement_get(env.device_id, env.artifact_id)
    assert saved["desired_state"] == "keep"
    assert saved["target_relative_path"] is not None

    with pytest.raises(ValueError, match="reader_intent_scope_changed"):
        commit_library_usb_intent(
            env.service, identity_id="alice", device_id=env.device_id,
            placement_id=env.placement_id, artifact_id=env.artifact_id,
            desired_state="remove", fingerprint=env.fingerprint, previous=None,
            expected_binding=_binding(env), expected_choice=_choice(env),
        )
    assert env.db.device_placement_get(env.device_id, env.artifact_id) == saved

    env.source.unlink()
    with pytest.raises(ValueError):
        commit_library_usb_intent(
            env.service, identity_id="alice", device_id=env.device_id,
            placement_id=env.placement_id, artifact_id=env.artifact_id,
            desired_state="remove", fingerprint=env.fingerprint, previous="keep",
            expected_binding=_binding(env), expected_choice=_choice(env),
        )
    assert env.db.device_placement_get(env.device_id, env.artifact_id) == saved


def test_target_reservation_rechecks_proposal_and_context_without_render_writes(tmp_path):
    env = _environment(tmp_path)
    env.db.device_usb_intent_set(
        identity_id="alice", device_id=env.device_id,
        artifact_id=env.artifact_id, desired_state="keep",
    )
    stale = _target_proposal(env)
    env.db.device_usb_directory_set(
        identity_id="alice", device_id=env.device_id, fingerprint=env.fingerprint,
        target_directory="Other", target_naming="sha256",
    )
    assert reserve_usb_reader_target(
        env.service, identity_id="alice", device_id=env.device_id,
        placement_id=env.placement_id, artifact_id=env.artifact_id,
        expected_proposal=stale,
    ) is None
    assert env.db.device_placement_get(env.device_id, env.artifact_id)["target_relative_path"] is None

    current = _target_proposal(env)
    assert reserve_usb_reader_target(
        env.service, identity_id="alice", device_id=env.device_id,
        placement_id=env.placement_id, artifact_id=env.artifact_id,
        expected_proposal=current, current=lambda: False,
    ) is None
    assert env.db.device_placement_get(env.device_id, env.artifact_id)["target_relative_path"] is None

    assert reserve_usb_reader_target(
        env.service, identity_id="alice", device_id=env.device_id,
        placement_id=env.placement_id, artifact_id=env.artifact_id,
        expected_proposal=current,
    ) == current
    assert env.db.device_placement_get(
        env.device_id, env.artifact_id,
    )["target_relative_path"] == current.target_relative_path


def test_directory_and_forget_require_live_fingerprint_and_current_context(tmp_path):
    env = _environment(tmp_path)
    set_usb_reader_directory(
        env.service, identity_id="alice", device_id=env.device_id,
        fingerprint=env.fingerprint, target_directory="Reading/Library",
        target_naming="source",
    )
    changed = _binding(env)
    assert changed["target_directory"] == "Reading/Library"
    assert changed["metadata"]["reader_target_naming"] == "source"

    with pytest.raises(ValueError, match="reader association changed"):
        set_usb_reader_directory(
            env.service, identity_id="alice", device_id=env.device_id,
            fingerprint="stale-volume", target_directory="Other", target_naming="sha256",
        )
    assert _binding(env) == changed
    with pytest.raises(ValueError, match="reader_context_changed"):
        set_usb_reader_directory(
            env.service, identity_id="alice", device_id=env.device_id,
            fingerprint=env.fingerprint, target_directory="Other", target_naming="sha256",
            current=lambda: False,
        )
    assert _binding(env) == changed

    with pytest.raises(ValueError, match="reader association changed"):
        forget_usb_reader(
            env.service, identity_id="alice", device_id=env.device_id,
            fingerprint="stale-volume",
        )
    assert _binding(env) == changed
    forget_usb_reader(
        env.service, identity_id="alice", device_id=env.device_id,
        fingerprint=env.fingerprint,
    )
    assert _binding(env) is None
