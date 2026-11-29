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
    return config, health, health.lease() is not None, config.get(KEY, False) is True


def change_provider_health_setting(service, *, expected, enabled):
    """Serialize with normal Settings saves; never start a provider operation.

    Enabling requires successful persistence. Revocation clears leases and
    observations before saving; if saving fails, collection stays off for
    this process and the caller must report the persistence failure.
    """
    if type(enabled) is not bool or expected is None:
        raise ValueError("provider_health_setting_invalid")
    with InterProcessLock(acquisition_lock_file()):
        current = provider_health_state(service)
        if current is None or current != expected:
            raise ValueError("provider_health_setting_stale")
        config, health, active, saved = current
        if active is enabled and saved is enabled:
            return enabled
        if not enabled:
            health.set_enabled(False)
        draft = deepcopy(config)
        draft.set(KEY, enabled)
        # Keep the last known persisted preference on failure so a revoked
        # but unpersisted state is visible and a retry really writes to disk.
        draft.save()
        config.data = draft.data
        if enabled:
            health.set_enabled(True)
        return enabled
