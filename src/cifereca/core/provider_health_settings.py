"""Core-owned, explicit global opt-in for passive provider health."""
from copy import deepcopy

from ..config import Config
from ..locking import InterProcessLock
from ..paths import acquisition_lock_file
from .provider_health_projection import PassiveHealth

KEY = "diagnostics.provider_health_enabled"


def preserve_provider_health_preference(data, *, current):
    """Ordinary settings drafts and rollback cannot grant or restore consent."""
    diagnostics = data.get("diagnostics")
    if type(diagnostics) is not dict:
        diagnostics = {}
        data["diagnostics"] = diagnostics
    diagnostics["provider_health_enabled"] = current.get(KEY, False) is True
    return data


def provider_health_state(service):
    config = getattr(service, "config", None)
    health = getattr(service, "_provider_health", None)
    if type(config) is not Config or type(health) is not PassiveHealth:
        return None
    state = health.setting_state()
    if state is None:
        return None
    active, generation = state
    return config, health, active, config.get(KEY, False) is True, generation


def change_provider_health_setting(service, *, expected, enabled):
    """Serialize with normal Settings saves; never start a provider operation.

    Enabling requires successful persistence. Revocation clears leases and
    observations before saving; if saving fails, collection stays off for
    this process and the caller must report the persistence failure.
    """
    if type(enabled) is not bool or expected is None:
        raise ValueError("provider_health_setting_invalid")
    current = provider_health_state(service)
    if current is None or current != expected:
        raise ValueError("provider_health_setting_stale")
    config, health, active, saved, _generation = current
    with health.setting_guard():
        if provider_health_state(service) != expected:
            raise ValueError("provider_health_setting_stale")
        if active is enabled and saved is enabled:
            return enabled
        # A long recipe may own the acquisition lock. Revoke its admission
        # first, without waiting for that lock; saving may need a later retry.
        # An already admitted archival critical section can finish first.
        if not enabled:
            health.set_enabled(False)
        with InterProcessLock(acquisition_lock_file()):
            if service.config is not config or service._provider_health is not health:
                raise ValueError("provider_health_setting_stale")
            draft = deepcopy(config)
            draft.set(KEY, enabled)
            # Retain the last known persisted value on failure, so the
            # discrepancy stays visible and a retry really writes to disk.
            draft.save()
            config.data = draft.data
            if enabled:
                health.set_enabled(True)
            return enabled
