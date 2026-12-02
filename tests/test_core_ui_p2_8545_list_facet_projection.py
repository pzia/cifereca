"""List projection skips invisible detail fields without changing row actions."""
from types import SimpleNamespace

import pytest

from cifereca.gui import book_facets
from cifereca.gui.list_facet_controller import attach_row_facets


VISIBLE = {'author', 'format', 'language', 'collection', 'source'}


@pytest.mark.parametrize('row', [
    {},
    {'author': ' A ', 'provider_id': 'local', 'local': True,
     'media_format': 'epub', 'metadata': {'language': 'fre'}},
    {'author': 'fallback', 'providers': ['a', 'b', 'a'], 'formats': ['PDF', 'epub'],
     'metadata': {'epub_metadata': {'authors': [' A ', 'A', 'B', 'C'],
                                   'identifiers': [{'scheme': 'ISBN', 'value': '123'}]},
                  'subjects': ['S1', 'S2'], 'series': 'Series', 'publisher': 'Publisher',
                  'collection': ['A', 'Collection'], 'languages': ['fre', 'fr', 'en_GB']}},
    {'provider_id': 'a', 'metadata': {'languages': [], 'language': 'eng',
                                    'collection': ('X', None), 'subjects': 'S'}},
    {'provider_id': 'b', 'metadata': {'language': 123, 'epub_metadata': {'authors': []}},
     'author': ('C', 'D'), 'medium': 'physical'},
])
def test_list_projection_is_ordered_subset_of_details(row):
    label = lambda value: value.upper()
    detail = book_facets.facets_for_book(row, label)
    listed = book_facets.list_facets_for_book(row, label)
    assert listed == [facet for facet in detail if facet.field in VISIBLE]
    assert any(facet.field == 'support' for facet in detail)


def test_list_does_not_construct_hidden_facets(monkeypatch):
    row = {'author': 'A', 'isbn': '123', 'media_format': 'pdf',
           'metadata': {'subjects': ['One', 'Two'], 'series': 'Series', 'publisher': 'Pub'}}
    actual = book_facets.BookFacet
    built = []

    def record(field, label, value):
        built.append(field)
        return actual(field, label, value)

    monkeypatch.setattr(book_facets, 'BookFacet', record)
    book_facets.list_facets_for_book(row)
    assert built == ['author', 'format']
    built.clear()
    book_facets.facets_for_book(row)
    assert built == ['author', 'series', 'subject', 'subject', 'publisher', 'isbn', 'support', 'format']


def test_list_reprojects_changed_metadata_and_binds_fresh_control():
    calls = []
    label = {'a': 'Old label'}
    window = SimpleNamespace(service=SimpleNamespace(provider_display_name=label.__getitem__),
                             _search_facet=lambda *args: calls.append(args))
    obj = {'author': 'Alice', 'provider_id': 'a'}
    row = SimpleNamespace(key='one')
    first, second = object(), object()
    kwargs = dict(facets_for_book=book_facets.list_facets_for_book,
                  project_list_facets=book_facets.project_list_facets)
    attach_row_facets(window, [row], {'one': obj}, first, **kwargs)
    old_action = row.tags[0][1]
    obj['author'] = 'Bob'
    label['a'] = 'New label'
    attach_row_facets(window, [row], {'one': obj}, second, **kwargs)
    assert [facet.label for facet, _ in row.tags] == ['Bob', 'New label']
    old_action(None)
    row.tags[0][1](None)
    assert calls == [('author', 'Alice', first), ('author', 'Bob', second)]
