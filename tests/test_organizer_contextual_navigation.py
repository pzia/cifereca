"""#8665: contextual navigation is a mounted, read-only focus operation."""
from threading import Thread
from types import SimpleNamespace as NS

import pytest

from cifereca.gui.guided_maintenance_host import GuidedMaintenanceHostLease
from cifereca.gui.maintenance_sections import MountedMaintenanceNavigation
from cifereca.plugin_api.library_organizer import OrganizerInventorySummary
from cifereca.plugin_api.organizer_presentation import (
    organizer_integrity_relevant, organizer_summary_lines,
)

from cifereca.plugin_api.guided_maintenance import LOCAL_FILE_INTEGRITY_REVIEW

CAP = "maintenance.audit.integrity"
DEST = LOCAL_FILE_INTEGRITY_REVIEW


class Widget:
    def __init__(self, parent=None, root=None):
        self.parent, self.root = parent, root
        self.mapped = self.sensitive = self.focusable = True
        self.focuses = 0

    def get_parent(self): return self.parent
    def get_root(self): return self.root
    def get_mapped(self): return self.mapped
    def is_sensitive(self): return self.sensitive
    def get_focusable(self): return self.focusable

    def grab_focus(self):
        self.focuses += 1
        return True

    def activate(self):
        pytest.fail("Navigation must never activate a tool")


def rig():
    root = object()
    page = Widget(root=root)
    button = Widget(parent=Widget(parent=page, root=root), root=root)
    navigation = MountedMaintenanceNavigation(page)
    live = [True]
    resolved = NS(capabilities=(CAP,))
    info = NS(danger_level="read-only", supports_dry_run=True)
    return page, button, navigation, live, resolved, info


def test_only_completed_unique_read_only_mount_can_receive_focus():
    page, button, nav, live, resolved, info = rig()
    assert not nav.available(DEST) and not nav.focus(DEST)  # absent/failed mount
    nav.register(resolved, NS(danger_level="destructive", supports_dry_run=True),
                 button, lambda: True)
    nav.register(resolved, NS(danger_level="read-only", supports_dry_run=False),
                 button, lambda: True)
    assert not nav.available(DEST) and not nav.focus(DEST)
    nav.register(resolved, info, button, lambda: live[0])
    assert nav.available(DEST) and nav.focus(DEST) and button.focuses == 1
    # Only public semantic destinations, never raw capability/tool IDs.
    assert not nav.available(CAP) and not nav.focus(CAP)
    assert not nav.focus("maintenance.cleanup.duplicates.recover")
    duplicate = Widget(parent=page, root=page.root)
    nav.register(resolved, info, duplicate, lambda: True)
    assert not nav.available(DEST) and not nav.focus(DEST)
    assert button.focuses == 1 and duplicate.focuses == 0


@pytest.mark.parametrize("change", ["registry", "detached", "foreign", "unmapped",
                                    "insensitive", "unfocusable", "page_detached"])
def test_navigation_rechecks_actual_target_on_every_click(change):
    page, button, nav, live, resolved, info = rig()
    nav.register(resolved, info, button, lambda: live[0])
    assert nav.available(DEST)
    if change == "registry":
        live[0] = False
    elif change == "detached":
        button.parent = Widget(root=page.root)
    elif change == "foreign":
        button.root = object()
    elif change == "unmapped":
        button.mapped = False
    elif change == "insensitive":
        button.sensitive = False
    elif change == "unfocusable":
        button.focusable = False
    else:
        page.root = None
    assert not nav.available(DEST) and not nav.focus(DEST)
    assert button.focuses == 0


def test_navigation_cannot_call_gtk_from_worker():
    _, button, nav, live, resolved, info = rig()
    nav.register(resolved, info, button, lambda: live[0])
    result = []
    worker = Thread(target=lambda: result.append((nav.available(DEST), nav.focus(DEST))))
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive() and result == [(False, False)] and button.focuses == 0


def test_guided_source_lease_revokes_navigation_even_if_target_still_mounted():
    _, button, nav, live, resolved, info = rig()
    nav.register(resolved, info, button, lambda: live[0])
    source_live = [True]
    lease = GuidedMaintenanceHostLease("A", lambda: source_live[0],
        lambda *_: pytest.fail("No work from navigation"), navigation=nav)
    assert lease.navigation_available(DEST) and lease.navigate_to(DEST)
    source_live[0] = False
    assert not lease.navigation_available(DEST) and not lease.navigate_to(DEST)
    source_live[0] = True
    lease.dispose()
    assert not lease.navigation_available(DEST) and not lease.navigate_to(DEST)
    assert button.focuses == 1


@pytest.mark.parametrize("states,reasons,expected", [
    ((("missing", 1),), (), True),
    ((("unavailable", 1),), (), True),
    ((), (("catalogue_scope_mismatch", 1, 1),), True),
    ((), (("placement_or_artifact_unverified", 1, 1),), True),
    ((("dedup_cleanup_pending", 1),), (("placement_recovery_required", 1, 1),), False),
    ((), (("legacy_source_scope_unbound", 1, 1),), False),
    ((), (), False),
])
def test_integrity_relevance_does_not_infer_recovery_or_adoption(states, reasons, expected):
    summary = OrganizerInventorySummary("partial", 1, 1, states=states, reasons=reasons)
    assert organizer_integrity_relevant(summary) is expected
    assert not organizer_integrity_relevant(
        OrganizerInventorySummary("unavailable", None, None, states=states, reasons=reasons))
    lines = "\n".join(organizer_summary_lines(summary, {}))
    if states == (("dedup_cleanup_pending", 1),):
        assert "ne prouve pas un tombstone canonique" in lines
    if reasons == (("legacy_source_scope_unbound", 1, 1),):
        assert "aucun parcours de résolution établi" in lines
