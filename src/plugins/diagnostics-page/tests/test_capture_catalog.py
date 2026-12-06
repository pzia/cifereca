"""Catalogue snapshots cannot survive a capture-tab ABA transition."""
from types import SimpleNamespace as NS

from diagnostics_capture_catalog import ManualCaptureCatalog


def test_catalog_tab_leave_revokes_snapshot_and_pending_read():
    state = {"tab": "capture", "text": "old archive", "sensitive": False}
    cancelled = []
    controller = object.__new__(ManualCaptureCatalog)
    old = NS(cancel=lambda: cancelled.append(True))
    controller.handle = old
    controller.current = lambda: state["tab"] == "capture"
    controller.refresh = NS(set_sensitive=lambda value: state.update(sensitive=value))
    controller.results = NS(set_text=lambda value: state.update(text=value))
    stack = NS(get_visible_child_name=lambda: state["tab"])

    controller.section_changed(stack, None)
    assert controller.handle is old
    assert state["text"] == "old archive"
    state["tab"] = "journals"
    controller.section_changed(stack, None)
    assert controller.handle is None
    assert cancelled == [True]
    assert state["text"] == ""
    assert state["sensitive"] is True

    state["tab"] = "capture"
    controller.section_changed(stack, None)
    # A new read is pending; a late completion must not overwrite it.
    new = object()
    controller.handle = new
    state["text"] = "new read pending"
    assert controller._finish(old) is False
    assert controller.handle is new
    assert state["text"] == "new read pending"
    assert cancelled == [True]


def test_catalog_tab_leave_clears_completed_snapshot():
    controller = object.__new__(ManualCaptureCatalog)
    state = {"text": "completed archive"}
    controller.handle = None
    controller.refresh = NS(set_sensitive=lambda _value: None)
    controller.results = NS(set_text=lambda value: state.update(text=value))
    controller.section_changed(NS(get_visible_child_name=lambda: "journals"), None)
    assert state["text"] == ""
