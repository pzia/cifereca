"""Private acceptance runtime, never an admission for an existing library.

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
_recovery_active = {}
_guard = Lock()


def _inode(path, *, directory):
    if path.resolve(strict=True) != path:
        raise ValueError("disposable_path_changed")
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("disposable_path_type")
    return info.st_dev, info.st_ino


class _DisposableAuthority:
    _registry = _active

    def __init__(self, base, core):
        self.base, self.core = base, core
        self.pid = os.getpid()
        self.root = base / "library"
        self.database = base / "state.sqlite"
        self.config = base / "config.json"
        self.root_stamp = _inode(self.root, directory=True)
        self.database_stamp = _inode(self.database, directory=False)
        self.base_stamp = _inode(base, directory=True)
        self.live = True

    def current(self, scope, lock):
        from ..locking import InterProcessLock
        try:
            with _guard:
                if not self.live or self._registry.get(id(scope.service)) is not self:
                    return False
            return (
                self.pid == os.getpid()
                and scope.service is self.core.library
                and scope.storage is self.core.storage
                and scope.config is self.core.config
                and scope.root == self.root
                and scope.database == self.database
                and Path(scope.config.path) == self.config
                and not scope.config.get("providers.accounts", [])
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
def disposable_organizer_runtime():
    """Yield fresh directory and one-shot opener for isolated acceptance.

    The opener is bound to this allocation, not an arbitrary supplied path.
    Set isolated XDG paths in the dedicated test process before opening.
    """
    with _disposable_directory() as base:
        used = False

        @contextmanager
        def open_core():
            nonlocal used
            if used:
                raise ValueError("disposable_runtime_consumed")
            used = True
            from ..config import Config
            from .runtime import CiferecaCore

            if not _isolated_paths(base) or any(base.iterdir()):
                raise ValueError("disposable_environment_not_isolated")
            root = base / "library"
            root.mkdir(mode=0o700)
            config_path = base / "config.json"
            config = Config(config_path)
            config.set("library.directory", str(root))
            config.set("providers.accounts", [])
            config.set("identities", [{"id": "A", "label": "A", "directory_name": "A"}])
            config.save()
            with CiferecaCore.open(
                config_path=config_path, database_path=base / "state.sqlite",
                builtin_ui=False, no_plugins=True, activate_plugins=False,
                diagnostics_enabled=False,
            ) as core:
                account, = core.library.accounts
                if (account.provider_id, account.credential_id, account.unique_id) != (
                        "local", "local", "local"):
                    raise ValueError("disposable_nonlocal_account")
                authority = _DisposableAuthority(base, core)
                with _guard:
                    _active[id(core.library)] = authority
                try:
                    yield core
                finally:
                    with _guard:
                        authority.live = False
                        _active.pop(id(core.library), None)

        yield base, open_core

def _disposable_authority(scope, lock):
    with _guard:
        authority = _active.get(id(scope.service))
    return authority if authority is not None and authority.current(scope, lock) else None


class _SupervisedRecoveryAuthority(_DisposableAuthority):
    """Separate registry: never recognized by the normal writer."""
    _registry = _recovery_active


@contextmanager
def supervised_disposable_recovery():
    """Fresh allocation owned by a supervisor, surviving its worker exit.

    The supervisor retains the allocation identity in memory. A forked
    dedicated acceptance worker may open the fresh Core; only the original
    allocating process may subsequently reopen for cleanup. Never accept
    a caller-provided library or resurrect the writer grant.
    """
    with disposable_organizer_runtime() as (base, open_core):
        creator = os.getpid()
        allocated = _inode(base, directory=True)
        recovered = False

        @contextmanager
        def reopen():
            nonlocal recovered
            if (recovered or os.getpid() != creator
                    or _inode(base, directory=True) != allocated
                    or not _isolated_paths(base)):
                raise ValueError("disposable_recovery_scope")
            recovered = True
            from ..config import Config
            from .runtime import CiferecaCore
            for path, directory in ((base / "library", True),
                                    (base / "config.json", False),
                                    (base / "state.sqlite", False),
                                    (base / "organizer-recovery", True)):
                _inode(path, directory=directory)
            config = Config(base / "config.json")
            if (config.get("library.directory") != str(base / "library")
                    or config.get("providers.accounts", [])):
                raise ValueError("disposable_recovery_config_changed")
            with CiferecaCore.open(
                config_path=base / "config.json", database_path=base / "state.sqlite",
                builtin_ui=False, no_plugins=True, activate_plugins=False,
                diagnostics_enabled=False,
            ) as core:
                account, = core.library.accounts
                if (account.provider_id, account.credential_id, account.unique_id) != (
                        "local", "local", "local"):
                    raise ValueError("disposable_nonlocal_account")
                authority = _SupervisedRecoveryAuthority(base, core)
                with _guard:
                    _recovery_active[id(core.library)] = authority
                try:
                    yield core
                finally:
                    with _guard:
                        authority.live = False
                        _recovery_active.pop(id(core.library), None)

        yield base, open_core, reopen


def _disposable_cleanup_authority(scope, lock):
    authority = _disposable_authority(scope, lock)
    if authority is not None:
        return authority
    with _guard:
        authority = _recovery_active.get(id(scope.service))
    return (authority if type(authority) is _SupervisedRecoveryAuthority
            and authority.current(scope, lock) else None)
