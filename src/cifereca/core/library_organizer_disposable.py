"""Private acceptance runtime, never an admission for an external library.

The factory owns a freshly allocated directory and the complete local Core.
No caller-supplied library, database, service, flag or plugin DTO can enroll.
The caller must isolate XDG paths before opening; this module never changes
process-global environment or starts a supplier. Ordinary Core stays held.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from threading import Lock

from .. import paths

_active = {}
_guard = Lock()


def _inode(path, *, directory):
    if path.resolve(strict=True) != path:
        raise ValueError("disposable_path_changed")
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("disposable_path_type")
    return info.st_dev, info.st_ino


class _DisposableAuthority:
    def __init__(self, base, core, *, _session=None):
        self.base, self.core = base, core
        self._session = _session
        self._manifest = None
        self._manifest_lock = None
        self.pid = os.getpid()
        self.root = base / "library"
        self.database = base / "state.sqlite"
        self.config = base / "config.json"
        self.root_stamp = _inode(self.root, directory=True)
        self.database_stamp = _inode(self.database, directory=False)
        self.config_stamp = _inode(self.config, directory=False)
        self.account, = core.library.accounts
        self.base_stamp = _inode(base, directory=True)
        self.live = True

    def bind_manifest(self, scope, lock, manifest):
        """The independent route admits exactly one confirmed manifest."""
        if self._session is None:
            return True
        from time import monotonic
        from .library_organizer_pilot_manifest import _PilotManifest
        with _guard:
            if (self._manifest is not None or not self.live
                    or type(manifest) is not _PilotManifest
                    or manifest._scope is not scope or not manifest._confirmed
                    or monotonic() >= manifest._expires
                    or scope.service is not self.core.library):
                self.live = False
                self._session.close()
                return False
            self._manifest = manifest
            self._manifest_lock = lock
        return self.current(scope, lock)

    def current(self, scope, lock):
        from time import monotonic
        from ..locking import InterProcessLock
        try:
            with _guard:
                if not self.live or _active.get(id(scope.service)) is not self:
                    return False
            return (
                self.pid == os.getpid()
                and (self._session is None or (
                    self._manifest is not None
                    and self._manifest._scope is scope
                    and self._manifest._confirmed
                    and monotonic() < self._manifest._expires
                    and self._manifest_lock is lock
                    and self._session.current()))
                and scope.service is self.core.library
                and scope.storage is self.core.storage
                and scope.config is self.core.config
                and scope.root == self.root
                and scope.database == self.database
                and Path(scope.config.path) == self.config
                and not scope.config.get("providers.accounts", [])
                and tuple(scope.service.accounts) == (self.account,)
                and (self.account.provider_id, self.account.credential_id,
                     self.account.unique_id) == ("local", "local", "local")
                and _inode(self.config, directory=False) == self.config_stamp
                and _isolated_paths(self.base)
                and _inode(self.base, directory=True) == self.base_stamp
                and _inode(self.root, directory=True) == self.root_stamp
                and _inode(self.database, directory=False) == self.database_stamp
                and type(lock) is InterProcessLock
                and lock.path == paths.acquisition_lock_file(create=False)
                and lock.path.is_relative_to(self.base / "state")
                and lock.strict_current()
            )
        except Exception:
            return False


def _isolated_paths(base):
    for name, getter in (
        ("config", paths.config_dir), ("data", paths.data_dir),
        ("cache", paths.cache_dir), ("state", paths.state_dir),
    ):
        candidate = getter(create=False)
        if (not candidate.is_relative_to(base / name)
                or candidate.resolve() != candidate):
            return False
    return True


@contextmanager
def _disposable_directory():
    """Allocate a private fresh directory; never accept an existing path."""
    with TemporaryDirectory(prefix="cifereca-organizer-") as directory:
        yield Path(directory).resolve(strict=True)


@contextmanager
def disposable_organizer_runtime(*, _seed_existing=None):
    """Yield fresh directory and one-shot opener for isolated acceptance.

    The opener is bound to this allocation, not an arbitrary supplied path.
    Set isolated XDG paths in the dedicated test process before opening.
    The optional private fixture seeder runs in an ordinary held Core, which
    is closed before the independently owned allocation admits a second Core.
    No path, prior writer grant or seeder verdict can authorize a write.
    """
    with _disposable_directory() as base:
        used = False
        live = True
        allocation_stamp = _inode(base, directory=True)
        opener_guard = Lock()

        @contextmanager
        def open_core():
            nonlocal used
            with opener_guard:
                if used or not live:
                    raise ValueError("disposable_runtime_consumed")
                used = True
            from ..config import Config
            from .runtime import CiferecaCore

            if (_inode(base, directory=True) != allocation_stamp
                    or not _isolated_paths(base) or any(base.iterdir())):
                raise ValueError("disposable_environment_not_isolated")
            root = base / "library"
            root.mkdir(mode=0o700)
            config_path = base / "config.json"
            config = Config(config_path)
            config.set("library.directory", str(root))
            config.set("providers.accounts", [])
            config.set("identities", [{"id": "A", "label": "A", "directory_name": "A"}])
            config.save()
            database_path = base / "state.sqlite"

            def open_runtime():
                return CiferecaCore.open(
                    config_path=config_path, database_path=database_path,
                    builtin_ui=False, no_plugins=True, activate_plugins=False,
                    diagnostics_enabled=False,
                )

            def coordinates():
                return (_inode(base, directory=True), _inode(root, directory=True),
                        _inode(database_path, directory=False),
                        _inode(config_path, directory=False), config_path.read_bytes())

            sealed = None
            if _seed_existing is not None:
                # The first Core is deliberately not registered in _active.
                # Preserve the configuration and the physical coordinates;
                # a seeder may populate the catalogue but cannot replace them.
                with open_runtime() as seed:
                    sealed = coordinates()
                    _seed_existing(seed)
                    if coordinates() != sealed:
                        raise ValueError("disposable_seed_coordinates_changed")
                with opener_guard:
                    if (not live or coordinates() != sealed
                            or not _isolated_paths(base)):
                        raise ValueError("disposable_seed_coordinates_changed")

            with open_runtime() as core:
                if sealed is not None and coordinates() != sealed:
                    raise ValueError("disposable_seed_coordinates_changed")
                account, = core.library.accounts
                if (account.provider_id, account.credential_id, account.unique_id) != (
                        "local", "local", "local"):
                    raise ValueError("disposable_nonlocal_account")
                authority = _DisposableAuthority(base, core)
                # Registration and parent expiry share the same lock order:
                # an opener stalled during Core construction cannot enroll
                # authority after the allocation supervisor has exited.
                with opener_guard:
                    if not live or authority.base_stamp != allocation_stamp:
                        raise ValueError("disposable_runtime_consumed")
                    with _guard:
                        _active[id(core.library)] = authority
                try:
                    yield core
                finally:
                    with _guard:
                        authority.live = False
                        _active.pop(id(core.library), None)

        try:
            yield base, open_core
        finally:
            with opener_guard:
                live = False
                with _guard:
                    for key, authority in tuple(_active.items()):
                        if authority.base == base:
                            authority.live = False
                            _active.pop(key, None)

@contextmanager
def _independent_organizer_runtime(witness):
    """Private synthetic admission, only from an authenticated root supervisor.

    The launcher owns the allocation from its creation and is responsible for
    UID exclusion. An arbitrary library path or ordinary witness without a
    supervisor-pinned canonical lock cannot enroll. No production opener.
    """
    from .library_organizer_session_witness import _IndependentSessionWitness
    from .runtime import CiferecaCore

    if type(witness) is not _IndependentSessionWitness:
        raise ValueError("independent_session_required")
    base = witness._base
    try:
        if (not base.parent.name.startswith("cifereca-independent-")
                or not _isolated_paths(base)
                or not witness.claim(paths.acquisition_lock_file(create=False))):
            raise ValueError("independent_session_not_isolated")
        with CiferecaCore.open(
            config_path=base / "config.json", database_path=base / "state.sqlite",
            builtin_ui=False, no_plugins=True, activate_plugins=False,
            diagnostics_enabled=False,
        ) as core:
            if not witness.current() or not _isolated_paths(base):
                raise ValueError("independent_session_changed")
            authority = _DisposableAuthority(base, core, _session=witness)
            with _guard:
                if id(core.library) in _active:
                    raise ValueError("independent_session_already_registered")
                _active[id(core.library)] = authority
            try:
                yield core
            finally:
                with _guard:
                    authority.live = False
                    _active.pop(id(core.library), None)
    finally:
        witness.close()


def _disposable_authority(scope, lock, *, _manifest=None):
    with _guard:
        authority = _active.get(id(scope.service))
    if authority is None:
        return None
    if _manifest is not None and not authority.bind_manifest(scope, lock, _manifest):
        return None
    return authority if authority.current(scope, lock) else None
