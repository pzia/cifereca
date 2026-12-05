"""Status controls the cadence and consent. The existing recipe owns all reads."""
from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock
from time import monotonic

from ..logging_utils import trace_disable_generation
from ..plugin_api.capture_vault import CaptureScope
from ..plugin_api.status import StatusRecipeOption
from .provider_health_recipe import recipe_options, run_recipe

_INTERVAL = 3600


@dataclass(frozen=True, slots=True)
class _Consent:
    option: StatusRecipeOption
    trace_generation: int
    current: Callable[[], bool]


class _RecipeControl:
    def __init__(self, control, admitted):
        self._control = control
        self._admitted = admitted

    def cancelled(self):
        return self._control.cancelled() or not self._admitted()


class StatusRecipes:
    def __init__(self, service, tasks):
        self._service = service
        self._tasks = tasks
        self._lock = RLock()
        self._closed = False
        self._periodic = None
        self._due = 0.0
        self._inflight = None
        self._inflight_periodic = None

    def _registry_generation(self):
        manager = getattr(self._service, "plugin_manager", None)
        return getattr(manager, "registry_generation", 0)

    def _eligible(self, option):
        if (type(option) is not StatusRecipeOption or type(option.scope) is not CaptureScope
                or type(option.registry_generation) is not int
                or option.registry_generation != self._registry_generation()
                or type(option.generation) is not tuple or len(option.generation) != 4
                or any(type(value) is not want
                       for value, want in zip(option.generation, (int, int, str, int)))
                or any(type(coord) is not str for coord in (option.scope.provider_id,
                       option.scope.instance_id, option.scope.account_id, option.scope.identity_id))):
            return False
        return any(row["enabled"] and row["scope"] == option.scope
                   and row["generation"] == option.generation
                   for row in recipe_options(self._service))

    @staticmethod
    def _trace_current():
        from ..http_trace import HTTP_TRACE
        return HTTP_TRACE.status()["active"] is True

    def _live(self, consent):
        return (not self._closed and consent.current() is True
                and self._trace_current()
                and trace_disable_generation() == consent.trace_generation
                and type(consent.option) is StatusRecipeOption
                and consent.option.registry_generation == self._registry_generation())

    def _valid(self, consent):
        return self._live(consent) and self._eligible(consent.option)

    def options(self):
        with self._lock:
            if self._closed:
                return ()
            grant = self._periodic
            active = grant if grant is not None and self._valid(grant) else None
            generation = self._registry_generation()
            rows = tuple(StatusRecipeOption(row["scope"], row["generation"],
                                            bool(active and active.option.scope == row["scope"]),
                                            generation)
                         for row in recipe_options(self._service) if row["enabled"])
            return rows if generation == self._registry_generation() else ()

    def set_periodic(self, option, *, enabled, confirmed, current):
        if type(option) is not StatusRecipeOption or type(enabled) is not bool:
            return False
        with self._lock:
            if self._closed or current() is not True:
                return False
            if not enabled:
                grant = self._periodic
                if (grant is None or grant.current is not current
                        or (grant.option.scope, grant.option.generation)
                           != (option.scope, option.generation)):
                    return False
                self._periodic = None
                if self._inflight_periodic is grant:
                    self._inflight.cancel()
                return True
            consent = _Consent(option, trace_disable_generation(), current)
            if confirmed is not True or not self._valid(consent):
                return False
            if self._periodic is not None and self._valid(self._periodic):
                return self._periodic.option.scope == option.scope
            self._periodic = consent
            self._due = monotonic() + _INTERVAL
            return True

    def request(self, option, *, confirmed, current):
        if confirmed is not True:
            return None
        with self._lock:
            return self._submit(_Consent(option, trace_disable_generation(), current), periodic=False)

    def tick(self):
        with self._lock:
            consent = self._periodic
            if consent is None:
                return
            if not self._valid(consent):
                self._periodic = None
                if self._inflight_periodic is consent:
                    self._inflight.cancel()
                return
            if monotonic() >= self._due and self._submit(consent, periodic=True) is not None:
                self._due = monotonic() + _INTERVAL

    def _submit(self, consent, *, periodic):
        if not self._valid(consent) or (self._inflight is not None and not self._inflight.done()):
            return None

        def admitted():
            with self._lock:
                return (not periodic or self._periodic is consent) and self._live(consent)

        def run(control):
            guarded = _RecipeControl(control, admitted)
            option = consent.option
            if guarded.cancelled() or not self._eligible(option):
                return ()
            result = run_recipe(self._service, option.scope, option.generation,
                                confirmed=True, control=guarded)
            return result if not guarded.cancelled() and self._eligible(option) else ()

        self._inflight = self._tasks.submit(run, label="Vérification Status", kind="core")
        self._inflight_periodic = consent if periodic else None
        return self._inflight

    def close(self):
        with self._lock:
            self._closed = True
            self._periodic = None
            handle = self._inflight
            self._inflight = None
            self._inflight_periodic = None
        if handle is not None:
            handle.cancel()
