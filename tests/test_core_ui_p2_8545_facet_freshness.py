"""Tag-only changes retire old model occurrences without forcing no-op splices."""
from types import SimpleNamespace as NS

import pytest
from cifereca.gui.book_facets import BookFacet
from cifereca.gui.list_facet_controller import attach_row_facets, same_row_facets
from tests.test_core_p1_3104_master_detail_visual_signature import BookRow, page_with, production_methods


def row(window, controls, tags):
    item = BookRow()
    attach_row_facets(window, [item], {}, controls,
                      facets_for_book=lambda *_: tags,
                      project_list_facets=lambda f: f)
    return item


def owner():
    calls = []
    return NS(service=NS(provider_display_name=str),
              _search_facet=lambda *args: calls.append(args), calls=calls)


@pytest.mark.parametrize('change', ['label', 'value', 'controls', 'owner', 'overflow', 'empty', 'legacy', 'callback'])
def test_facet_only_change_rebinds_and_preserves_unique_selection(change):
    win, controls = owner(), object()
    tags = [BookFacet('author', 'Alice', 'Alice')]
    old = row(win, controls, tags)
    new = row(win, controls, tags)
    if change == 'label':
        new = row(win, controls, [BookFacet('author', 'A.', 'Alice')])
    elif change == 'value':
        new = row(win, controls, [BookFacet('author', 'Alice', 'Alice 2')])
    elif change == 'controls':
        new = row(win, object(), tags)
    elif change == 'owner':
        new = row(owner(), controls, tags)
    elif change == 'overflow':
        old.tags.append((BookFacet('_overflow', '+1', 'A'), None))
        new.tags.append((BookFacet('_overflow', '+1', 'B'), None))
    elif change == 'empty':
        new.tags = []
    elif change == 'legacy':
        new.tags = None
    elif change == 'callback':
        new.tags = [(tags[0], lambda _: None)]
    compare, show = production_methods()
    page, store, selection, *_ = page_with(old)
    assert not compare(old, new)
    show(page, [new])
    assert store.items == [new] and store.splice_count == 1
    assert selection.get_selected_item() is new


def test_same_navigation_and_facets_preserve_append_fast():
    win, controls = owner(), object()
    old = row(win, controls, [BookFacet('author', 'Alice', 'Alice')])
    new = row(win, controls, [BookFacet('author', 'Alice', 'Alice')])
    compare, show = production_methods()
    assert compare(old, new)
    page, store, selection, perf, *_ = page_with(old)
    show(page, [new])
    assert store.items == [old] and store.splice_count == 0
    assert selection.get_selected_item() is old
    tail = BookRow('tail')
    show(page, [new, tail])
    assert store.items == [old, tail] and store.splice_count == 1
    assert perf[-1][0] == 'list.append-fast'
    old.tags[0][1](None)
    assert win.calls == [('author', 'Alice', controls)]


def test_unknown_equal_callable_is_not_authority():
    class Callback:
        def __eq__(self, _): return True
        def __call__(self, _): pass
    old, new = BookRow(), BookRow()
    facet = BookFacet('author', 'Alice', 'Alice')
    old.tags = [(facet, Callback())]
    new.tags = [(facet, Callback())]
    assert not same_row_facets(old, new)
    new.tags = [(facet, old.tags[0][1])]
    assert same_row_facets(old, new)


def test_localized_facet_change_replaces_only_changed_span():
    win, controls = owner(), object()
    old = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(5)]
    new = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(5)]
    for i, (a, b) in enumerate(zip(old, new)):
        a.key = b.key = str(i)
    new[2].tags = row(win, controls, [BookFacet('author', 'Bob', 'Bob')]).tags
    _, show = production_methods()
    page, store, selection, *_ = page_with(old[0])
    store.items[:] = old
    page.window.library_page = page
    selection.set_selected(2)
    show(page, new)
    assert store.items == [old[0], old[1], new[2], old[3], old[4]]
    assert store.splice_count == 1
    assert selection.get_selected_item() is new[2]


@pytest.mark.parametrize('case', ['duplicate', 'cover', 'callback', 'other_view'])
def test_partial_reuse_fails_closed_for_non_descriptive_edges(case):
    win, controls = owner(), object()
    old = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(3)]
    new = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(3)]
    for i, (a, b) in enumerate(zip(old, new)):
        a.key = b.key = str(i)
    new[1].title = 'Changed'
    _, show = production_methods()
    page, store, *_ = page_with(old[0])
    store.items[:] = old
    if case != 'other_view':
        page.window.recent_page = page
    if case == 'duplicate':
        old[-1].key = new[-1].key = old[0].key
    elif case == 'cover':
        for item in (old[0], new[0], old[-1], new[-1]):
            item._cover_document_ref = 'same-proof'
    elif case == 'callback':
        cb = lambda *_: None
        for item in (old[0], new[0], old[-1], new[-1]):
            item.action_callback = cb
    show(page, new)
    assert store.items == new
    assert store.splice_count == 1


def test_localized_change_does_not_splice_stale_snapshot_after_selection_callback():
    win, controls = owner(), object()
    old = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(3)]
    new = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(3)]
    for i, (a, b) in enumerate(zip(old, new)):
        a.key = b.key = str(i)
    new[1].title = 'Changed'
    _, show = production_methods()
    page, store, selection, *_ = page_with(old[0])
    store.items[:] = old
    page.window.library_page = page
    def reentrant():
        if selection.get_selected_item() is None:
            store.items[:] = [BookRow(str(i), title='Other snapshot') for i in range(3)]
    selection.changed = reentrant
    show(page, new)
    assert store.items == new
    assert selection.get_selected_item() is new[0]


def test_recent_partial_reuse_requires_original_source_occurrence():
    win, controls = owner(), object()
    old = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(3)]
    new = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')]) for _ in range(3)]
    for i, (a, b) in enumerate(zip(old, new)):
        a.key = b.key = str(i)
        a._recent_source_item = {'id': i}
        b._recent_source_item = {'id': i}
    new[1].title = 'Changed'
    _, show = production_methods()
    page, store, *_ = page_with(old[0])
    store.items[:] = old
    page.window.recent_page = page
    show(page, new)
    assert store.items == new


@pytest.mark.parametrize("view", ["library_page", "recent_page"])
@pytest.mark.parametrize("count", [1, 3])
def test_unselected_nonempty_local_view_can_shrink_to_empty(view, count):
    win, controls = owner(), object()
    old = [row(win, controls, [BookFacet('author', 'Alice', 'Alice')])
           for _ in range(count)]
    for i, item in enumerate(old):
        item.key = str(i)
    _, show = production_methods()
    page, store, selection, perf, states, counts = page_with(old[0])
    store.items[:] = old
    setattr(page.window, view, page)
    selection.set_selected(0xFFFFFFFF)
    show(page, [], total_count=count)
    assert store.items == [] and store.splice_count == 1
    assert selection.get_selected_item() is None
    assert states == ['empty'] and counts == [count]
    assert perf[-1][0] == 'list.replace'
