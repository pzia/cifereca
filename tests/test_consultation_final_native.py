"""#4325: strict named-group refresh and paired native GTK Library timing.

The timing probe measures a warm cached route through the real render
controller and native MasterDetailPage, not provider or disk latency.
Synthetic equal-sized snapshots have no covers or facet callbacks.
"""
from types import SimpleNamespace as NS

import pytest

from cifereca.core.consultation_scope import ConsultationGroup
from cifereca.gui.consultation_document_groups import documentary_cards
from tests.test_consultation_final_receipt import (
    COORDINATES, OWNERS, _assert_complete_card, _publish_possession, _seed,
)
from tests.test_core_library_placement_identity_scope import _service
from tests.test_core_ui_1132_opening_sync_close_gate import _method
from tests.test_core_ui_identity_async_recent import _harness


@pytest.mark.parametrize("members", [OWNERS, ("bob",)])
def test_named_group_refresh_after_opening_sync(tmp_path, members):
    service = _service(tmp_path)
    try:
        _seed(service, tmp_path, complete=False)
        host = _harness()
        host._library_all_profiles = True
        host._library_consultation_group = "g"
        host._library_scope_generation = 2
        host.config = NS(consultation_groups=lambda: {
            "g": ConsultationGroup("Groupe", frozenset(members)),
        })
        host.service.current_identity = NS(identity_id="alice")
        host.service.identities = [NS(identity_id=owner) for owner in OWNERS]
        host.service.library_entries_all_profiles = service.library_entries_all_profiles
        host.service.last_loans = []
        host._render_dashboard = lambda: None
        host._populate_loans = lambda _: None
        host._activity_result = lambda *a, **kw: None
        calls = []

        def opening_sync(**_kwargs):
            calls.append("commit")
            _publish_possession(service, tmp_path, *COORDINATES[-1])
            return {
                "identities": [{"status": "success", "new_acquisitions": 1}],
                "catalog_mirror": {"status": "inventory_only"},
            }

        host.service.opening_sync = opening_sync
        host.refresh_library()
        old = host.runner.requests[-1]
        old_rows = old.work()
        assert {row["identity_id"] for row in old_rows} == set(members)
        assert sum(len(row["possessions"]) for row in old_rows) == (
            3 if len(members) == 2 else 1
        )
        start, _ = _method()
        start(host)
        opening = host.runner.requests[-1]
        opening.ok(opening.work(lambda _: None))
        old.ok(old_rows)
        assert host.library_shown == []
        fresh = host.runner.requests[-1]
        assert fresh is not old and fresh is not opening
        fresh.ok(fresh.work())
        assert len(host.library_shown) == 1
        rows = host.library_shown[0]
        assert {row["identity_id"] for row in rows} == set(members)
        if len(members) == 2:
            _assert_complete_card(rows)
        else:
            card, = documentary_cards(rows)
            row, = card
            assert len(row["possessions"]) == 2
            assert all(p["identity_id"] == "bob" for p in row["possessions"])
            assert {p["provider_id"] for p in row["possessions"]} == {
                provider for _, provider in COORDINATES
            }
        assert host._library_consultation_group == "g"
        assert host._library_all_profiles is True
        assert host._library_scope_generation == 2
        assert host.service.current_identity.identity_id == "alice"
        assert not host._library_refresh_pending
        assert calls == ["commit"]
    finally:
        service.close()


def native_timing():
    import gc
    import json
    import math
    from statistics import median
    from time import perf_counter, process_time, sleep

    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk
    from cifereca.gui.library_refresh import _library_scope
    from cifereca.gui.library_render_controller import render_library
    from cifereca.gui.library_rows import project_library_rows
    from cifereca.gui.library_global_projection import global_library_display_rows
    from cifereca.gui.master_detail import BookListItem, MasterDetailPage
    from cifereca.gui.route_display_controller import show_route

    assert Gtk.init_check() and Gdk.Display.get_default() is not None
    Adw.init()
    count = 240
    repeats = 40
    warmup = 4
    modes = ("profile", "ensemble", "group")
    baseline = [
        {"key": f"book-{i}", "title": f"Livre {i:04d}", "author": "Auteur",
         "identity_id": "alice", "local": True, "state": "local",
         "provider_id": "local", "metadata": {}}
        for i in range(count)
    ]
    wrappers = [
        {"identity_id": owner, "entry": dict(row, identity_id=owner)}
        for i, row in enumerate(baseline)
        for owner in [OWNERS[i % 2]]
    ]
    aggregate = global_library_display_rows(wrappers, viewing_identity_id="alice")
    assert len(aggregate) == count
    assert len(documentary_cards(aggregate)) == count
    snapshots = {"profile": baseline, "ensemble": aggregate, "group": aggregate}
    frame_ms = {mode: [] for mode in modes}
    render_ms = {mode: [] for mode in modes}
    reads = []
    samples = []
    gc_totals = [0, 0.0]
    gc_started = None

    def observe_gc(phase, _info):
        nonlocal gc_started
        if phase == "start":
            gc_started = perf_counter()
        elif phase == "stop" and gc_started is not None:
            gc_totals[0] += 1
            gc_totals[1] += (perf_counter() - gc_started) * 1000
            gc_started = None

    window = Gtk.Window()
    window.set_default_size(1366, 768)
    window.covers = None
    window.service = NS(
        current_identity=NS(identity_id="alice"),
        identities=[NS(identity_id=owner) for owner in OWNERS],
        provider_display_name=lambda provider: provider,
    )
    window.config = NS(consultation_groups=lambda: {
        "g": ConsultationGroup("Groupe", frozenset(OWNERS)),
    })
    window._identity_context_generation = 1
    window._library_scope_generation = 1
    window._pages = {"library": NS(title="Bibliothèque"), "dashboard": NS(title="Accueil")}
    window._plugin_page_widgets = {}
    window.header_subtitle = Gtk.Label()
    window._refresh_header_actions = lambda _: None
    window._render_dashboard = lambda: None
    window.refresh_library = lambda *a, **kw: reads.append("library")
    window.library_controls = NS(state=lambda: NS(filter=lambda rows: rows, text="", field="all"))
    window._attach_row_facets = lambda *a: None
    window._library_availability_label = lambda _: "Local"
    window._kobo_backup_status_label = lambda *_: ""
    window._select_pending_library_item = lambda: False
    window._library_selected = lambda _: None
    window.ui_perf = NS(record=lambda *_: None)
    window.view_stack = Gtk.Stack()
    window.view_stack.set_transition_type(Gtk.StackTransitionType.NONE)
    window.library_page = MasterDetailPage(window, "Bibliothèque", "", "Vide", "")
    window.view_stack.add_named(Gtk.Label(label="Accueil"), "dashboard")
    window.view_stack.add_named(window.library_page, "library")
    window.set_child(window.view_stack)

    def render(entries):
        render_library(
            window, entries, perf_counter=perf_counter,
            project_library_rows=project_library_rows, BookListItem=BookListItem,
            fr_date=str,
        )

    window._render_library = render
    context = GLib.MainContext.default()

    def until(predicate):
        deadline = perf_counter() + 2.0
        while not predicate() and perf_counter() < deadline:
            # One iteration per deadline check: an always-ready source cannot hang.
            if not context.iteration(False):
                sleep(0.001)
        assert predicate(), "native GTK frame missing"

    def paint_from(action, expected_widget):
        frames = []
        clock = window.get_frame_clock()
        assert clock is not None
        before_gc = tuple(gc_totals)
        cpu_started = process_time()
        started = perf_counter()

        def after_paint(_clock):
            if expected_widget.get_mapped():
                frames.append((perf_counter() - started) * 1000)

        handler = clock.connect("after-paint", after_paint)
        try:
            action()
            synchronous_ms = (perf_counter() - started) * 1000
            synchronous_cpu_ms = (process_time() - cpu_started) * 1000
            sync_gc = (gc_totals[0] - before_gc[0], gc_totals[1] - before_gc[1])
            until(lambda: bool(frames))
            return synchronous_ms, frames[0], {
                "sync_cpu_ms": round(synchronous_cpu_ms, 3),
                "sync_gc_count": sync_gc[0], "sync_gc_ms": round(sync_gc[1], 3),
                "frame_wait_ms": round(frames[0] - synchronous_ms, 3),
            }
        finally:
            clock.disconnect(handler)

    def select_scope(mode):
        window._library_all_profiles = mode != "profile"
        window._library_consultation_group = "g" if mode == "group" else None
        window._library_scope_generation += 1
        window._library_loaded_scope = _library_scope(window)
        assert window._library_loaded_scope is not None
        window._library_loaded_generation = 1
        window._library_entries_cache = list(snapshots[mode])

    gc.callbacks.append(observe_gc)
    try:
        window.present()
        until(lambda: window.get_mapped() and window.get_frame_clock() is not None)
        for round_index in range(warmup + repeats):
            # Rotate/reverse the order to reduce thermal and frame-phase bias.
            order = modes[round_index % 3:] + modes[:round_index % 3]
            if round_index % 2:
                order = tuple(reversed(order))
            for position, mode in enumerate(order):
                if window.view_stack.get_visible_child_name() != "dashboard":
                    paint_from(lambda: show_route(window, "dashboard", Gtk=Gtk),
                               window.view_stack.get_child_by_name("dashboard"))
                select_scope(mode)
                # Same precondition every sample: clear old native rows while hidden.
                window.library_page.clear_rows()
                elapsed, frame, diagnostics = paint_from(
                    lambda: show_route(window, "library", Gtk=Gtk),
                    window.library_page,
                )
                assert window.library_page.store.get_n_items() == count
                assert window.library_page.listview.get_mapped()
                if round_index >= warmup:
                    render_ms[mode].append(elapsed)
                    frame_ms[mode].append(frame)
                    samples.append({
                        "round": round_index - warmup, "position": position, "mode": mode,
                        "sync_ms": round(elapsed, 3), "frame_ms": round(frame, 3),
                        **diagnostics,
                    })
        assert reads == []
        assert len(samples) == repeats * len(modes)
        assert all(len(frame_ms[mode]) == repeats for mode in modes)

        def stats(values):
            assert all(math.isfinite(v) and v > 0 for v in values)
            return {"n": len(values), "p50_ms": round(median(values), 3),
                    "p95_ms": round(sorted(values)[math.ceil(len(values) * .95)-1], 3)}

        result = {mode: {"route_to_after_paint": stats(frame_ms[mode]),
                         "synchronous_route": stats(render_ms[mode])} for mode in modes}
        print("CONSULTATION_GTK_TIMING: " + json.dumps({
            "schema": "cifereca-consultation-timing/1",
            "rows": count, "viewport": [window.get_width(), window.get_height()],
            "warmup_per_mode": warmup, "cache": "warm", "reads": len(reads),
            "modes": result, "synthetic": True,
        }, sort_keys=True), flush=True)
        # Publish every measured sample, including the slowest; no exclusions,
        # GC forcing/disabling, threshold change, or retry inside the probe.
        print("CONSULTATION_GTK_SAMPLES: " + json.dumps({
            "schema": "cifereca-consultation-samples/1", "samples": samples,
        }, separators=(",", ":"), sort_keys=True), flush=True)
        # Predeclared test-specific budget, not a relaxation of any existing
        # product gate: at most one nominal 60 Hz frame or 25% relative overhead.
        base = result["profile"]["route_to_after_paint"]["p95_ms"]
        limit = max(base + 1000 / 60, base * 1.25)
        for mode in ("ensemble", "group"):
            assert result[mode]["route_to_after_paint"]["p95_ms"] <= limit, (
                f"{mode}: p95 exceeds paired baseline budget {limit:.3f} ms"
            )
    finally:
        gc.callbacks.remove(observe_gc)
        window.destroy()


if __name__ == "__main__":
    native_timing()
