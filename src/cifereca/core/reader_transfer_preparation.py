"""Advisory EPUB transfer options. Run off GTK, before intent and consent."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import re
from time import monotonic
from typing import Callable

from ..plugin_api import TRANSFER_PREPARATION, TransferFacts, TransferProposal
from .device_usb_content_review import review_usb_content
from .device_usb_content_snapshot import MAX_SNAPSHOT_BYTES, snapshot_local_usb_content
from .device_usb_local_source import attest_local_usb_source
from .device_usb_reader_formats import declared_usb_reader_formats
from .library_audit_roots import configured_identity_roots
from .local_placement_open_guard import local_reader_lease
from .reader_transfer_variant import variant_submission, verified_variant
from .source_context import source_context_epoch

_running = ContextVar("reader_preparation", default=False)


@dataclass(frozen=True, slots=True)
class Option:
    plugin_id: str
    capability_id: str
    reuse_artifact_id: str | None = None


@dataclass(frozen=True, slots=True)
class TransferReview:
    options: tuple[Option, ...] = ()
    failures: tuple[tuple[str, str], ...] = ()
    executable: bool = field(default=False, init=False)
    _current: Callable[[], bool] = field(default=lambda: False, repr=False, compare=False)

    _submit: Callable | None = field(default=None, repr=False, compare=False)

    def submit_variant(self, option: Option, *, queue: bool = False):
        if self._submit is None:
            raise ValueError("reader_proposal_missing")
        return self._submit(option, queue=queue)

    @property
    def conflict(self) -> bool:
        return len(self.options) > 1

    def choose(self, option: Option) -> Option:
        # Never choose a different plugin on a stale review. This remains
        # only a proposal, not admission to artifact.execution or USB.
        if not any(option is item for item in self.options) or not self._current():
            raise ValueError("reader_preparation_stale")
        return option


def _source(service, identity_id, device_id, placement_id):
    storage = service.storage
    if getattr(service.current_identity, "identity_id", None) != identity_id:
        raise ValueError("reader_identity_changed")
    binding = storage.device_binding_get(device_id)
    if not binding or binding.get("enabled") is not True:
        raise ValueError("reader_unavailable")
    formats = declared_usb_reader_formats(
        identity_id=identity_id, device_id=device_id, binding=binding,
        usb_fingerprint=binding["metadata"].get("usb_fingerprint"))
    if not formats or "epub" not in formats.supported_formats:
        raise ValueError("reader_format_unavailable")
    choice = storage.device_usb_send_choice(identity_id=identity_id, device_id=device_id,
                                            source_placement_id=placement_id)
    if choice[1:] != (placement_id, "epub", None):
        raise ValueError("reader_existing_choice")
    artifact = storage.artifact_get(choice[0])
    placement = storage.placement_get(placement_id)
    root = configured_identity_roots(service.config, identity_id)[identity_id][0]
    with local_reader_lease() as lease:
        args = dict(identity_id=identity_id, identity_root=root, placement=placement,
                    artifact=artifact, max_bytes=MAX_SNAPSHOT_BYTES)
        local = attest_local_usb_source(**args)
        payload = snapshot_local_usb_content(**args, local=local) if local else None
        if not payload or review_usb_content(
            identity_id=identity_id, artifact=artifact, local=local, content=payload,
            selected_format="epub", max_bytes=len(payload),
        ).status != "review" or not lease.consumer_current():
            raise ValueError("reader_source_unverified")
    return binding, choice, placement, artifact, root


def _ordered(manager):
    # services() is sorted by effective priority then stable ID. A required
    # participant must precede its dependent even if its priority is lower.
    pending = {row.plugin_id: row for row in manager.services("document.transformer")
               if row.contract_id == "cifereca.document.transformer" and row.contract_version == "1"
               and {TRANSFER_PREPARATION, "artifact.plan", "artifact.transform"}.issubset(row.capabilities)
               and manager.status(row.plugin_id).state == "ready"}
    while pending:
        for pid in pending:
            if not any(dep.plugin in pending for dep in manager.status(pid).descriptor.requires):
                break
        else:
            raise ValueError("reader_contribution_cycle")
        yield pending.pop(pid)


def prepare_transfer(service, *, identity_id: str, device_id: str, placement_id: str,
                     profile_plugin_id: str, enabled: bool = False,
                     cancelled: Callable[[], bool] | None = None,
                     timeout: float = 2.0) -> TransferReview:
    """Review only on an explicit action. Optional failures leave ordinary transfer available."""
    if enabled is not True:
        return TransferReview()
    if _running.get():
        raise ValueError("reader_preparation_recursive")
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ValueError("reader_preparation_timeout")
    token = _running.set(True)
    try:
        manager = service._plugin_manager
        if manager is None:
            return TransferReview()
        deadline = monotonic() + timeout

        def guard():
            if cancelled is not None and cancelled() is not False:
                raise ValueError("reader_preparation_cancelled")
            if monotonic() >= deadline:
                raise TimeoutError("reader_preparation_timeout")

        def snapshot(epoch):
            return (service._http_attachment_epoch, service._account_context_epoch,
                    source_context_epoch(service), manager.registry_generation, epoch,
                    manager._transport_epochs["device.profile"])

        def stamp():
            with manager._hold_transport("document.transformer") as epoch:
                return snapshot(epoch)

        @contextmanager
        def hold_intent(control):
            # SQLite already owns the writer. Never wait here for a lifecycle
            # callback, source switch, reattachment or identity change.
            with ExitStack() as locks:
                try:
                    epoch = locks.enter_context(manager._hold_transport("document.transformer"))
                except RuntimeError as exc:
                    raise ValueError("reader_preparation_stale") from exc
                for lock in (service._source_context_lock, service._http_attachment_lock,
                             service._search_generation_lock):
                    if not lock.acquire(blocking=False):
                        raise ValueError("reader_preparation_stale")
                    locks.callback(lock.release)
                control.check_cancelled()
                if service._plugin_manager is not manager or snapshot(epoch) != before:
                    raise ValueError("reader_preparation_stale")
                yield

        guard()
        before = stamp()
        profiles = [row for row in manager.services("device.profile")
                    if row.plugin_id == profile_plugin_id and row.contract_id == "cifereca.device.profile"
                    and row.contract_version == "1" and "device.profile.describe" in row.capabilities
                    and manager.status(row.plugin_id).state == "ready"]
        if len(profiles) != 1:
            return TransferReview(failures=(("", "profile_unavailable"),))
        rows = tuple(_ordered(manager))
        if not rows:
            return TransferReview()
        source = _source(service, identity_id, device_id, placement_id)

        def live():
            return service._plugin_manager is manager and stamp() == before

        def current():
            try:
                if cancelled is not None and cancelled() is not False:
                    return False
                return (live() and _source(service, identity_id, device_id, placement_id) == source
                        and live())
            except Exception:
                return False

        options, failures = [], []
        for row in rows:
            guard()
            if not live():
                raise ValueError("reader_preparation_stale")
            failed = {pid for pid, _ in failures}
            if any(dep.plugin in failed for dep in manager.status(row.plugin_id).descriptor.requires):
                failures.append((row.plugin_id, "dependency_failed"))
                continue
            facts = TransferFacts("epub", source[3]["size"], profile_plugin_id, deadline)
            try:
                proposal = row.service.prepare_transfer(facts)
            except Exception:
                failures.append((row.plugin_id, "contribution_failed"))
            else:
                if proposal is not None:
                    if (type(proposal) is TransferProposal and type(proposal.capability_id) is str
                            and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", proposal.capability_id)):
                        try:
                            cached = verified_variant(service, manager, source, profile_plugin_id,
                                                      row.plugin_id, proposal.capability_id)
                        except Exception:
                            failures.append((row.plugin_id, "variant_unverified"))
                        else:
                            options.append(Option(row.plugin_id, proposal.capability_id,
                                                  cached.artifact_id if cached else None))
                    else:
                        failures.append((row.plugin_id, "invalid_proposal"))
            guard()
        if not current():
            raise ValueError("reader_preparation_stale")
        guard()
        submit = variant_submission(service, manager, source, profile_plugin_id, tuple(options), current, hold_intent)
        return TransferReview(tuple(options), tuple(failures), _current=current, _submit=submit)
    finally:
        _running.reset(token)
