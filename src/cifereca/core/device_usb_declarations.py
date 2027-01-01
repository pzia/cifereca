"""Core-owned declarative USB configuration, without GTK or device I/O."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import uuid4

from .device_usb_binding_proposal import propose_usb_reader_binding
from .device_usb_target_name import NAMING_MODES
from .device_usb_target_proposal import UsbTargetProposal, propose_usb_target
from .library_audit_roots import configured_identity_roots
from .local_placement_open_guard import local_reader_lease


def _allowed(current: Callable[[], bool] | None) -> bool:
    return current is None or current() is True


def _require_current(current: Callable[[], bool] | None) -> None:
    if not _allowed(current):
        raise ValueError("reader_context_changed")


def _binding(storage, identity_id: str, device_id: str) -> dict:
    binding = storage.device_binding_get(device_id)
    if (type(binding) is not dict
            or binding.get("identity_id") != identity_id
            or binding.get("device_id") != device_id):
        raise ValueError("reader_binding_changed")
    return binding


def _fingerprint(binding: Mapping[str, object]) -> str:
    metadata = binding.get("metadata")
    fingerprint = metadata.get("usb_fingerprint") if type(metadata) is dict else None
    if type(fingerprint) is not str or not fingerprint:
        raise ValueError("reader_volume_unknown")
    return fingerprint


def _placement(storage, placement_id: str, identity_id: str, artifact_id: str) -> dict:
    placement = storage.placement_get(placement_id)
    if (type(placement) is not dict
            or placement.get("placement_id") != placement_id
            or placement.get("identity_id") != identity_id
            or placement.get("artifact_id") != artifact_id
            or placement.get("state") != "present"):
        raise ValueError("reader_source_or_intent_changed")
    return placement


def _check_saved_intent(saved, identity_id: str, previous: str | None, *,
                        require_absent: bool = False) -> None:
    if require_absent:
        if saved is not None:
            raise ValueError("reader_intent_scope_changed")
        return
    desired = saved.get("desired_state") if type(saved) is dict else None
    if desired != previous:
        raise ValueError("reader_intent_scope_changed")
    if saved is not None:
        metadata = saved.get("metadata")
        if (type(metadata) is not dict
                or metadata.get("intent_identity_id") != identity_id):
            raise ValueError("reader_intent_scope_changed")


def _choice(storage, *, identity_id: str, device_id: str,
            source_placement_id: str, expected: tuple) -> tuple:
    if type(expected) is not tuple or len(expected) != 4:
        raise ValueError("reader_send_choice_changed")
    live = storage.device_usb_send_choice(
        identity_id=identity_id, device_id=device_id,
        source_placement_id=source_placement_id,
    )
    if type(live) is not tuple or len(live) != 4 or live != expected:
        raise ValueError("reader_send_choice_changed")
    return live


def _reserve_pending_target(storage, *, identity_id: str, device_id: str,
                            artifact_id: str) -> None:
    reserve = getattr(storage, "device_usb_reserve_pending_target", None)
    if callable(reserve):
        reserve(identity_id=identity_id, device_id=device_id, artifact_id=artifact_id)


def declare_usb_reader(service, *, identity_id: str, label: str,
                       usb_fingerprint: str,
                       current: Callable[[], bool] | None = None):
    storage = service.storage
    proposal = propose_usb_reader_binding(
        identity_id=identity_id, label=label,
        usb_fingerprint=usb_fingerprint, existing=storage.device_bindings(),
    )
    _require_current(current)
    storage.device_usb_binding_declare(
        identity_id=proposal.identity_id, device_id=proposal.device_id,
        label=proposal.label, usb_fingerprint=proposal.usb_fingerprint,
        enabled=proposal.enabled,
    )
    return proposal


def set_usb_reader_examination(service, *, identity_id: str, device_id: str,
                               current: Callable[[], bool] | None = None) -> bool | None:
    storage = service.storage
    binding = _binding(storage, identity_id, device_id)
    metadata = binding.get("metadata")
    label = binding.get("label")
    old_enabled = binding.get("enabled")
    if (type(metadata) is not dict or type(label) is not str
            or type(old_enabled) is not bool):
        raise ValueError("invalid reader binding")
    fingerprint = _fingerprint(binding)
    if metadata.get("reader_transport") == "local":
        if not _allowed(current):
            return None
        storage.device_usb_binding_declare(
            identity_id=identity_id, device_id=device_id, label=label,
            usb_fingerprint=fingerprint, enabled=not old_enabled,
        )
        return not old_enabled
    proposal = propose_usb_reader_binding(
        identity_id=identity_id, label=label, usb_fingerprint=fingerprint,
        existing=storage.device_bindings(),
    )
    if (not proposal.already_bound or proposal.device_id != device_id
            or proposal.enabled is not old_enabled or not _allowed(current)):
        return None
    storage.device_usb_binding_declare(
        identity_id=identity_id, device_id=device_id, label=proposal.label,
        usb_fingerprint=proposal.usb_fingerprint, enabled=not old_enabled,
    )
    return not old_enabled


def declare_local_reader(service, *, identity_id: str, root: Path,
                         current: Callable[[], bool] | None = None) -> str:
    if not isinstance(root, Path):
        raise ValueError("invalid local reader declaration")
    for profile in service.config.identities():
        protected_roots = configured_identity_roots(
            service.config, profile["id"],
        )[profile["id"]]
        for protected in protected_roots:
            if root.is_relative_to(protected) or protected.is_relative_to(root):
                raise ValueError("local reader overlaps library")
    _require_current(current)
    return service.storage.device_local_reader_declare(
        identity_id=identity_id, device_id="local-" + uuid4().hex,
        label=root.name[:90], root=root, enabled=False,
    )


def forget_usb_reader(service, *, identity_id: str, device_id: str,
                      fingerprint: str,
                      current: Callable[[], bool] | None = None) -> None:
    storage = service.storage
    binding = _binding(storage, identity_id, device_id)
    if _fingerprint(binding) != fingerprint:
        raise ValueError("reader association changed")
    _require_current(current)
    storage.device_usb_binding_forget(
        identity_id=identity_id, device_id=device_id, fingerprint=fingerprint,
    )


def set_usb_reader_directory(service, *, identity_id: str, device_id: str,
                             fingerprint: str, target_directory: str,
                             target_naming: str | None,
                             current: Callable[[], bool] | None = None) -> None:
    if target_naming is not None and target_naming not in NAMING_MODES:
        raise ValueError("invalid reader naming mode")
    storage = service.storage
    binding = _binding(storage, identity_id, device_id)
    if _fingerprint(binding) != fingerprint:
        raise ValueError("reader association changed")
    _require_current(current)
    storage.device_usb_directory_set(
        identity_id=identity_id, device_id=device_id, fingerprint=fingerprint,
        target_directory=target_directory, target_naming=target_naming,
    )


def set_usb_reader_formats(service, *, identity_id: str, device_id: str,
                           usb_fingerprint: str, supported_formats: tuple[str, ...],
                           preferred_format: str | None,
                           expected_binding: Mapping[str, object],
                           options: Mapping[str, str] | None = None,
                           current: Callable[[], bool] | None = None) -> None:
    if (type(supported_formats) is not tuple
            or (preferred_format is not None
                and preferred_format not in supported_formats)):
        raise ValueError("reader_preference_not_compatible")
    if type(expected_binding) is not dict:
        raise ValueError("reader_binding_changed")
    values: dict[str, str] = {}
    if options is not None:
        if (type(options) is not dict
                or any(key != "transfer_profile" or type(value) is not str
                       for key, value in options.items())):
            raise ValueError("reader_transfer_profile_invalid")
        values = dict(options)
    storage = service.storage
    if _binding(storage, identity_id, device_id) != expected_binding:
        raise ValueError("reader_binding_changed")
    _require_current(current)
    storage.device_usb_reader_formats_set(
        identity_id=identity_id, device_id=device_id,
        usb_fingerprint=usb_fingerprint, supported_formats=supported_formats,
        preferred_format=preferred_format, **values,
    )


def commit_library_usb_intent(service, *, identity_id: str, device_id: str,
                              placement_id: str, artifact_id: str,
                              desired_state: str, fingerprint: str,
                              previous: str | None, expected_binding: Mapping[str, object],
                              expected_choice: tuple,
                              current: Callable[[], bool] | None = None) -> str:
    if type(expected_binding) is not dict:
        raise ValueError("reader_binding_changed")
    storage = service.storage
    _require_current(current)
    with local_reader_lease() as lease:
        _placement(storage, placement_id, identity_id, artifact_id)
        service.local_book_path(placement_id, identity_id=identity_id)
        live_binding = _binding(storage, identity_id, device_id)
        if (_fingerprint(live_binding) != fingerprint
                or live_binding != expected_binding):
            raise ValueError("device binding changed")
        choice = _choice(
            storage, identity_id=identity_id, device_id=device_id,
            source_placement_id=placement_id, expected=expected_choice,
        )
        selected_artifact, selected_placement, _format, _state = choice
        if selected_placement != placement_id:
            service.local_book_path(selected_placement, identity_id=identity_id)
        saved = storage.device_placement_get(device_id, selected_artifact)
        _check_saved_intent(saved, identity_id, previous)
        _require_current(current)
        if not lease.consumer_current():
            raise ValueError("reader_intent_lease_revoked")
        storage.device_usb_intent_set(
            identity_id=identity_id, device_id=device_id,
            artifact_id=selected_artifact, desired_state=desired_state,
            source_placement_id=placement_id, expected_send_choice=choice,
        )
        if desired_state == "keep":
            _reserve_pending_target(
                storage, identity_id=identity_id, device_id=device_id,
                artifact_id=selected_artifact,
            )
    return selected_artifact


def commit_reader_usb_intent(service, *, identity_id: str, device_id: str,
                             placement_id: str, artifact_id: str,
                             previous_state: str, desired_state: str,
                             fingerprint: str, expected_binding: Mapping[str, object],
                             expected_choice: tuple | None = None,
                             current: Callable[[], bool] | None = None) -> str:
    if previous_state not in ("none", "keep", "remove"):
        raise ValueError("reader_intent_scope_changed")
    if type(expected_binding) is not dict:
        raise ValueError("reader_binding_changed")
    storage = service.storage
    _require_current(current)
    with local_reader_lease() as lease:
        live_binding = _binding(storage, identity_id, device_id)
        if _fingerprint(live_binding) != fingerprint:
            raise ValueError("reader_intent_scope_changed")
        _placement(storage, placement_id, identity_id, artifact_id)
        live = storage.device_placement_get(device_id, artifact_id)
        _check_saved_intent(
            live, identity_id,
            None if previous_state == "none" else previous_state,
            require_absent=previous_state == "none",
        )
        _require_current(current)
        chosen_artifact = artifact_id
        choice_args = {}
        if expected_choice is not None:
            if live_binding != expected_binding:
                raise ValueError("reader send choice changed")
            choice = _choice(
                storage, identity_id=identity_id, device_id=device_id,
                source_placement_id=placement_id, expected=expected_choice,
            )
            chosen_artifact = choice[0]
            if choice[1] != placement_id:
                service.local_book_path(choice[1], identity_id=identity_id)
            choice_args = {
                "source_placement_id": placement_id,
                "expected_send_choice": choice,
            }
        _require_current(current)
        if not lease.consumer_current():
            raise ValueError("reader_intent_lease_revoked")
        storage.device_usb_intent_set(
            identity_id=identity_id, device_id=device_id,
            artifact_id=chosen_artifact, desired_state=desired_state,
            **choice_args,
        )
        if desired_state == "keep":
            _reserve_pending_target(
                storage, identity_id=identity_id, device_id=device_id,
                artifact_id=chosen_artifact,
            )
    return chosen_artifact


def reserve_usb_reader_target(service, *, identity_id: str, device_id: str,
                              placement_id: str, artifact_id: str,
                              expected_proposal: UsbTargetProposal,
                              current: Callable[[], bool] | None = None
                              ) -> UsbTargetProposal | None:
    if type(expected_proposal) is not UsbTargetProposal or not _allowed(current):
        return None
    storage = service.storage
    live_binding = _binding(storage, identity_id, device_id)
    live_intent = storage.device_placement_get(device_id, artifact_id)
    live_artifact = storage.artifact_get(artifact_id)
    placement = _placement(storage, placement_id, identity_id, artifact_id)
    if type(live_intent) is not dict or live_intent.get("target_relative_path") is not None:
        raise ValueError("reader_source_or_intent_changed")
    live = propose_usb_target(
        identity_id=identity_id, binding=live_binding,
        intention=live_intent, artifact=live_artifact,
        selected_format=expected_proposal.selected_format,
        other_intentions=storage.device_placements(device_id=device_id),
        source_path=placement.get("path"),
    )
    if live != expected_proposal or not _allowed(current):
        return None
    storage.device_usb_target_set(
        identity_id=identity_id, device_id=device_id, artifact_id=artifact_id,
        target_relative_path=expected_proposal.target_relative_path,
        expected_target_naming=(live_binding.get("metadata") or {}).get(
            "reader_target_naming", "sha256"),
    )
    return live


__all__ = [
    "commit_library_usb_intent", "commit_reader_usb_intent",
    "declare_local_reader", "declare_usb_reader", "forget_usb_reader",
    "reserve_usb_reader_target", "set_usb_reader_directory",
    "set_usb_reader_examination", "set_usb_reader_formats",
]
