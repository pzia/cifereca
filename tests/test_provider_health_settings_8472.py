from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cifereca.config import Config
from cifereca.core import provider_health_settings as settings
from cifereca.core.provider_health_projection import PassiveHealth, Scope, Observation, Outcome


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "acquisition_lock_file", lambda: tmp_path / "lock")
    config = Config(tmp_path / "config.json")
    return SimpleNamespace(config=config, _provider_health=PassiveHealth())


def change(service, enabled):
    return settings.change_provider_health_setting(
        service, expected=settings.provider_health_state(service), enabled=enabled,
    )


def test_opt_in_persist_and_revoke(service):
    health = service._provider_health
    assert settings.provider_health_state(service)[2:4] == (False, False)
    assert change(service, True) is True
    assert Config(service.config.path).get(settings.KEY) is True
    lease = health.lease()
    scope = Scope("fixture", "", "", "", "search")
    row = Observation(Outcome.SUCCESS, "1", "now", "ref")
    assert health.observe(scope, row, lease=lease)
    assert change(service, False) is False
    assert Config(service.config.path).get(settings.KEY) is False
    assert health.lease() is None
    assert not health.inventory()
    assert not health.observe(scope, row, lease=lease)
    assert change(service, True) is True
    assert not health.observe(scope, row, lease=lease)


def test_save_failure_never_enables_and_revocation_fails_closed(service, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(Config, "save", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            change(service, True)
        assert service._provider_health.lease() is None
        assert service.config.get(settings.KEY) is False
    change(service, True)
    with monkeypatch.context() as m:
        m.setattr(Config, "save", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            change(service, False)
        assert service._provider_health.lease() is None
    assert change(service, False) is False
    assert Config(service.config.path).get(settings.KEY) is False


def test_stale_command_and_draft_cannot_restore_consent(service):
    before = settings.provider_health_state(service)
    change(service, True)
    with pytest.raises(ValueError):
        settings.change_provider_health_setting(service, expected=before, enabled=False)
    change(service, False)
    with pytest.raises(ValueError):
        settings.change_provider_health_setting(service, expected=before, enabled=True)
    stale = {"diagnostics": {"provider_health_enabled": True, "level": "trace"}}
    assert settings.preserve_provider_health_preference(stale, current=service.config) == {
        "diagnostics": {"provider_health_enabled": False, "level": "trace"}
    }


def test_revocation_even_when_recipe_holds_acquisition_lock(service):
    from cifereca.locking import InterProcessLock, LockBusyError
    change(service, True)
    lease = service._provider_health.lease()
    with InterProcessLock(settings.acquisition_lock_file()):
        with pytest.raises(LockBusyError):
            change(service, False)
        assert service._provider_health.lease() is None
        assert settings.provider_health_state(service)[2:4] == (False, True)
    assert change(service, False) is False
    assert Config(service.config.path).get(settings.KEY) is False
    change(service, True)
    assert service._provider_health.lease() != lease


def test_closed_health_rejects_queued_activation(service):
    before = settings.provider_health_state(service)
    service._provider_health.close()
    assert settings.provider_health_state(service) is None
    with pytest.raises(ValueError):
        settings.change_provider_health_setting(service, expected=before, enabled=True)
    assert service._provider_health.lease() is None


def test_real_gtk_switch_drives_core(service):
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("display unavailable")
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw
    from cifereca.gui.settings_lifetime import SettingsPageLifetime
    from cifereca.gui.settings_provider_health import build_provider_health_settings
    Adw.init()
    calls = []
    def submit(label, work, done, failed, **kwargs):
        calls.append(label)
        try:
            result = work()
        except Exception as error:
            failed(error)
        else:
            done(result)
    host = SimpleNamespace(service=service, runner=SimpleNamespace(submit=submit),
                           show_error=Mock())
    section = Gtk.Box()
    lifetime = SettingsPageLifetime()
    switch = build_provider_health_settings(
        host, section=section, page_lifetime=lifetime, Gtk=Gtk, Adw=Adw,
    )
    assert not switch.get_active()
    assert not calls
    switch.set_active(True)
    assert service._provider_health.lease() is not None
    switch.set_active(False)
    assert service._provider_health.lease() is None
    assert len(calls) == 2
    host.show_error.assert_not_called()
    lifetime.dispose()
    switch.set_active(True)
    assert service._provider_health.lease() is None
