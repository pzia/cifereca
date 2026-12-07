#!/usr/bin/env python3
"""Native GTK/AT-SPI receipt for #1313; synthetic data, no network/LLM.

The client is a different process on the actual accessibility bus. A fixed
GDK scale is not a dynamic multi-monitor or Orca speech receipt.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

TITLE = "Cifereca synthetic accessibility 1313"
STATUS = "status"
DIAGNOSTICS = "diagnostics"


def client(mode):
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    Atspi.init()
    expected = ({
        "Vérifier localement": Atspi.Role.PUSH_BUTTON,
        "Diagnostics": Atspi.Role.PUSH_BUTTON,
    } if mode == STATUS else {
        "Actualiser les diagnostics": Atspi.Role.PUSH_BUTTON,
        "Copier le diagnostic support expurgé": Atspi.Role.PUSH_BUTTON,
        "Vérifier les services configurés et runtimes": Atspi.Role.PUSH_BUTTON,
        "Actualiser les journaux sans synchronisation": Atspi.Role.PUSH_BUTTON,
        "Niveau de gravité": Atspi.Role.COMBO_BOX,
        "Période de la consultation": Atspi.Role.COMBO_BOX,
        "Copier la sélection": Atspi.Role.PUSH_BUTTON,
    })

    def walk(root):
        todo = [root]
        count = 0
        while todo:
            node = todo.pop()
            if node is None:
                continue
            count += 1
            if count > 8000:
                raise RuntimeError("tree_bound")
            yield node
            for i in reversed(range(node.get_child_count())):
                todo.append(node.get_child_at_index(i))

    deadline = monotonic() + 10
    while monotonic() < deadline:
        try:
            root = next((node for node in walk(Atspi.get_desktop(0))
                         if node.get_name() == TITLE), None)
            if root is not None:
                found = set()
                event_names = set()
                for node in walk(root):
                    name, role = node.get_name(), node.get_role()
                    if name in expected and role == expected[name]:
                        found.add(name)
                    if (mode == DIAGNOSTICS and role == Atspi.Role.CHECK_BOX
                            and name and name.startswith("Sélectionner cet événement · ")
                            and "Événement fictif" in name):
                        event_names.add(name)
                if found == set(expected) and (mode == STATUS or len(event_names) >= 2):
                    return 0
        except Exception:
            # Registration and tree updates are asynchronous. Never publish
            # arbitrary labels, bus errors or fixture data.
            pass
        sleep(.1)
    return 1


def parent(scale, desktop):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk
    from diagnostics_page_probe import Context, Host, ImmediateHandle, SelectionBroker, SelectionTasks, walk
    from cifereca_diagnostics_page import DiagnosticsPagePlugin
    from cifereca_status_page import _StatusPage
    from cifereca.plugin_api import StatusCapability, StatusSnapshot
    from cifereca.plugin_api.page_lifecycle import PageViewContext

    Adw.init()
    assert Gdk.Display.get_default() is not None
    app = Gtk.Application(application_id="org.cifereca.synthetic.Accessibility1313")
    assert app.register(None)
    window = Gtk.ApplicationWindow(application=app, title=TITLE)
    window.set_default_size(1100, 760)
    switch = Gtk.Stack()

    def snapshot(identity):
        assert identity == "synthetic-1313"
        return StatusSnapshot(identity, ("core", 1, 0, 0, 0), (
            StatusCapability("storage", "storage.database", None,
                             "file_present", "local", None, "unverified"),
        ), (), False)

    status_host = SimpleNamespace(
        has_route=lambda route: route == "diagnostics",
        navigate=lambda route: switch.set_visible_child_name(route),
    )
    status_tasks = SimpleNamespace(
        submit=lambda work, **_kw: ImmediateHandle(
            work(SimpleNamespace(cancelled=lambda: False))))
    status = _StatusPage(status_host, SimpleNamespace(
        snapshot=snapshot, check_local=snapshot, recipe_options=lambda: ()), status_tasks)
    status._show(PageViewContext("status", "synthetic-1313", None, 1, "show", lambda _: True))
    broker = SelectionBroker()
    broker.bulk = True
    host = Host()
    host.window = window
    plugin = DiagnosticsPagePlugin().activate(Context(broker, SelectionTasks()))
    diag = plugin._build(host)
    switch.add_titled(status.root, STATUS, "Status")
    switch.add_titled(diag, DIAGNOSTICS, "Diagnostics")
    bar = Gtk.StackSwitcher(stack=switch)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.append(bar)
    switch.set_vexpand(True)
    box.append(switch)
    window.set_child(box)

    def spin_until(condition, seconds=15):
        end = monotonic() + seconds
        while monotonic() < end:
            while GLib.MainContext.default().iteration(False):
                pass
            if condition():
                return
            sleep(.01)
        raise AssertionError("native_condition_timeout")

    def verify(mode):
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                  "--client", mode],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            spin_until(lambda: child.poll() is not None)
            if child.returncode != 0:
                print(f"OBSERVABILITY_ATSPI: FAIL mode={mode} scale={scale}", flush=True)
                raise AssertionError("external_atspi_contract")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

    try:
        switch.set_visible_child_name(STATUS)
        window.present()
        spin_until(lambda: status.root.get_mapped() and status.check.get_sensitive())
        if not desktop:
            assert window.get_scale_factor() == scale, "actual_gtk_scale"
            verify(STATUS)
        switch.set_visible_child_name(DIAGNOSTICS)
        spin_until(diag.get_mapped)
        refresh = next(w for w in walk(diag) if isinstance(w, Gtk.Button)
                       and w.get_tooltip_text() == "Actualiser les journaux sans synchronisation")
        spin_until(refresh.get_mapped)
        refresh.emit("clicked")
        spin_until(lambda: len([w for w in walk(diag) if isinstance(w, Gtk.CheckButton)
                                and w.get_tooltip_text() == "Sélectionner cet événement pour copie expurgée"]) >= 2)
        assert broker.checks == 0
        if not desktop:
            assert window.get_scale_factor() == scale
            verify(DIAGNOSTICS)
            print(f"OBSERVABILITY_ATSPI: PASS scale={scale} status=1 diagnostics=1")
            return
        # Human desktop recipe, never a PASS oracle. Observe actual monitor
        # and GTK scale changes without recording output names or positions.
        display = Gdk.Display.get_default()
        previous = None
        def monitor_receipt():
            nonlocal previous
            surface = window.get_surface()
            monitor = display.get_monitor_at_surface(surface) if surface is not None else None
            if monitor is not None:
                monitors = display.get_monitors()
                count = monitors.get_n_items()
                index = next((i for i in range(count) if monitors.get_item(i) == monitor), -1)
                state = (index, window.get_scale_factor(), count)
                if state != previous:
                    previous = state
                    print(f"OBSERVABILITY_DESKTOP: outputs={count} index={index} scale={state[1]}", flush=True)
            return True
        loop = GLib.MainLoop()
        window.connect("close-request", lambda *_: (loop.quit(), True)[1])
        timer = GLib.timeout_add(250, monitor_receipt)
        try:
            loop.run()
        finally:
            GLib.source_remove(timer)
    finally:
        status._dispose()
        plugin.deactivate()
        window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, choices=(1, 2), default=1)
    parser.add_argument("--client", choices=(STATUS, DIAGNOSTICS))
    parser.add_argument("--desktop", action="store_true")
    args = parser.parse_args()
    if args.client:
        return client(args.client)
    parent(args.scale, args.desktop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
