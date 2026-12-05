"""Headless projection of local checks and the existing passive provider evidence."""
from collections import deque
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic
from uuid import uuid4

from ..plugin_api.capture_vault import CaptureScope
from ..plugin_api.status import StatusCapability, StatusSnapshot, StatusTransition
from .capture_vault_service import capture_scope_authorizer
from .provider_health_inventory import registered_health
from .source_context import source_context_epoch
from .status_recipes import StatusRecipes

_LOCAL_INTERVAL = 300
_LOCAL_FRESHNESS = timedelta(seconds=2 * _LOCAL_INTERVAL)
_PROVIDER_FRESHNESS = timedelta(days=1)
_LIMIT = 256
_LOCAL_CHECKS = (
    ("core", "core.lifecycle"),
    ("storage", "storage.database"),
    ("diagnostics", "diagnostics.configuration"),
)
_DESCRIPTIVE = (
    ("runtime", "runtime.status"),
    ("sync", "sync.opening"),
    ("reader", "reader.usb"),
    ("performance", "ui.performance"),
)


def _date(value):
    try:
        date = datetime.fromisoformat(value)
        return date if date.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def _freshness(date, now, limit):
    if date is None or date > now:
        return "unverified"
    return "stale" if now - date > limit else "fresh"


class CoreStatus:
    def __init__(self, service, health, periodic, tasks):
        self._service = service
        self._health = health
        self._authorize = capture_scope_authorizer(service)
        self._periodic = periodic
        self._instance = uuid4().hex
        self._lock = Lock()
        self._closed = False
        self._local = ()
        self._changes = deque(maxlen=_LIMIT)
        self._recipes = StatusRecipes(service, tasks)
        self._commands_current = self._commands_available

    def start(self):
        self._periodic.register("status", self._tick, interval=_LOCAL_INTERVAL)

    def _tick(self):
        self._check_local()
        self._recipes.tick()

    def close(self):
        with self._lock:
            self._closed = True
        self._recipes.close()

    def for_activation(self, plugin_id, *, current):
        if plugin_id == "ui.page.status" and current() is True:
            return _StatusPort(self, current)
        return None

    def _commands_available(self):
        return not self._closed

    def request_recipe(self, option, *, confirmed=False, current=None):
        """Trusted Core command for a separately confirmed, exact recipe."""
        def admitted():
            return self._commands_current() and (current is None or current() is True)

        return self._recipes.request(option, confirmed=confirmed, current=admitted)

    def set_periodic_recipe(self, option, *, enabled, confirmed=False):
        """Trusted Core command. Consent is session-only and off at restart."""
        return self._recipes.set_periodic(option, enabled=enabled, confirmed=confirmed,
                                          current=self._commands_current)

    def _generation(self, identity_id):
        if (self._closed or type(identity_id) is not str or not identity_id
                or getattr(self._service.current_identity, "identity_id", None) != identity_id):
            return None
        health = self._health.setting_state()
        if health is None:
            return None
        return (self._instance, source_context_epoch(self._service),
                self._service._account_context_epoch, health[1],
                self._service.plugin_manager.registry_generation)

    def generation_current(self, identity_id, generation):
        """Internal export guard: same epoch as snapshot, without projection I/O."""
        return generation is not None and self._generation(identity_id) == generation

    def _check_local(self):
        with self._lock:
            if self._closed:
                return
            service = self._service
            try:
                # Confirm the existing DB file only. Do not open a second
                # connection, create a directory, or attest DB integrity.
                storage = "file_present" if service.storage.path.is_file() else "unverified"
            except OSError:
                storage = "error"
            outcomes = ("running", storage,
                        "configured" if service.diagnostics.enabled else "disabled")
            now = datetime.now(timezone.utc)
            previous = {row[0]: row[2] for row in self._local}
            self._local = tuple((name, authority, outcome, now)
                                for (name, authority), outcome in zip(_LOCAL_CHECKS, outcomes))
            for name, _, outcome, date in self._local:
                old = previous.get(name)
                if old != outcome:
                    self._changes.append(StatusTransition(name, None, old, outcome, date))

    def _provider_rows(self, identity_id, now):
        result = []
        scopes = {}
        enabled = self._health.setting_state()
        if enabled is None:
            return (), (), False
        for scope, configured, observation in registered_health(self._service, self._health, identity_id):
            exact = CaptureScope(scope.provider, scope.instance, scope.account, scope.identity)
            if scope.identity and (scope.identity != identity_id
                                   or not self._authorize("ui.page.diagnostics", exact)):
                continue
            if scope in scopes:
                continue
            if len(result) == _LIMIT:
                return tuple(result), self._provider_changes(scopes), True
            scopes[scope] = exact
            date = _date(observation.observed_at) if observation is not None else None
            if not configured or not enabled[0]:
                outcome = "disabled" if not configured else "observation_disabled"
                coverage, date = "unverified", None
            elif observation is None or date is None or date > now:
                outcome, coverage = "unverified", "unverified"
                date = None
            else:
                outcome, coverage = observation.outcome.value, "scope"
            result.append(StatusCapability(scope.capability, "provider.health", exact, outcome,
                                          coverage, date, _freshness(date, now, _PROVIDER_FRESHNESS)))
        return tuple(result), self._provider_changes(scopes), False

    def _provider_changes(self, scopes):
        now = datetime.now(timezone.utc)
        return tuple(StatusTransition(scope.capability, scopes[scope],
                                      prior.value if prior is not None else None, outcome.value, date)
                     for scope, prior, outcome, stamp in self._health.transition_history(scopes)
                     if (date := _date(stamp)) is not None and date <= now)

    def _runtime_row(self, now):
        result = self._service.cached_runtime_status()
        if result is None:
            return None
        state, stamp = result
        age = monotonic() - stamp
        if age < 0:
            return None
        outcome = ("reported_operational" if state.get("operational") is True
                    else "reported_unavailable")
        date = now - timedelta(seconds=age)
        return StatusCapability("runtime", "runtime.status", None, outcome, "local", date,
                                _freshness(date, now, timedelta(minutes=1)))

    def _sync_row(self, identity_id, now):
        run = self._service.storage.latest_sync_run(identity_id)
        if run is None or run["identity_id"] != identity_id:
            return None
        if run["status"] not in ("success", "partial", "failed", "error", "cancelled"):
            return None
        stamp = run["finished_at"]
        if type(stamp) is int:
            date = datetime.fromtimestamp(stamp, timezone.utc) if stamp > 0 else None
        else:
            date = _date(stamp)
        if date is None or date > now:
            return None
        return StatusCapability("sync", "sync.opening", None, run["status"], "scope", date,
                                _freshness(date, now, _PROVIDER_FRESHNESS))

    def snapshot(self, identity_id):
        generation = self._generation(identity_id)
        if generation is None:
            return None
        now = datetime.now(timezone.utc)
        try:
            providers, changes, truncated = self._provider_rows(identity_id, now)
        except Exception:
            # One failing inventory must not upgrade a missing or incomplete
            # result to an empty (healthy) provider inventory.
            providers, changes, truncated = (), (), True
        with self._lock:
            checked = self._local
            transitions = (*self._changes, *changes)
        last = tuple(sorted(transitions, key=lambda change: change.observed_at)[-_LIMIT:])
        observed = {name: StatusCapability(name, authority, None, outcome, "local", date,
                                          _freshness(date, now, _LOCAL_FRESHNESS))
                    for name, authority, outcome, date in checked}
        for name, read in (("runtime", lambda: self._runtime_row(now)),
                           ("sync", lambda: self._sync_row(identity_id, now))):
            try:
                row = read()
            except Exception:
                truncated = True
            else:
                if row is not None:
                    observed[name] = row
        local = tuple(observed.get(name) or StatusCapability(name, authority, None, "unverified", "unverified")
                      for name, authority in (*_LOCAL_CHECKS, *_DESCRIPTIVE))
        if self._generation(identity_id) != generation:
            return None
        return StatusSnapshot(identity_id, generation, (*local, *providers), last,
                              truncated or len(transitions) > _LIMIT)

    def check_local(self, identity_id):
        if self._generation(identity_id) is None:
            return None
        self._check_local()
        return self.snapshot(identity_id)


class _StatusPort:
    def __init__(self, status, current):
        self._status = status
        self._current = current

    def snapshot(self, identity_id):
        result = self._status.snapshot(identity_id) if self._current() is True else None
        return result if self._current() is True else None

    def check_local(self, identity_id):
        result = self._status.check_local(identity_id) if self._current() is True else None
        return result if self._current() is True else None

    def recipe_options(self):
        options = self._status._recipes.options() if self._current() is True else ()
        return options if self._current() is True else ()
