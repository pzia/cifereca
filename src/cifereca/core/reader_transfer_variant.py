"""One explicitly selected EPUB proposal, before any device intent or copy."""

from dataclasses import replace
from hashlib import sha256
from threading import Lock

from ..plugin_api import TransformCapability, TransformRequest
from .device_usb_send_choice import PreparedVariant
from .local_placement_open_guard import local_reader_lease


def _request(manager, source, profile, capability):
    placement, artifact = source[2:4]
    owner = placement["identity_id"]
    pid = placement["placement_id"]
    ref = manager.broker("library.read").artifact(artifact["artifact_id"], identity_id=owner)
    if ref is None or ref.sha256 != artifact["sha256"] or ref.format.drm != "none":
        raise ValueError("reader_preparation_source_changed")
    return TransformRequest(
        replace(ref, identity_id=owner, placement_id=pid),
        capability,
        profile,
        identity_id=owner,
        placement_id=pid,
    )


def verified_variant(service, manager, source, profile, plugin_id, capability):
    # The first reader recipe carries no options. Use the existing exact
    # origin, owner, version and physical cache checks from artifact.execution.
    fingerprint = sha256(b"{}").hexdigest()
    recipe = service.storage.artifact_variant_find(
        source_sha256=source[3]["sha256"],
        transformer_plugin_id=plugin_id,
        profile_plugin_id=profile,
        options_fingerprint=fingerprint,
    )
    if not recipe:
        return None
    execution = manager.broker("artifact.execution")
    request = _request(manager, source, profile, capability)
    with local_reader_lease() as lease:
        handle = execution.input_lease(
            request.source, identity_id=request.identity_id, placement_id=request.placement_id
        )
        variant = execution._scoped_derived_cache(
            source=request.source,
            source_lease=handle,
            recipe=recipe,
            transformer_id=plugin_id,
            profile_id=profile,
            options_fingerprint=fingerprint,
        )
        if (
            variant is None
            or not lease.consumer_current()
            or variant.format.format != "epub"
            or variant.format.drm != "none"
            or variant.variant_kind != capability
            or not 0 < variant.size_bytes < request.source.size_bytes
        ):
            raise ValueError("reader_variant_unverified")
        return variant


def variant_submission(service, manager, source, profile, options, current, hold_intent):
    lock = Lock()
    used = False

    def submit(option, *, queue):
        nonlocal used
        with lock:
            if used or not any(option is item for item in options):
                raise ValueError("reader_proposal_consumed")
            used = True

        def check():
            if not current():
                raise ValueError("reader_preparation_stale")

        check()
        binding = source[0]
        if type(queue) is not bool or (queue and binding["metadata"].get("reader_transfer_profile") != profile):
            raise ValueError("reader_target_profile_changed")
        pid = option.plugin_id
        request = _request(manager, source, profile, option.capability_id)
        transformer = manager.service(pid)
        capabilities = transformer.capabilities()
        if type(capabilities) is not tuple or len(capabilities) > 64:
            raise ValueError("reader_capabilities_invalid")
        matches = [
            cap
            for cap in capabilities
            if type(cap) is TransformCapability
            and cap.id == option.capability_id
            and cap.preserves_original is True
            and cap.supports_profiles is True
            and cap.supports_plan is True
            and request.source.format in cap.input_formats
            and request.source.format in cap.output_formats
        ]
        if len(matches) != 1:
            raise ValueError("reader_capability_unavailable")
        check()
        transform = None
        if option.reuse_artifact_id is None:
            transform = manager.broker("artifact.execution").admit_transform(
                request, transformer_plugin_id=pid
            )
        check()

        def run(control):
            control.check_cancelled()
            check()

            def lookup():
                return verified_variant(
                    service, manager, source, profile, pid, option.capability_id
                )

            result = lookup()
            if transform is None:
                if result is None or result.artifact_id != option.reuse_artifact_id:
                    raise ValueError("reader_variant_changed")
            else:
                if result is not None:
                    raise ValueError("reader_variant_changed")
                check()
                published = transform(control)
                result = lookup()
                if result is None or result.artifact_id != published.artifact_id:
                    raise ValueError("reader_variant_unverified")
            control.check_cancelled()
            check()
            if queue:
                # The intent is still only a wish. The physical worker needs
                # its own separate, fresh confirmation and rights evidence.
                ids = dict(identity_id=request.identity_id, device_id=binding["device_id"])
                with local_reader_lease() as lease:
                    if lookup() != result:
                        raise ValueError("reader_variant_changed")
                    rows = [row for row in service.storage.placements(state="present")
                            if row["identity_id"] == request.identity_id
                            and row["artifact_id"] == result.artifact_id]
                    if len(rows) != 1 or not lease.consumer_current():
                        raise ValueError("reader_variant_changed")
                    control.check_cancelled()
                    check()
                    service.storage.device_usb_intent_set(
                        **ids, artifact_id=result.artifact_id, desired_state="keep",
                        source_placement_id=request.placement_id,
                        expected_send_choice=(result.artifact_id, rows[0]["placement_id"], "epub", None),
                        prepared_variant=PreparedVariant(
                            binding["metadata"], profile, pid, result.artifact_id, hold_intent(control)
                        ),
                    )
                    service.storage.device_usb_reserve_pending_target(**ids, artifact_id=result.artifact_id)
            return result

        return manager.broker("tasks").submit(run, kind="library")

    return submit
