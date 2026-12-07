#!/usr/bin/env python3
"""Native GTK/AT-SPI receipt for #1313; synthetic data, no network/LLM.

The client is a different process on the actual accessibility bus. A fixed
GDK scale is not a dynamic multi-monitor or Orca speech receipt.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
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
    from gi.repository import Atspi, GLib
    Atspi.init()
    # Bound individual synchronous D-Bus calls as well as the entire client.
    Atspi.set_timeout(1000, 1000)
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

    deadline = monotonic() + 10
    keys = tuple(expected)
    target_mask = (1 << len(keys)) - 1
    root_seen = False
    name_mask = role_mask = 0
    event_names = set()
    journal_tab_seen = journal_panel_seen = False
    node_count = bus_errors = 0
    filter_focus_mask = 0
    focus_sources = deque(maxlen=16)
    filter_values = {
        "Niveau de gravité": "Valeur sélectionnée : Tous niveaux",
        "Période de la consultation": "Valeur sélectionnée : 24 heures",
    }
    filter_names = set(filter_values)
    filter_value_mask = 0

    def observe_filter(node, name):
        nonlocal filter_value_mask
        if name in filter_values and node.get_description() == filter_values[name]:
            filter_value_mask |= 1 << keys.index(name)
    listener = None

    def on_focus(event, _data):
        if event.detail1 and event.source is not None:
            focus_sources.append(event.source)

    if mode == DIAGNOSTICS:
        listener = Atspi.EventListener.new(on_focus, None)
        if not listener.register("object:state-changed:focused"):
            raise RuntimeError("native_focus_listener")

    def read_focus():
        # GTK DropDown delegates focus to its internal toggle button.
        # The focus event is native; its real accessible parent must be
        # the expected COMBO_BOX. Never accept a similarly named button.
        nonlocal name_mask, role_mask, filter_focus_mask, bus_errors
        context = GLib.MainContext.default()
        while monotonic() < deadline and context.pending():
            context.iteration(False)
        while focus_sources and monotonic() < deadline:
            node = focus_sources.popleft()
            candidates = 0
            try:
                for _ in range(32):
                    if node is None or monotonic() >= deadline:
                        break
                    name = node.get_name()
                    if name in filter_names and node.get_role() == Atspi.Role.COMBO_BOX:
                        candidates |= 1 << keys.index(name)
                        observe_filter(node, name)
                    if name == TITLE:
                        # Accept only controls in the actual synthetic window.
                        name_mask |= candidates
                        role_mask |= candidates
                        filter_focus_mask |= candidates
                        break
                    node = node.get_parent()
            except GLib.Error:
                bus_errors += 1

    def walk(root):
        # GTK 4.14 exposes a GtkStackSwitcher tab's CONTROLS relation
        # as AT-SPI CONTROLLER_FOR, targeting its native TAB_PANEL.
        # Follow the selected Journaux tab as well as ordinary children.
        # Do not let an unavailable sibling restart the entire tree.
        nonlocal journal_tab_seen, journal_panel_seen, node_count, bus_errors
        todo = deque([root])
        panel_todo = deque()
        seen = set()
        while (todo or panel_todo) and monotonic() < deadline:
            if listener is not None:
                read_focus()
            # Give the selected native panel its own bounded BFS, then
            # resume the window tree for the global controls.
            journal_complete = (role_mask & 120) == 120 and len(event_names) >= 2
            queue = panel_todo if panel_todo and (not journal_complete or not todo) else todo
            node = queue.popleft()
            if node is None or node in seen:
                continue
            seen.add(node)
            node_count += 1
            if node_count > 8000:
                raise RuntimeError("tree_bound")
            try:
                name = node.get_name()
                role = (node.get_role() if name in expected or name == "Journaux"
                        or (name and name.startswith("Sélectionner cet événement · "))
                        else None)
            except GLib.Error:
                bus_errors += 1
                continue
            yield node, name, role
            if monotonic() >= deadline:
                return
            if mode == DIAGNOSTICS and name == "Journaux" and role == Atspi.Role.PAGE_TAB:
                journal_tab_seen = True
                try:
                    if node.get_state_set().contains(Atspi.StateType.SELECTED):
                        for relation in node.get_relation_set() or ():
                            if relation.get_relation_type() == Atspi.RelationType.CONTROLLER_FOR:
                                for i in range(relation.get_n_targets()):
                                    target = relation.get_target(i)
                                    # GTK 4.14 maps TAB_PANEL to ATSPI_ROLE_PANEL.
                                    if target is not None and target.get_role() == Atspi.Role.PANEL:
                                        journal_panel_seen = True
                                        panel_todo.append(target)
                except GLib.Error:
                    bus_errors += 1
            try:
                count = node.get_child_count()
            except GLib.Error:
                bus_errors += 1
                continue
            for i in range(count):
                if monotonic() >= deadline:
                    return
                try:
                    queue.append(node.get_child_at_index(i))
                except GLib.Error:
                    bus_errors += 1

    def publish():
        print(json.dumps({
            "root": root_seen,
            "names": name_mask,
            "roles": role_mask,
            "events": min(len(event_names), 2),
            "journal_tab": journal_tab_seen,
            "journal_panel": journal_panel_seen,
            "nodes": min(node_count, 8000),
            "bus_errors": min(bus_errors, 8000),
            "filter_focus": filter_focus_mask,
            "filter_values": filter_value_mask,
        }, sort_keys=True), flush=True)

    while monotonic() < deadline:
        try:
            # Search the actual registered application windows, not the
            # descendants of unrelated applications on the desktop.
            desktop = Atspi.get_desktop(0)
            root = None
            for i in range(desktop.get_child_count()):
                if monotonic() >= deadline:
                    break
                app = desktop.get_child_at_index(i)
                for j in range(app.get_child_count()):
                    if monotonic() >= deadline:
                        break
                    window = app.get_child_at_index(j)
                    if window is not None and window.get_name() == TITLE:
                        root = window
                        break
                if root is not None:
                    break
            if root is not None:
                root_seen = True
                # Keep positive observations within this stable synthetic
                # window across registration retries; no tab changes here.
                for node, name, role in walk(root):
                    if name in expected:
                        bit = 1 << keys.index(name)
                        name_mask |= bit
                        if role == expected[name]:
                            role_mask |= bit
                            if mode == DIAGNOSTICS:
                                observe_filter(node, name)
                    if (mode == DIAGNOSTICS and name
                            and name.startswith("Sélectionner cet événement · ")
                            and "Événement fictif" in name
                            and role == Atspi.Role.CHECK_BOX):
                        event_names.add(name)
                    if role_mask == target_mask and (mode == STATUS or (
                            len(event_names) >= 2 and filter_value_mask == 48)):
                        publish()
                        return 0
        except GLib.Error:
            # Registration is asynchronous. Keep only closed counters.
            bus_errors += 1
        except RuntimeError:
            break
        if listener is not None:
            read_focus()
            if role_mask == target_mask and len(event_names) >= 2 and filter_value_mask == 48:
                publish()
                return 0
        sleep(.1)
    publish()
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
    # This gate tests distinct accessible names, not journal volume. Keep
    # two error and two critical rows plus the existing warning fixtures.
    # The independent 50/10000-event replay guards remain untouched.
    if not desktop:
        broker.error_count = 2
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
            # Synchronous AT-SPI requests are served by this GTK loop.
            # Do not impose an extra 10ms latency on every D-Bus round trip.
            sleep(.001)
        raise AssertionError("native_condition_timeout")

    def verify(mode, focus_targets=()):
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                  "--client", mode],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True)
        focus_timer = None
        focus_index = 0

        def next_focus():
            nonlocal focus_index
            target = focus_targets[focus_index % len(focus_targets)]
            focus_index += 1
            if target.get_mapped() and target.get_sensitive():
                target.grab_focus()
            return True

        # Exercise the actual focus path repeatedly so registration races
        # cannot hide either filter. No popup, query or selection is changed.
        if focus_targets:
            focus_timer = GLib.timeout_add(450, next_focus)
        try:
            try:
                spin_until(lambda: child.poll() is not None)
            except AssertionError:
                print(f"OBSERVABILITY_ATSPI: TIMEOUT mode={mode} scale={scale}", flush=True)
                raise
            stdout, _ = child.communicate()
            # Only a fixed-shape numeric/boolean receipt may reach the log.
            try:
                receipt = json.loads(stdout)
            except (ValueError, TypeError):
                receipt = None
            max_mask = 3 if mode == STATUS else 127
            valid = (
                type(receipt) is dict and set(receipt) == {
                    "root", "names", "roles", "events", "journal_tab",
                    "journal_panel", "nodes", "bus_errors", "filter_focus", "filter_values",
                }
                and all(type(receipt[k]) is bool for k in ("root", "journal_tab", "journal_panel"))
                and all(type(receipt[k]) is int and 0 <= receipt[k] <= max_mask
                        for k in ("names", "roles"))
                and type(receipt["events"]) is int and 0 <= receipt["events"] <= 2
                and type(receipt["filter_focus"]) is int
                and receipt["filter_focus"] in (0, 16, 32, 48)
                and type(receipt["filter_values"]) is int
                and receipt["filter_values"] in (0, 16, 32, 48)
                and all(type(receipt[k]) is int and 0 <= receipt[k] <= 8000
                        for k in ("nodes", "bus_errors"))
            )
            if valid:
                print(f"OBSERVABILITY_ATSPI: mode={mode} scale={scale} "
                      + json.dumps(receipt, sort_keys=True), flush=True)
            if (not valid or child.returncode != 0 or not receipt["root"]
                    or receipt["names"] != max_mask or receipt["roles"] != max_mask
                    or (mode == DIAGNOSTICS and (
                        receipt["events"] != 2 or receipt["filter_values"] != 48))):
                print(f"OBSERVABILITY_ATSPI: FAIL mode={mode} scale={scale}", flush=True)
                raise AssertionError("external_atspi_contract")
        finally:
            if focus_timer is not None:
                GLib.source_remove(focus_timer)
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
        sections = next(w for w in walk(diag) if isinstance(w, Gtk.Stack)
                        and w.get_name() == "diagnostics-sections")
        # Make the actual tab transition after mapping, and wait for the
        # real journals panel; no duplicate proxy widgets or synthetic labels.
        sections.set_visible_child_name("system")
        spin_until(lambda: sections.get_visible_child().get_mapped())
        sections.set_visible_child_name("journals")
        spin_until(lambda: sections.get_visible_child_name() == "journals"
                   and sections.get_visible_child().get_mapped()
                   and not sections.get_transition_running())
        refresh = next(w for w in walk(diag) if isinstance(w, Gtk.Button)
                       and w.get_tooltip_text() == "Actualiser les journaux sans synchronisation")
        spin_until(refresh.get_mapped)
        refresh.emit("clicked")
        spin_until(lambda: len([w for w in walk(diag) if isinstance(w, Gtk.CheckButton)
                                and w.get_mapped()
                                and w.get_tooltip_text() == "Sélectionner cet événement pour copie expurgée"]) >= 2)
        assert broker.checks == 0
        if not desktop:
            assert window.get_scale_factor() == scale
            filters = tuple(next(w for w in walk(diag) if isinstance(w, Gtk.DropDown)
                                 and w.get_tooltip_text() == label)
                            for label in ("Niveau de gravité", "Période de la consultation"))
            spin_until(lambda: all(w.get_mapped() and w.get_sensitive() for w in filters))
            verify(DIAGNOSTICS, filters)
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
