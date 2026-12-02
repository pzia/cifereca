"""Avoid unused descriptive projections without caching classification or rows."""
from copy import deepcopy

import pytest
from cifereca.core import document_filter, search
from cifereca.document_classification import DocumentClassification


@pytest.mark.parametrize('query,expected', [('', ['a', 'b']), ('Alpha', ['a'])])
def test_ordinary_unconstrained_rows_skip_second_projection(monkeypatch, query, expected):
    rows = [dict(key='a', title='Alpha', local=True, metadata={'language': 'fr'}),
            dict(key='b', title='Beta', medium='physical', metadata={'language': 'fr'})]
    before = deepcopy(rows)
    original = search.filter_loaded_results
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    def unused(*args, **kwargs):
        raise AssertionError('unused support classification')

    monkeypatch.setattr(search, 'filter_loaded_results', counted)
    monkeypatch.setattr(search, 'support_kind', unused)
    result = document_filter.filter_loaded_with_documentary_proofs(rows, query)
    assert [row['key'] for row in result] == expected
    assert all(row is not rows[0] and row is not rows[1] for row in result)
    assert len(calls) == 1
    assert rows == before


def test_classification_is_rechecked_after_change_and_filters_remain_strict(monkeypatch):
    row = dict(key='a', title='Alpha', medium='digital', format='EPUB')
    filter_rows = document_filter.filter_loaded_with_documentary_proofs
    assert filter_rows([row], scope='digital') == [row]
    assert filter_rows([row], content_types=('epub',)) == [row]
    row['document_classification'] = DocumentClassification()
    assert filter_rows([row]) == [row]
    assert filter_rows([row], scope='digital') == []
    assert filter_rows([row], content_types=('epub',)) == []
    assert filter_rows([row], scope='unknown') == [row]
    row.pop('document_classification')
    assert filter_rows([row], scope='digital') == [row]


def test_provider_and_language_filters_still_apply_to_fresh_rows():
    rows = [dict(key='a', title='Alpha', provider_id='local', metadata={'language':'fr'}),
            dict(key='b', title='Alpha', provider_id='bnf', metadata={'language':'en'})]
    filter_rows = document_filter.filter_loaded_with_documentary_proofs
    assert [r['key'] for r in filter_rows(rows, providers=('local',), languages=('fr',))] == ['a']
    rows[0]['metadata']['language'] = 'en'
    assert filter_rows(rows, providers=('local',), languages=('fr',)) == []


def test_worker_prepares_only_query_once_and_reads_each_new_row(monkeypatch):
    prepare = search._prepare_local_query
    calls = []

    def counted(query):
        calls.append(query)
        return prepare(query)

    monkeypatch.setattr(search, '_prepare_local_query', counted)
    item = {'key': 'a', 'title': 'Le prix du quai', 'provider_id': 'local'}

    def rows():
        yield item
        item['title'] = 'Autre livre'
        yield item
        item['title'] = 'Le prix du quai'
        yield item

    assert [r['title'] for r in search.filter_loaded_results(rows(), 'prix du quai')] == [
        'Le prix du quai', 'Le prix du quai',
    ]
    assert calls == ['prix du quai']
    assert not search.filter_loaded_results([item], 'quai', providers=['foreign'])
    assert calls == ['prix du quai']
    assert not search.filter_loaded_results([item], 'absent')
    assert calls == ['prix du quai', 'absent']


@pytest.mark.parametrize('query', ['prix du quai', '"prix du quai"', 'du', '9780306406157', '!!!'])
def test_batch_relevance_keeps_public_per_row_score_and_order(query):
    rows = [dict(key='a', title='Le prix du quai', metadata={'isbn':'9780306406157'}),
            dict(key='b', title='Le quai', metadata={'awards':['Prix littéraire']}),
            dict(key='c', title='Le prix du quai'),
            dict(key='d', title='Non lié', local_path='/private/prix-du-quai')]
    scores = [(search.local_search_evidence(row, query)[0], row) for row in rows]
    expected = [row for score, row in sorted(scores, key=lambda x:x[0], reverse=True) if score]
    assert search.filter_loaded_results(rows, query) == expected


def test_scalar_shortcut_does_not_invoke_foreign_objects_or_relax_container_bounds():
    class Hostile(str):
        def __str__(self):
            raise AssertionError('foreign conversion')

    assert search._values(None) == []
    assert search._values('') == ['']
    assert search._values('école') == ['école']
    assert search._values(Hostile('foreign')) == []
    assert search._values([None, Hostile('foreign'), 'native']) == ['native']
    assert search._values(['native'] * 4097) == []
