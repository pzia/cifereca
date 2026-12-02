"""GTK-independent projection of row facet tags (#1129)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True, eq=False)
class _FacetNavigation:
    """A descriptive navigation action, not an acquisition capability."""

    window: object
    controls: object
    field: str
    value: str

    def __call__(self, _button):
        return self.window._search_facet(self.field, self.value, self.controls)


def same_row_facets(old, new):
    """Compare rendered tags and their live navigation targets.

    Only our own immutable navigation command has structural equivalence.
    Other callbacks must retain their exact identity, never just equality.
    None and [] are distinct: None selects the legacy rendering path.
    """
    previous, incoming = getattr(old, "tags", None), getattr(new, "tags", None)
    if previous is None or incoming is None:
        return previous is incoming
    if len(previous) != len(incoming):
        return False
    for (old_facet, old_action), (new_facet, new_action) in zip(previous, incoming):
        if old_facet != new_facet:
            return False
        if old_action is new_action:
            continue
        if (type(old_action) is not _FacetNavigation
                or type(new_action) is not _FacetNavigation
                or old_action.window is not new_action.window
                or old_action.controls is not new_action.controls
                or old_action.field != new_action.field
                or old_action.value != new_action.value):
            return False
    return True


def attach_row_facets(window, rows, objects, controls, *, facets_for_book, project_list_facets):
    allowed = {'author': 0, 'format': 1, 'language': 2, 'collection': 3, 'source': 4}
    for row in rows:
        facets=[
            facet for facet in facets_for_book(
                objects.get(row.key,{}),
                window.service.provider_display_name,
            )
            if facet.field in allowed
        ]
        facets.sort(key=lambda facet:(allowed[facet.field], facet.label.casefold()))
        facets=project_list_facets(facets)
        row.tags=[
            (
                facet,
                None if facet.field=='_overflow' else
                _FacetNavigation(window, controls, facet.field, facet.value),
            )
            for facet in facets
        ]
        row.author_actions=[];row.source_action=None;row.facet_actions=[]

