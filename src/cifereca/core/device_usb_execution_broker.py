"""P1 #4985: conservative Core broker for explicit, one-book USB operations.

The GTK layer never receives USB file descriptors or writes to the device.
The broker reattests the selected identity, binding, destination and exact
Core delta, then delegates to the existing locked Core executor. Local
placements are admissible without a separate provider rights policy.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from ..locking import InterProcessLock
from ..plugin_api.usb_storage import USB_STAGE_CAPABILITY
from .device_usb_copy_admission import UsbCopyConsent
from .device_usb_dry_run import UsbDryRun, inspect_usb_dry_run
from .device_usb_mount import LinuxUsbMount, observe_linux_usb_mount
from .device_usb_preview import UsbPreviewRow
from .device_usb_removal_review import UsbRemovalConsent
from .device_usb_sync_engine import UsbSyncResult, synchronize_usb_reader
from .library_audit_roots import configured_identity_roots


def _pin_writer(service, manager, generation, confirmations):
    # Removals have no staging step. Preserve the historical argument for
    # that route only, without requiring or looking up any installed service.
    if not any(type(c) is UsbCopyConsent for c in confirmations):
        return "storage.usb", lambda: None

    try:
        with manager._hold_transport("storage.target") as revision:
            attachment = getattr(service, "_http_attachment_epoch", 0)
            rows = [
                row for row in manager.services("storage.target")
                if row.registry_generation == generation
                and row.contract_id == "cifereca.storage" and row.contract_version == "1"
                and USB_STAGE_CAPABILITY in row.capabilities
                and manager.status(row.plugin_id).state == "ready"
            ]
            if not rows or (len(rows) > 1 and rows[0].effective_priority == rows[1].effective_priority):
                raise ValueError("reader_delta_storage_unavailable")
            # Manager.services is sorted by decreasing effective priority.
            selected = rows[0]
        if not callable(getattr(selected.service, "write_usb_stage", None)):
            raise ValueError("reader_delta_storage_unavailable")
    except Exception as exc:
        raise ValueError("reader_delta_storage_unavailable") from exc

    def check_writer():
        with manager._hold_transport("storage.target") as current:
            if (current != revision or manager.registry_generation != generation
                    or getattr(service, "_plugin_manager", None) is not manager
                    or getattr(service, "_http_attachment_epoch", 0) != attachment
                    or manager.service(selected.plugin_id) is not selected.service):
                raise ValueError("reader_delta_storage_revoked")

    check_writer()
    return selected.plugin_id, check_writer


@dataclass(frozen=True, slots=True)
class _ReaderScope:
    identity: object
    identity_id: str
    epoch: int
    device_id: str
    fingerprint: str
    identity_root: Path
    binding: dict[str, Any]


@dataclass(slots=True)
class ReaderUsbExecutionBrokerImpl:
    """Trust-restricted application boundary; never a storage.target driver."""

    service: Any

    def for_plugin(self, plugin_id: str, *, trusted: bool = False):
        # A third-party plugin may not invoke a destructive device operation,
        # even with a forged short-lived user confirmation dataclass.
        return self if trusted is True and type(plugin_id) is str else None

    @staticmethod
    def _unknown(identity_id: str, device_id: str) -> UsbDryRun:
        return UsbDryRun(
            identity_id if type(identity_id) is str else "",
            device_id if type(device_id) is str else "",
            "unavailable", False, None, (),
        )

    def _scope(self, identity_id: str, device_id: str, *,
               admitted: _ReaderScope | None = None) -> _ReaderScope | None:
        service = self.service
        if (type(identity_id) is not str or not identity_id
                or type(device_id) is not str or not device_id):
            return None
        try:
            identity = (service.current_identity if admitted is None
                        else admitted.identity)
            epoch = (service._account_context_epoch if admitted is None
                     else admitted.epoch)
            if (identity is None or getattr(identity, "identity_id", None) != identity_id
                    or type(epoch) is not int or epoch < 0):
                return None
            roots = configured_identity_roots(service.config, identity_id).get(identity_id)
            if (type(roots) is not tuple or not roots
                    or not isinstance(roots[0], Path)
                    or not roots[0].is_absolute()):
                return None
            storage = service.storage
            binding = storage.device_binding_get(device_id)
            meta = binding.get("metadata") if type(binding) is dict else None
            fingerprint = meta.get("usb_fingerprint") if type(meta) is dict else None
            if (type(binding) is not dict
                    or binding.get("identity_id") != identity_id
                    or binding.get("device_id") != device_id
                    or binding.get("enabled") is not True
                    or type(fingerprint) is not str
                    or not 8 <= len(fingerprint) <= 128
                    or (admitted is None and (
                        getattr(service, "current_identity", None) is not identity
                        or service._account_context_epoch != epoch))):
                return None
            # Verify the UUID is uniquely bound across profiles, not just
            # inside the selected reader's profile-scoped binding list.
            bindings = storage.device_bindings()
            if (type(bindings) is not list or len(bindings) > 4096
                    or sum(
                        type(row) is dict
                        and type(row.get("metadata")) is dict
                        and type(row["metadata"].get("usb_fingerprint")) is str
                        and row["metadata"]["usb_fingerprint"].casefold()
                            == fingerprint.casefold()
                        for row in bindings
                    ) != 1):
                return None
            if meta.get("reader_transport") == "local":
                local_root = Path(meta.get("local_root", ""))
                if not local_root.is_absolute():
                    return None
                for row in storage.device_bindings():
                    if row.get("device_id") == device_id:
                        continue
                    other = row.get("metadata") or {}
                    if other.get("reader_transport") == "local":
                        path = Path(other["local_root"])
                        if local_root.is_relative_to(path) or path.is_relative_to(local_root):
                            return None
                for owner in service.config.identities():
                    for path in configured_identity_roots(service.config, owner["id"])[owner["id"]]:
                        if local_root.is_relative_to(path) or path.is_relative_to(local_root):
                            return None
            return _ReaderScope(identity, identity_id, epoch,
                                device_id, fingerprint, roots[0], binding)
        except Exception:
            return None

    def _current(self, scope: _ReaderScope, *, admitted=False) -> bool:
        try:
            fresh = self._scope(scope.identity_id, scope.device_id,
                                admitted=scope if admitted else None)
            return (
                type(fresh) is _ReaderScope
                and fresh.identity is scope.identity
                and fresh.epoch == scope.epoch
                and fresh.identity_root == scope.identity_root
                and fresh.fingerprint == scope.fingerprint
                and fresh.binding == scope.binding
            )
        except Exception:
            return False

    def _mount_attested(self, scope: _ReaderScope, mountpoint: Path, *,
                        scope_current=None, mount_key=None) -> bool:
        current = scope_current or (lambda: self._current(scope))
        if (not isinstance(mountpoint, Path) or not mountpoint.is_absolute()
                or mountpoint == Path("/") or ".." in mountpoint.parts
                or not current()):
            return False
        try:
            for row in self.service.storage.device_bindings():
                if row.get("device_id") == scope.device_id:
                    continue
                metadata = row.get("metadata") or {}
                if metadata.get("reader_transport") == "local":
                    other = Path(metadata["local_root"])
                    if mountpoint.is_relative_to(other) or other.is_relative_to(mountpoint):
                        return False
            proof = observe_linux_usb_mount(
                identity_id=scope.identity_id, binding=scope.binding,
                mountpoint=mountpoint,
            )
            return (type(proof) is LinuxUsbMount
                    and proof.identity_id == scope.identity_id
                    and proof.device_id == scope.device_id
                    and proof.usb_fingerprint == scope.fingerprint
                    and proof.mountpoint == mountpoint
                    and (mount_key is None or proof.scope_key()[2:] == mount_key)
                    and current())
        except Exception:
            return False

    def completed_copy_operation(
        self, *, identity_id: str, device_id: str, artifact_id: str,
    ) -> str | None:
        """Advisory exact finished-copy ID for a selected withdrawal.

        Only Core reads the canonical operation journal. This method does not
        probe the filesystem, construct a consent, or attest presence: the
        separate physical dry-run and the locked executor do that later.
        Dependency on #6295 is optional until merged; missing resolver is a
        closed negative, never a guessed operation ID.
        """
        from . import device_usb_operation_journal as journal
        from .device_usb_preview import _relative, _sha

        scope = self._scope(identity_id, device_id)
        if (scope is None or type(artifact_id) is not str
                or not artifact_id.startswith("sha256:")
                or not _sha(artifact_id[7:])):
            return None
        resolver = getattr(journal, "completed_usb_managed_copy_operations", None)
        if not callable(resolver):
            return None

        def intention():
            row = self.service.storage.device_placement_get(device_id, artifact_id)
            return row if (
                type(row) is dict
                and row.get("device_id") == device_id
                and row.get("artifact_id") == artifact_id
                and row.get("desired_state") == "remove"
                and type(row.get("metadata")) is dict
                and row["metadata"].get("intent_identity_id") == identity_id
                and _relative(row.get("target_relative_path"))
            ) else None

        try:
            before = intention()
            if before is None:
                return None
            receipts = journal.completed_usb_managed_receipts(
                storage=self.service.storage, identity_id=identity_id,
                device_id=device_id, fingerprint=scope.fingerprint,
            )
            receipt = receipts.get(artifact_id) if type(receipts) is dict else None
            if (receipt is None
                    or receipt.relative_path != before["target_relative_path"]
                    or receipt.sha256 != artifact_id[7:]):
                return None
            operations = resolver(
                storage=self.service.storage, identity_id=identity_id,
                device_id=device_id, fingerprint=scope.fingerprint,
            )
            if type(operations) is not dict or len(operations) > 1000:
                return None
            operation = operations.get(artifact_id)
            if (type(operation) is not str or len(operation) != 32
                    or any(ch not in "0123456789abcdef" for ch in operation)
                    or intention() != before or not self._current(scope)):
                return None
            return operation
        except Exception:
            return None

    def preview(self, *, identity_id: str, device_id: str,
                mountpoint: Path) -> UsbDryRun:
        """Explicit read-only worker entry, no implicit device discovery."""
        unknown = self._unknown(identity_id, device_id)
        scope = self._scope(identity_id, device_id)
        if scope is None or not self._mount_attested(scope, mountpoint):
            return unknown
        try:
            report = inspect_usb_dry_run(
                storage=self.service.storage, identity_id=identity_id,
                device_id=device_id, identity_root=scope.identity_root,
                mountpoint=mountpoint,
            )
            if (not self._current(scope)
                    or type(report) is not UsbDryRun
                    or report.identity_id != identity_id
                    or report.device_id != device_id
                    or report.executable is not False):
                return unknown
            return report
        except Exception:
            return unknown

    def inventory_existing(self, *, identity_id: str, device_id: str,
                           mountpoint: Path, expected_profile_epoch: int,
                           mount_key: tuple | None = None):
        """Explicit advisory inventory; never publish an observation or a right."""
        from .device_usb_managed_scan import UsbReaderInventory, scan_reader_inventory
        service = self.service
        storage, config = service.storage, service.config
        scope = self._scope(identity_id, device_id)
        if (scope is None or type(expected_profile_epoch) is not int
                or scope.epoch != expected_profile_epoch
                or not self._mount_attested(scope, mountpoint, mount_key=mount_key)):
            return None
        try:
            result = scan_reader_inventory(identity_id=identity_id, binding=scope.binding,
                                           mountpoint=mountpoint)
            if (type(result) is not UsbReaderInventory or result.identity_id != identity_id
                    or result.device_id != device_id or result.fingerprint != scope.fingerprint
                    or (mount_key is not None and result.mount_key[2:] != mount_key)
                    or self.service is not service or service.storage is not storage
                    or service.config is not config
                    or not self._mount_attested(scope, mountpoint, mount_key=result.mount_key[2:])):
                return None
            return result
        except Exception:
            return None

    def review_existing(self, *, identity_id: str, device_id: str, mountpoint: Path,
                        expected_profile_epoch: int, inventory, entry):
        """Fresh read-only documentary review of one exact inventory selection."""
        from .device_usb_managed_scan import MAX_SELECTED_BYTES, UsbReaderInventory, UsbInventoryEntry
        from .device_usb_import_stream import _open_reader_stream, _reader_stream_size
        from .device_usb_inventory_review import ReaderDocumentReview, _review_epub_stream, review_reader_entry
        service = self.service
        storage, config = service.storage, service.config
        scope = self._scope(identity_id, device_id)
        if (scope is None or type(expected_profile_epoch) is not int
                or scope.epoch != expected_profile_epoch
                or type(inventory) is not UsbReaderInventory or type(entry) is not UsbInventoryEntry
                or inventory.identity_id != identity_id or inventory.device_id != device_id
                or inventory.fingerprint != scope.fingerprint
                or not self._mount_attested(scope, mountpoint, mount_key=inventory.mount_key[2:])):
            return None
        try:
            if _reader_stream_size(entry.size, entry.format_hint):
                try:
                    with _open_reader_stream(self, scope, mountpoint, inventory, entry) as content:
                        result = _review_epub_stream(content.stream, entry.format_hint)
                        if not content.current():
                            return None
                except (OSError, ValueError, RuntimeError):
                    result = ReaderDocumentReview("stream_unavailable")
            elif type(entry.size) is int and entry.size > MAX_SELECTED_BYTES:
                result = ReaderDocumentReview("size_limit")
            else:
                result = review_reader_entry(identity_id=identity_id, binding=scope.binding,
                    mountpoint=mountpoint, inventory=inventory, entry=entry)
            return result if (self.service is service and service.storage is storage
                              and service.config is config
                              and self._mount_attested(scope, mountpoint, mount_key=inventory.mount_key[2:])) else None
        except Exception:
            return None

    def prepare_existing_import(self, **options):
        from .device_usb_import_admission import prepare_existing_import
        return prepare_existing_import(self, **options)

    def admit_existing_import(self, admission, **options):
        from .device_usb_import_admission import admit_existing_import
        return admit_existing_import(self, admission, **options)

    def admit_removal(
        self, *, confirmation: UsbRemovalConsent, mountpoint: Path,
        expected_profile_epoch: int, mount_key: tuple,
    ) -> Callable[[], UsbSyncResult]:
        """Capture the second, destructive confirmation locally before enqueue.

        No mount scan or file I/O on the UI thread. The returned one-use
        worker retains the physical generation, exact managed-copy ID and
        durable authority. Navigation is not business revocation.
        """
        from .source_context import source_context_epoch
        from .device_usb_preview import _relative, _sha
        from .device_usb_copy_admission import _MAX_AGE
        from .device_usb_removal_review import _OPERATION_ID

        service = self.service
        storage, config = service.storage, service.config
        manager = getattr(service, "_plugin_manager", None)
        registry_generation = getattr(manager, "registry_generation", -1)
        epoch = source_context_epoch(service)
        now = int(time.time())
        if (type(confirmation) is not UsbRemovalConsent
                or type(expected_profile_epoch) is not int
                or expected_profile_epoch < 0
                or type(confirmation.confirmed_at) is not int
                or type(confirmation.expires_at) is not int
                or not 0 <= now - confirmation.confirmed_at <= _MAX_AGE
                or not now < confirmation.expires_at <= confirmation.confirmed_at + _MAX_AGE
                or not _sha(confirmation.sha256)
                or confirmation.artifact_id != "sha256:" + confirmation.sha256
                or not _relative(confirmation.target_relative_path)
                or any(type(value) is not str or _OPERATION_ID.fullmatch(value) is None
                       for value in (confirmation.copy_operation_id, confirmation.operation_id))
                or confirmation.copy_operation_id == confirmation.operation_id
                or type(mount_key) is not tuple or len(mount_key) != 6
                or not isinstance(mountpoint, Path) or not mountpoint.is_absolute()
                or mountpoint == Path("/") or ".." in mountpoint.parts
                or mount_key[:2] != (confirmation.usb_fingerprint, mountpoint)
                or type(mount_key[2]) is not str
                or any(type(value) is not int for value in mount_key[3:])):
            raise ValueError("usb_removal_confirmation_invalid")
        scope = self._scope(confirmation.identity_id, confirmation.device_id)
        if (scope is None or scope.epoch != expected_profile_epoch
                or confirmation.usb_fingerprint != scope.fingerprint
                or self.completed_copy_operation(
                    identity_id=scope.identity_id, device_id=scope.device_id,
                    artifact_id=confirmation.artifact_id,
                ) != confirmation.copy_operation_id
                or not self._current(scope)):
            raise ValueError("usb_reader_scope_revoked")
        scope = deepcopy(scope)
        # The selected identity object itself is no longer an authority; the
        # admitted scope contains only its captured identity value.
        identity = deepcopy(storage.identity_get(scope.identity_id))
        if type(identity) is not dict:
            raise ValueError("usb_reader_scope_revoked")

        def current():
            try:
                placed = storage.device_placement_get(
                    scope.device_id, confirmation.artifact_id,
                )
                return (
                    self.service is service and service.storage is storage
                    and service.config is config
                    and getattr(service, "_plugin_manager", None) is manager
                    and getattr(manager, "registry_generation", -1) == registry_generation
                    and source_context_epoch(service) == epoch
                    and storage.identity_get(scope.identity_id) == identity
                    and type(placed) is dict
                    and placed.get("desired_state") == "remove"
                    and placed.get("target_relative_path") == confirmation.target_relative_path
                    and type(placed.get("metadata")) is dict
                    and placed["metadata"].get("intent_identity_id") == scope.identity_id
                    and self._current(scope, admitted=True)
                )
            except Exception:
                return False

        # Check that the second click remains valid until the exact local
        # facts are captured. This is the last navigation read.
        if (not current() or not self._current(scope, admitted=True)
                or getattr(getattr(service, "current_identity", None),
                           "identity_id", None) != scope.identity_id
                or service._account_context_epoch != expected_profile_epoch):
            raise ValueError("usb_reader_scope_revoked")
        lock, used = Lock(), [False]

        def check():
            if (not confirmation.confirmed_at <= int(time.time()) < confirmation.expires_at
                    or not current()
                    or not self._mount_attested(scope, mountpoint,
                                               scope_current=current,
                                               mount_key=mount_key)):
                raise ValueError("usb_reader_scope_revoked")

        def work():
            with lock:
                if used[0]:
                    return UsbSyncResult("blocked")
                used[0] = True
            if int(time.time()) >= confirmation.expires_at or not current():
                return UsbSyncResult("blocked")
            return self._execute_scoped(
                scope, confirmation=confirmation, mountpoint=mountpoint,
                scope_current=current, check_cancelled=check, mount_key=mount_key,
            )

        return work

    def initialize_target(
        self, *, identity_id: str, device_id: str, mountpoint: Path,
        expected_profile_epoch: int, mount_key: tuple,
    ) -> bool:
        """Explicit worker-only setup, separate from read-only preview."""
        from .device_usb_directory_init import initialize_managed_reader_directory
        from ..paths import state_dir

        scope = self._scope(identity_id, device_id)
        if (scope is None or type(expected_profile_epoch) is not int
                or scope.epoch != expected_profile_epoch or type(mount_key) is not tuple
                or len(mount_key) != 6):
            return False

        def current():
            return self._mount_attested(scope, mountpoint, mount_key=mount_key)

        try:
            with InterProcessLock(state_dir(create=False) / "usb" / "sync.lock"):
                if not current():
                    return False
                mount = observe_linux_usb_mount(
                    identity_id=identity_id, binding=scope.binding, mountpoint=mountpoint,
                )
                if type(mount) is not LinuxUsbMount or mount.scope_key()[2:] != mount_key:
                    return False
                return initialize_managed_reader_directory(
                    mount=mount, managed=scope.binding.get("target_directory"), current=current,
                )
        except Exception:
            return False

    def prepare_delta(self, *, identity_id: str, device_id: str,
                      mountpoint: Path, mount_key: tuple):
        """Read-only exact candidate snapshot for a subsequent user decision."""
        from .device_usb_preview import _relative, _sha
        scope = self._scope(identity_id, device_id)
        if scope is None or not self._mount_attested(scope, mountpoint, mount_key=mount_key):
            return None
        storage = self.service.storage
        before = deepcopy(storage.device_placements(device_id=device_id))
        report = self.preview(identity_id=identity_id, device_id=device_id,
                              mountpoint=mountpoint)
        if report.status != "scanned" or not report.scan_attested or report.executable:
            return None
        if any(row.reason in ("target_batch_capacity_insufficient", "target_space_insufficient")
               for row in report.rows):
            # Preserve the read-only anomaly report; no executable item may
            # be offered when the complete batch cannot fit.
            if (storage.device_placements(device_id=device_id) != before
                    or not self._mount_attested(scope, mountpoint, mount_key=mount_key)):
                return None
            return report, ()
        intents = {row["artifact_id"]: row for row in before}
        items = []
        for row in report.rows:
            if row.action not in ("upload_candidate", "remove_candidate"):
                continue
            intent = intents.get(row.artifact_id)
            if (not intent or not row.artifact_id.startswith("sha256:")
                    or not _sha(row.artifact_id[7:])
                    or not _relative(intent.get("target_relative_path"))):
                return None
            if row.action == "upload_candidate":
                artifact = storage.artifact_get(row.artifact_id)
                if (not artifact or type(artifact.get("media_format")) is not str
                        or type(artifact.get("size")) is not int or artifact["size"] < 0):
                    return None
                items.append((row.artifact_id, intent["target_relative_path"],
                              artifact["media_format"], None, artifact["size"]))
            else:
                operation = self.completed_copy_operation(identity_id=identity_id,
                    device_id=device_id, artifact_id=row.artifact_id)
                if operation is None:
                    return None
                items.append((row.artifact_id, intent["target_relative_path"], None,
                              operation, 0))
        if (storage.device_placements(device_id=device_id) != before
                or not self._mount_attested(scope, mountpoint, mount_key=mount_key)):
            return None
        return report, tuple(items)

    def admit_delta(
        self, *, identity_id: str, device_id: str, confirmations: tuple,
        mountpoint: Path, expected_profile_epoch: int, mount_key: tuple,
        cancelled: Callable[[], bool] | None = None,
        progress: Callable[[int, int, int], None] | None = None,
    ) -> Callable[[], UsbSyncResult]:
        """Capture a single explicitly confirmed exact delta, then run once.

        No scan or filesystem mutation on the confirmation thread. The
        worker may survive navigation, not owner, binding, configuration,
        source-context, registry, intent or destination revocation.
        """
        from .source_context import source_context_epoch
        from .device_usb_preview import _relative, _sha
        from .device_usb_copy_admission import _MAX_AGE
        from .device_usb_removal_review import _OPERATION_ID
        from ..paths import state_dir

        scope = self._scope(identity_id, device_id)
        now = int(time.time())
        if (scope is None or type(expected_profile_epoch) is not int
                or scope.epoch != expected_profile_epoch
                or type(confirmations) is not tuple or not 1 <= len(confirmations) <= 1000
                or type(mount_key) is not tuple or len(mount_key) != 6
                or not isinstance(mountpoint, Path) or not mountpoint.is_absolute()
                or mountpoint == Path("/") or ".." in mountpoint.parts
                or mount_key[:2] != (scope.fingerprint, mountpoint)
                or type(mount_key[2]) is not str
                or any(type(v) is not int for v in mount_key[3:])):
            raise ValueError("reader_delta_confirmation_invalid")
        service = self.service
        storage, config = service.storage, service.config
        manager = getattr(service, "_plugin_manager", None)
        generation = getattr(manager, "registry_generation", -1)
        epoch = source_context_epoch(service)
        identity = deepcopy(storage.identity_get(identity_id))
        if type(identity) is not dict:
            raise ValueError("reader_delta_confirmation_invalid")
        confirmed = {}
        operation_ids = set()

        def matches_intent(c):
            row = storage.device_placement_get(device_id, c.artifact_id)
            return (type(row) is dict and row.get("device_id") == device_id
                    and row.get("artifact_id") == c.artifact_id
                    and row.get("desired_state") == (
                        "keep" if type(c) is UsbCopyConsent else "remove")
                    and row.get("target_relative_path") == c.target_relative_path
                    and type(row.get("metadata")) is dict
                    and row["metadata"].get("intent_identity_id") == identity_id)

        for c in confirmations:
            if (type(c) not in (UsbCopyConsent, UsbRemovalConsent)
                    or (c.identity_id, c.device_id, c.usb_fingerprint)
                        != (identity_id, device_id, scope.fingerprint)
                    or not _sha(c.sha256) or c.artifact_id != "sha256:" + c.sha256
                    or c.artifact_id in confirmed or not _relative(c.target_relative_path)
                    or type(c.operation_id) is not str or _OPERATION_ID.fullmatch(c.operation_id) is None
                    or c.operation_id in operation_ids
                    or type(c.confirmed_at) is not int or type(c.expires_at) is not int
                    or not 0 <= now - c.confirmed_at <= _MAX_AGE
                    or not now < c.expires_at <= c.confirmed_at + _MAX_AGE
                    or not matches_intent(c)):
                raise ValueError("reader_delta_confirmation_invalid")
            if type(c) is UsbRemovalConsent:
                if (c.copy_operation_id == c.operation_id
                        or self.completed_copy_operation(identity_id=identity_id,
                            device_id=device_id, artifact_id=c.artifact_id) != c.copy_operation_id):
                    raise ValueError("reader_delta_removal_unverified")
            elif c.operation != "upload":
                raise ValueError("reader_delta_confirmation_invalid")
            confirmed[c.artifact_id] = c
            operation_ids.add(c.operation_id)

        def current():
            try:
                return (
                    self.service is service and service.storage is storage and service.config is config
                    and getattr(service, "_plugin_manager", None) is manager
                    and getattr(manager, "registry_generation", -1) == generation
                    and source_context_epoch(service) == epoch
                    and storage.identity_get(identity_id) == identity
                    and all(matches_intent(c) for c in confirmed.values())
                    and self._current(scope, admitted=True)
                )
            except Exception:
                return False

        if not current() or not self._current(scope):
            raise ValueError("reader_delta_scope_revoked")
        plugin_id, check_writer = _pin_writer(service, manager, generation, confirmed.values())
        lock, used = Lock(), [False]

        def check():
            if cancelled is not None and cancelled():
                raise RuntimeError("reader_delta_cancelled")
            check_writer()
            if (not all(c.confirmed_at <= int(time.time()) < c.expires_at
                        for c in confirmed.values())
                    or not self._mount_attested(scope, mountpoint,
                        scope_current=current, mount_key=mount_key)):
                raise ValueError("reader_delta_scope_revoked")

        def profile():
            check()
            return scope.identity_id, scope.identity_root, scope.epoch

        def work():
            with lock:
                if used[0]:
                    return UsbSyncResult("blocked")
                used[0] = True
            try:
                check()
                lock_root = state_dir(create=False) / "usb"
                with InterProcessLock(lock_root / "sync.lock"):
                    check()
                    return synchronize_usb_reader(
                        storage=storage, identity_id=identity_id, device_id=device_id,
                        identity_root=scope.identity_root, mountpoint=mountpoint,
                        lock_root=lock_root, current_profile=profile,
                        plugin_manager=manager, plugin_id=plugin_id,
                        registry_generation=generation, confirmations=confirmed,
                        rights={}, policy_verifier=None, check_cancelled=check,
                        exact_delta=True, cancelled=cancelled, progress=progress,
                    )
            except Exception:
                return UsbSyncResult("cancelled" if cancelled is not None and cancelled() else "blocked")
        return work

    def execute_one(
        self, *, confirmation: UsbRemovalConsent | UsbCopyConsent,
        mountpoint: Path, expected_profile_epoch: int,
        check_cancelled: Callable[[], None] | None = None,
    ) -> UsbSyncResult:
        """Run one confirmed local copy or managed removal; no implicit sync.

        Never accept a rights witness or a policy callback from GTK/plugins.
        Local copy admission is verified by the locked Core executor.

        The UI-pinned account/profile epoch is mandatory. It must be the
        generation *at confirmation*, not the current value looked up in
        this worker: switching A→B→A before execution revokes consent.
        """
        blocked = UsbSyncResult("blocked")
        if (type(confirmation) not in (UsbRemovalConsent, UsbCopyConsent)
                or type(expected_profile_epoch) is not int
                or expected_profile_epoch < 0
                or (check_cancelled is not None and not callable(check_cancelled))):
            return blocked
        scope = self._scope(confirmation.identity_id, confirmation.device_id)
        if (scope is None or scope.epoch != expected_profile_epoch
                or confirmation.usb_fingerprint != scope.fingerprint):
            return blocked
        return self._execute_scoped(
            scope, confirmation=confirmation, mountpoint=mountpoint,
            scope_current=lambda: self._current(scope),
            check_cancelled=check_cancelled,
        )

    def _execute_scoped(self, scope, *, confirmation, mountpoint,
                        scope_current, check_cancelled, mount_key=None):
        blocked = UsbSyncResult("blocked")
        if not self._mount_attested(scope, mountpoint,
                                   scope_current=scope_current,
                                   mount_key=mount_key):
            return blocked
        try:
            manager = getattr(self.service, "_plugin_manager", None)
            generation = getattr(manager, "registry_generation", -1)
            plugin_id, check_writer = _pin_writer(self.service, manager, generation, (confirmation,))
            def check_scope():
                if check_cancelled is not None:
                    check_cancelled()
                check_writer()

            storage = self.service.storage
            placed = storage.device_placement_get(scope.device_id, confirmation.artifact_id)
            if (type(placed) is not dict
                    or placed.get("device_id") != scope.device_id
                    or placed.get("artifact_id") != confirmation.artifact_id
                    or placed.get("desired_state") != ("keep" if type(confirmation) is UsbCopyConsent else "remove")
                    or placed.get("target_relative_path") != confirmation.target_relative_path
                    or type(placed.get("metadata")) is not dict
                    or placed["metadata"].get("intent_identity_id") != scope.identity_id):
                return blocked
            # A positive remove candidate requires the current physical
            # scan AND an exact completed managed-copy receipt. This dry-run
            # itself never grants deletion; the supervisor checks again.
            report = inspect_usb_dry_run(
                storage=storage, identity_id=scope.identity_id,
                device_id=scope.device_id, identity_root=scope.identity_root,
                mountpoint=mountpoint, artifact_id=confirmation.artifact_id,
            )
            if (type(report) is not UsbDryRun
                    or report.status != "scanned"
                    or report.scan_attested is not True
                    or report.executable is not False
                    or type(report.rows) is not tuple
                    or len(report.rows) != 1
                    or type(report.rows[0]) is not UsbPreviewRow
                    or report.rows[0].artifact_id != confirmation.artifact_id
                    or report.rows[0].action != ("upload_candidate" if type(confirmation) is UsbCopyConsent else "remove_candidate")
                    or (type(confirmation) is UsbRemovalConsent
                        and report.rows[0].reason != "managed_removal_requires_confirmation")
                    or report.rows[0].executable is not False
                    or not scope_current()
                    or not self._mount_attested(scope, mountpoint,
                                                scope_current=scope_current,
                                                mount_key=mount_key)):
                return UsbSyncResult("unavailable")

            def current_profile() -> tuple[str, Path, int]:
                # The locked removal review calls this callback before and
                # after physical inode verification. The admitted route
                # checks durable scope/mount; the historical direct API
                # retains its original active-profile/cancellation fence.
                check_scope()
                if not scope_current():
                    raise ValueError("usb_reader_scope_revoked")
                check_scope()
                return scope.identity_id, scope.identity_root, scope.epoch

            check_scope()
            from ..paths import state_dir
            with InterProcessLock(state_dir(create=False) / "usb" / "sync.lock"):
                result = synchronize_usb_reader(
                    storage=storage, identity_id=scope.identity_id,
                    device_id=scope.device_id, identity_root=scope.identity_root,
                    mountpoint=mountpoint, lock_root=state_dir(create=False) / "usb",
                    current_profile=current_profile,
                    plugin_manager=manager, plugin_id=plugin_id,
                    registry_generation=generation,
                    confirmations={confirmation.artifact_id: confirmation},
                    rights={}, policy_verifier=None,
                    artifact_id=confirmation.artifact_id,
                    check_cancelled=check_scope,
                )
            return result if type(result) is UsbSyncResult else blocked
        except Exception:
            return blocked


__all__ = ["ReaderUsbExecutionBrokerImpl"]
