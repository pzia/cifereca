"""#8472: real native settings switch and Plugins route, offline XTEST.

Run in the existing isolated native Settings subprocess before the performance
baseline. Provider registry and Diagnostics destination are inert fixtures;
the production GTK widgets, Core preference command and Config file are real.
"""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace as NS
import sys


def check_provider_health_settings(width):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw, GLib
    from cifereca.config import Config
    from cifereca.core import provider_health_settings as settings
    from cifereca.core.provider_health_projection import PassiveHealth, Scope, Observation, Outcome
    from cifereca.gui.settings_provider_health import build_provider_health_settings
    from cifereca.gui.settings_lifetime import SettingsPageLifetime
    from cifereca.gui.plugin_manager_page import PluginManagerPage
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                           / "environnements/openai-chat-debian"))
    from x11_input import X11Input

    Adw.init()
    context = GLib.MainContext.default()

    def until(predicate):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            sleep(0.01)
        raise AssertionError("provider health GTK state timeout")

    with TemporaryDirectory() as root:
        path = Path(root)
        original_lock = settings.acquisition_lock_file
        settings.acquisition_lock_file = lambda: path / "settings.lock"
        config = Config(path / "config.json")
        health = PassiveHealth()
        service = NS(config=config, _provider_health=health)
        window = Gtk.Window(default_width=min(width - 80, 900), default_height=650)
        stack = Gtk.Stack()
        window.set_child(stack)
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        stack.add_named(section, "settings")
        stack.add_named(Gtk.Label(label="Diagnostics (destination témoin)"), "diagnostics")
        errors, workers, actions = [], [], []
        lifetime = SettingsPageLifetime()

        def submit(label, work, done, failed, **_kwargs):
            actions.append(label)
            def run():
                try:
                    value = work()
                except Exception as error:
                    GLib.idle_add(lambda exc=error: (failed(exc), False)[1])
                else:
                    GLib.idle_add(lambda result=value: (done(result), False)[1])
            thread = Thread(target=run)
            workers.append(thread)
            thread.start()

        def navigate(route):
            if route == "plugins":
                plugins.refresh()
            stack.set_visible_child_name(route)

        host = NS(service=service, runner=NS(submit=submit),
                  _pages={"diagnostics": object()}, navigate=navigate,
                  show_error=errors.append, toast=lambda *_: None)
        manager = NS(statuses=lambda: [], package_inventory=lambda **_: [],
                     hold_descriptive_lifecycle=nullcontext)
        device = None
        try:
            switch = build_provider_health_settings(
                host, section=section, page_lifetime=lifetime, Gtk=Gtk, Adw=Adw,
            )
            plugins = PluginManagerPage(host, manager)
            stack.add_named(plugins, "plugins")
            stack.set_visible_child_name("settings")
            window.present()
            device = X11Input()
            until(lambda: switch.get_mapped() and switch.get_width() > 0)
            assert not switch.get_active() and not actions and not config.path.exists()

            def health_link():
                node = plugins.outer.get_first_child()
                while node is not None:
                    if node.get_name() == "provider-health-diagnostics":
                        return node
                    node = node.get_next_sibling()
                return None

            assert health_link() is None
            device.click_widget(switch)
            until(lambda: switch.get_active() and switch.get_sensitive()
                  and health.lease() is not None)
            assert Config(config.path).get(settings.KEY) is True
            lease = health.lease()
            scope = Scope("fixture", "", "", "", "search")
            row = Observation(Outcome.SUCCESS, "1", "now", "ref")
            assert health.observe(scope, row, lease=lease)

            navigate("plugins")
            until(lambda: health_link() is not None and health_link().get_mapped()
                  and health_link().get_width() > 0)
            device.click_widget(health_link())
            until(lambda: stack.get_visible_child_name() == "diagnostics")

            navigate("settings")
            until(lambda: switch.get_mapped() and switch.get_active())
            device.click_widget(switch)
            until(lambda: not switch.get_active() and switch.get_sensitive()
                  and health.lease() is None)
            assert Config(config.path).get(settings.KEY) is False
            assert not health.inventory()
            assert not health.observe(scope, row, lease=lease)
            navigate("plugins")
            assert health_link() is None
            assert len(actions) == 2 and not errors
        finally:
            lifetime.dispose()
            for worker in workers:
                worker.join(4)
                assert not worker.is_alive()
            health.close()
            window.destroy()
            if device is not None:
                device.close()
            settings.acquisition_lock_file = original_lock
