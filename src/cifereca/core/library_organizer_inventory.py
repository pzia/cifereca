"""#8665: one SQL projection over the canonical, already bounded inventory.

No file, network, mutation, consent or new grouping authority. Local naming
exceptions are supplied by the existing exact SQL predicate, not inferred
from a provider label here.
"""
from collections import Counter

from ..plugin_api.library_organizer import OrganizerInventorySummary

VIEWS = frozenset(("all", "candidates", "rename", "keeper", "blocked"))


def project_organizer_inventory(inventory, *, view, local_rename, max_copies,
                                cancelled=lambda: False):
    if type(view) is not str or view not in VIEWS or cancelled():
        return None
    if inventory.status not in ("reviewed", "partial"):
        return OrganizerInventorySummary(inventory.status, None, None, view=view), ()
    reasons, placements, states = Counter(), Counter(), Counter()
    groups = []
    rename = keeper = local = blocked = budget = 0
    for group in inventory.groups:
        if cancelled():
            return None
        reasons[group.reason] += 1
        placements[group.reason] += len(group.placements)
        states.update(row.state for row in group.placements)
        category = "blocked"
        if group.status == "unique":
            category = "rename"
        elif group.status == "candidate_review":
            if len(group.placements) <= max_copies:
                category = "keeper"
            else:
                budget += 1
        elif (group.reason == "legacy_source_scope_unbound"
              and len(group.placements) == 1 and group.placements[0].catalogued
              and local_rename(group) is True):
            category = "rename"
            local += 1
        if category == "rename":
            rename += 1
        elif category == "keeper":
            keeper += 1
        else:
            blocked += 1
        if view == "all" or view == category or (
                view == "candidates" and category != "blocked"):
            groups.append(group)
    if cancelled():
        return None
    if (sum(placements.values()) != inventory.placement_count
            or sum(states.values()) != inventory.placement_count
            or rename + keeper + blocked != len(inventory.groups)):
        return None
    return OrganizerInventorySummary(
        inventory.status, inventory.placement_count, len(inventory.groups),
        reasons=tuple((reason, count, placements[reason])
                      for reason, count in sorted(reasons.items())),
        states=tuple(sorted(states.items())), rename_candidates=rename,
        keeper_candidates=keeper, local_rename_candidates=local,
        blocked_groups=blocked, copy_budget_groups=budget,
        view=view, view_count=len(groups),
    ), tuple(groups)
