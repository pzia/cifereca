"""Status observes existing authorities and schedules only explicitly admitted work."""
from datetime import datetime, timedelta, timezone
from threading import Event, Thread, current_thread
from types import SimpleNamespace

import pytest

from cifereca.core import status_recipes
from cifereca.core.activation_scoped_broker import ActivationBrokerResolver
from cifereca.core.periodic import PeriodicCoordinator
from cifereca.core.provider_health_projection import Observation, Outcome, Scope
from cifereca.core.runtime import CiferecaCore
from cifereca.core.source_context import revoke_source_context
from cifereca.logging_utils import diagnostics_level, set_diagnostics_level
from cifereca.plugin_api import STATUS_CONTRACT, StatusBroker, StatusRecipeOption
from cifereca.plugin_api.capture_vault import CaptureScope


@pytest.fixture
def core(tmp_path):
    with CiferecaCore.open(config_path=tmp_path / "config.json",
                           database_path=tmp_path / "state.sqlite",
                           builtin_ui=False, no_plugins=True, activate_plugins=False) as instance:
        yield instance


def test_status_broker_admission_and_lifecycle(core, tmp_path):
    status = core.plugins.broker("status")
    resolve = core.plugins.broker
    absent = ActivationBrokerResolver(resolve, resolve, "ui.page.status", ())
    foreign = ActivationBrokerResolver(resolve, resolve, "provider.sample", ("status",))
    resolver = ActivationBrokerResolver(resolve, resolve, "ui.page.status", ("status",))
    assert absent("status") is foreign("status") is None
    port = resolver("status")
    assert isinstance(port, StatusBroker)
    assert not hasattr(port, "request_recipe")
    assert not hasattr(port, "set_periodic_recipe")
    identity = core.library.current_identity.identity_id
    assert port.snapshot("") is port.check_local("another-profile") is None
    snapshot = port.check_local(identity)
    assert snapshot.schema == STATUS_CONTRACT
    assert snapshot.identity_id == identity
    capabilities = {row.capability: row for row in snapshot.capabilities}
    assert capabilities["storage"].outcome == "file_present"
    assert capabilities["storage"].freshness == "fresh"
    assert capabilities["runtime"].outcome == capabilities["sync"].outcome == "unverified"
    assert port.recipe_options() == ()
    assert not (tmp_path / "capture-vault-v1").exists()
    assert not (tmp_path / "capture-secrets").exists()
    assert set(core._periodic._jobs) == {"status"}
    assert core._periodic._thread.is_alive()
    assert core.brokers["tasks"]._executor is None
    resolver.close()
    assert resolver("status") is None
    assert port.snapshot(identity) is port.check_local(identity) is None
    assert port.recipe_options() == ()
    core.close()
    assert not core._periodic._thread.is_alive()


def test_vault_keeps_lazy_maintenance_after_core_start(core, tmp_path, monkeypatch):
    vault = core.brokers["capture.vault"]
    entered = Event()
    called = []

    def maintain():
        called.append(current_thread())
        entered.set()

    monkeypatch.setattr(vault, "_maintain_periodically", maintain)
    vault.start_maintenance()
    assert not entered.is_set()
    port = vault.for_plugin("ui.page.browser-recorder")
    writer = port.begin(CaptureScope(), "synthetic-trace", consented=True)
    writer.save(b"local synthetic observation", "completed", force=True)
    assert entered.wait(2)
    assert core._periodic._jobs["capture-retention"].interval == 3600
    vault.start_maintenance()
    assert called == [core._periodic._thread]
    assert set(core._periodic._jobs) == {"status", "capture-retention"}
    vault.close()
    assert core._periodic._thread.is_alive()
    assert set(core._periodic._jobs) == {"status"}


def test_periodic_shutdown_joins_and_does_not_run_the_next_job():
    worker = PeriodicCoordinator()
    entered, release, closed = Event(), Event(), Event()
    unexpected = Event()

    def hold():
        entered.set()
        release.wait(5)

    def shutdown():
        worker.close()
        closed.set()

    closer = Thread(target=shutdown)
    try:
        assert worker.register("capture-retention", hold, interval=3600)
        assert entered.wait(2)
        assert worker.register("status", unexpected.set, interval=300)
        closer.start()
        with worker._changed:
            assert worker._changed.wait_for(lambda: worker._closed, timeout=2)
        assert not closed.is_set()
    finally:
        release.set()
        if closer.ident is not None:
            closer.join(2)
        worker.close()
    assert closed.is_set()
    assert not unexpected.is_set()
    assert not worker.register("late", unexpected.set, interval=1)


def test_periodic_worker_isolates_errors_between_jobs():
    worker = PeriodicCoordinator()
    healthy = Event()

    def fails():
        raise ValueError("synthetic maintenance failure")

    try:
        assert worker.register("fails", fails, interval=3600)
        assert worker.register("healthy", healthy.set, interval=3600)
        assert healthy.wait(2)
    finally:
        worker.close()


def test_snapshot_scopes_history_without_draining_notifications(core, monkeypatch):
    service = core.library
    status = core.plugins.broker("status")
    identity = service.current_identity.identity_id
    health = service._provider_health
    health.set_enabled(True)
    scope = Scope("provider.sample", "connection", "account", identity, "search")
    foreign = Scope("provider.sample", "foreign", "account", "other", "search")
    without_observation = Scope("provider.sample", "connection", "account", identity, "loans")
    disabled = Scope("provider.sample", "connection", "account", identity, "personal_library")
    monkeypatch.setattr(status, "_authorize", lambda _, scope: scope.identity_id == identity)

    def project(*_args):
        return tuple((candidate, candidate != disabled, health.snapshot(candidate)[0])
                     for candidate in (scope, foreign, without_observation, disabled))

    monkeypatch.setattr("cifereca.core.status.registered_health", project)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=2)).isoformat()
    recent = (now - timedelta(days=1, seconds=2)).isoformat()
    for candidate, outcome, date, evidence in (
        (scope, Outcome.NETWORK, old, "observed-failure"),
        (scope, Outcome.ATTESTED_EMPTY, recent, "observed-empty"),
        (foreign, Outcome.SUCCESS, recent, "foreign-evidence"),
    ):
        health.observe(candidate, Observation(outcome, "1", date, evidence), lease=health.lease())
    assert len(health.drain_transitions()) == 3
    view = status.snapshot(identity)
    by_capability = {item.capability: item for item in view.capabilities}
    assert by_capability["search"].outcome == "attested_empty"
    assert by_capability["search"].freshness == "stale"
    assert by_capability["search"].scope == CaptureScope("provider.sample", "connection", "account", identity)
    assert by_capability["loans"].outcome == "unverified"
    assert by_capability["personal_library"].outcome == "disabled"
    assert [(change.capability, change.outcome) for change in view.transitions if change.scope] == [
        ("search", "network"), ("search", "attested_empty"),
    ]
    assert health.drain_transitions() == ()
    health.set_enabled(False)
    health.set_enabled(True)
    assert status.snapshot(identity).generation != view.generation
    assert all(change.scope is None for change in status.snapshot(identity).transitions)


def test_runtime_and_sync_status_only_project_existing_observations(core, monkeypatch):
    from time import monotonic

    service = core.library
    status = core.brokers["status"]
    identity = service.current_identity.identity_id
    prior = datetime.now(timezone.utc) - timedelta(days=2)
    service.storage.sync_run_put({
        "identity_id": identity, "status": "partial",
        "started_at": int(prior.timestamp()) - 1, "finished_at": int(prior.timestamp()),
    })
    service.storage.sync_run_put({
        "identity_id": "foreign", "status": "failed",
        "started_at": int(prior.timestamp()), "finished_at": int(prior.timestamp()),
    })
    service._kobo_adept_state_cache = {"available": True, "operational": True}
    service._kobo_adept_state_cache_at = monotonic() - 65

    def probe(*_a, **_kw):
        pytest.fail("Status must never invoke runtime discovery")

    monkeypatch.setattr(service, "kobo_adept_state", probe)
    rows = {row.capability: row for row in status.snapshot(identity).capabilities}
    assert (rows["runtime"].outcome, rows["runtime"].freshness) == ("reported_operational", "stale")
    assert (rows["sync"].outcome, rows["sync"].freshness) == ("partial", "stale")
    assert status.snapshot("foreign") is None


def test_projection_rejects_context_aba_and_records_partial_failure(core, monkeypatch):
    status = core.plugins.broker("status")
    service = core.library
    identity = service.current_identity.identity_id

    def change(*_):
        revoke_source_context(service)
        revoke_source_context(service)
        return ()

    monkeypatch.setattr("cifereca.core.status.registered_health", change)
    assert status.snapshot(identity) is None

    def fail(*_):
        raise ValueError("synthetic inventory error")

    monkeypatch.setattr("cifereca.core.status.registered_health", fail)
    snapshot = status.check_local(identity)
    assert snapshot.truncated
    assert any(row.capability == "storage" and row.outcome == "file_present" for row in snapshot.capabilities)
    assert all(row.scope is None for row in snapshot.capabilities)


class _Task:
    def __init__(self, work):
        self.work = work
        self.finished = False
        self.revoked = False

    def cancelled(self):
        return self.revoked

    def cancel(self):
        self.revoked = True

    def done(self):
        return self.finished

    def run(self):
        try:
            return self.work(self)
        finally:
            self.finished = True


def test_remote_status_requires_separate_exact_consent_and_cancels_stale_work(monkeypatch):
    prior = diagnostics_level()
    try:
        set_diagnostics_level("normal")
        current = Event()
        current.set()
        live = current.is_set
        scope = CaptureScope("provider.sample", "instance", "borrower", "identity")
        generation = (0, 0, "generation", 0)
        option = StatusRecipeOption(scope, generation, False, 0)
        task_rows, executed = [], []
        inventory = [{"scope": scope, "generation": generation, "enabled": True}]
        now = [0]
        monkeypatch.setattr(status_recipes, "monotonic", lambda: now[0])
        monkeypatch.setattr(status_recipes, "recipe_options", lambda _service: inventory)

        def run(_service, exact, token, *, confirmed, control):
            assert confirmed and not control.cancelled()
            executed.append((exact, token))
            return ("fixture-result",)

        def submit(work, **_):
            handle = _Task(work)
            task_rows.append(handle)
            return handle

        monkeypatch.setattr(status_recipes, "run_recipe", run)
        manager = SimpleNamespace(registry_generation=0)
        service = SimpleNamespace(plugin_manager=manager)
        recipes = status_recipes.StatusRecipes(service, SimpleNamespace(submit=submit))
        recipes.tick()
        assert not task_rows
        assert not recipes.set_periodic(option, enabled=True, confirmed=True, current=live)
        set_diagnostics_level("trace")
        assert recipes.request(option, confirmed=False, current=live) is None
        foreign = StatusRecipeOption(CaptureScope("provider.sample", "other", "borrower", "identity"),
                                     generation, False, 0)
        assert not recipes.set_periodic(foreign, enabled=True, confirmed=True, current=live)
        assert recipes.set_periodic(option, enabled=True, confirmed=True, current=live)
        assert recipes.options()[0].periodic
        now[0] = 3599
        recipes.tick()
        assert not task_rows
        now[0] = 3600
        recipes.tick()
        recipes.tick()
        assert len(task_rows) == 1
        assert recipes.request(option, confirmed=True, current=live) is None
        assert recipes.set_periodic(option, enabled=False, confirmed=False, current=live)
        assert task_rows[0].revoked and task_rows[0].run() == ()
        assert not executed

        # A trace consent must not survive OFF -> ON even when final level matches.
        manual = recipes.request(option, confirmed=True, current=live)
        set_diagnostics_level("normal")
        set_diagnostics_level("trace")
        assert manual.run() == ()
        assert not executed
        manual = recipes.request(option, confirmed=True, current=live)
        inventory[0]["generation"] = (2, 0, "generation", 0)
        assert manual.run() == ()
        assert not executed
        option = StatusRecipeOption(scope, inventory[0]["generation"], False, 0)
        assert recipes.request(option, confirmed=True, current=live).run() == ("fixture-result",)
        assert executed == [(scope, option.generation)]
        assert recipes.set_periodic(option, enabled=True, confirmed=True, current=live)
        now[0] += 3600
        recipes.tick()
        assert task_rows[-1].run() == ("fixture-result",)
        assert executed[-1] == (scope, option.generation)
        pending = recipes.request(option, confirmed=True, current=live)
        manager.registry_generation += 1
        assert pending.run() == ()
        assert not recipes.options()[0].periodic
        option = recipes.options()[0]
        pending = recipes.request(option, confirmed=True, current=live)
        current.clear()
        assert pending.run() == ()
        recipes.close()
        assert recipes.request(option, confirmed=True, current=live) is None
    finally:
        set_diagnostics_level(prior)
