"""Named #8542 read-only comment ingress; synthetic remote ports."""
import json
from unittest.mock import Mock, patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_delegation as delegation

SHA = 'a' * 40


def event(mode='unit-preview', request=None):
    if request is None:
        request = {'number': 8542} if mode == 'unit-preview' else {}
    user = {'login': 'pzia', 'id': core.OWNER_ID}
    return {'action': 'created', 'repository': {'full_name': core.REPO},
            'issue': {'number': 8564, 'state': 'closed'}, 'sender': user,
            'comment': {'id': 123456, 'user': user,
                        'created_at': '2026-12-01T08:00:00Z',
                        'updated_at': '2026-12-01T08:00:00Z',
                        'issue_url': core.API + '/issues/8564',
                        'body': delegation.COMMAND_PREFIX + json.dumps(
                            {'mode': mode, 'main_sha': SHA, 'request': request},
                            separators=(',', ':'))}}


def env_for(tmp_path, payload):
    path = tmp_path / 'event.json'
    path.write_text(json.dumps(payload), encoding='utf-8')
    return {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': core.REPO,
            'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': SHA,
            'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_EVENT_NAME': 'issue_comment',
            'GITHUB_WORKFLOW_REF': core.REPO + '/.github/workflows/backlog-compaction.yml@refs/heads/main',
            'GITHUB_ACTOR': 'pzia', 'GITHUB_TRIGGERING_ACTOR': 'pzia',
            'GITHUB_ACTOR_ID': str(core.OWNER_ID), 'GITHUB_EVENT_PATH': str(path),
            'GITHUB_TOKEN': 'synthetic'}


def receipt(**extra):
    return {'status': 'UNIT_READ_ONLY_PREVIEW', 'number': 8542,
            'authorization_verified': False, 'destruction_enabled': False,
            'manifest_sha256': 'c' * 64, **extra}


def api_for(payload):
    api = Mock(spec=core.ReadOnlyAPI)
    api.get = Mock(side_effect=lambda path: {'ref': 'refs/heads/main', 'object': {'sha': SHA}}
                   if path == '/git/ref/heads/main' else [payload['comment']])
    return api


@pytest.mark.parametrize('request_data', [{}, {'number': 874}, {'number': 3205},
    {'number': 8418}, {'number': 8564}, {'number': True}, {'number': '8542'},
    {'number': 8542, 'action': 'purge'}])
def test_scope_refused(tmp_path, request_data):
    with pytest.raises(core.Refusal):
        delegation.comment_request(env_for(tmp_path, event(request=request_data)), SHA)


@pytest.mark.parametrize('change', ['sender', 'author', 'edited', 'sha', 'issue', 'duplicate', 'pr'])
def test_ingress_refused(tmp_path, change):
    payload = event()
    comment = payload['comment']
    if change == 'sender':
        payload['sender'] = {'login': 'other', 'id': 42}
    elif change == 'author':
        comment['user'] = {'login': 'other', 'id': 42}
    elif change == 'edited':
        comment['updated_at'] = '2026-12-01T08:00:01Z'
    elif change == 'sha':
        comment['body'] = comment['body'].replace(SHA, 'b' * 40)
    elif change == 'issue':
        payload['issue']['number'] = 8542
    elif change == 'duplicate':
        comment['body'] = comment['body'].replace('"number":8542', '"number":874,"number":8542')
    else:
        payload['issue']['pull_request'] = {}
    with pytest.raises(core.Refusal):
        delegation.comment_request(env_for(tmp_path, payload), SHA)


@pytest.mark.parametrize("enabled", [False, True])
def test_native_preview_and_exclusions(tmp_path, monkeypatch, enabled):
    monkeypatch.setattr(delegation, "DELEGATED_REQUESTS_ENABLED", enabled)
    payload = event()
    mode, _, comment = delegation.comment_request(env_for(tmp_path, payload), SHA)
    assert mode == 'unit-preview'
    api, stage = api_for(payload), Mock()
    with patch.object(core, 'unit_legacy_exclusions', return_value={874, 3205, 8418}) as exclusions, \
         patch.object(core, 'unit_preview', return_value=receipt()) as preview:
        result = delegation.named_preview(api, stage, SHA, comment)
    exclusions.assert_called_once_with(api, stage)
    preview.assert_called_once_with(api, 8542, {874, 3205, 8418})
    assert result == {**receipt(), 'main_sha': SHA, 'comment_id': 123456}
    assert api.get.call_count == 4
    assert not stage.mock_calls
    assert delegation.DELEGATED_REQUESTS_ENABLED is enabled
    assert result["authorization_verified"] is False
    assert result["destruction_enabled"] is False


@pytest.mark.parametrize('drift', ['main', 'comment', 'exclusions'])
def test_drift_refused(drift):
    payload = event()
    api, stage = api_for(payload), Mock()
    ref = {'ref': 'refs/heads/main', 'object': {'sha': SHA}}
    changed = {'ref': 'refs/heads/main', 'object': {'sha': 'b' * 40}}
    comments = [payload['comment']]
    api.get.side_effect = [ref, comments,
                           [] if drift == 'comment' else comments,
                           changed if drift == 'main' else ref]
    with patch.object(core, 'unit_legacy_exclusions', side_effect=core.Refusal('protected')
                      if drift == 'exclusions' else None, return_value=set()), \
         patch.object(core, 'unit_preview', return_value=receipt()) as preview:
        with pytest.raises(core.Refusal):
            delegation.named_preview(api, stage, SHA, payload['comment'])
    if drift == 'exclusions':
        preview.assert_not_called()


@pytest.mark.parametrize('mode,selector,expected', [('unit-preview','read-only',0),
    ('probe','read-only',0), ('probe','probe',0), ('unit-preview','probe',2),
    ('unit-preview','flow-purge',2), ('flow-purge','read-only',2),
    ('stock-cycle','read-only',2), ('stock-purge','read-only',2)])
def test_routing_never_constructs_writer(tmp_path, mode, selector, expected):
    payload = event(mode)
    env = env_for(tmp_path, payload)
    with patch.dict(delegation.os.environ, env, clear=True), \
         patch.object(delegation.sys, 'argv', ['delegation', selector]), \
         patch.object(core, 'head', return_value=SHA), \
         patch.object(core, 'ReadOnlyAPI') as read, \
         patch.object(core, 'GitStage') as stage, \
         patch.object(core, 'WriteAPI') as writer, \
         patch.object(delegation, 'named_preview', return_value=receipt()) as preview, \
         patch.object(delegation, 'probe', return_value={'status':'DELEGATION_CHANNEL_VERIFIED'}) as probe:
        assert delegation.main() == expected
    writer.assert_not_called()
    assert read.call_count == (expected == 0)
    assert stage.call_count == preview.call_count == (expected == 0 and mode == 'unit-preview')
    assert probe.call_count == (expected == 0 and mode == 'probe')


def test_direct_preview_without_event_refused():
    with patch.dict(delegation.os.environ, {'GITHUB_EVENT_NAME':'workflow_dispatch'}, clear=True), \
         patch.object(delegation.sys, 'argv', ['delegation', 'unit-preview']), \
         patch.object(core, 'head', return_value=SHA), \
         patch.object(core, 'ReadOnlyAPI') as read, patch.object(core, 'WriteAPI') as write:
        assert delegation.main() == 2
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize('bad', [{'status': 'UNIT_DONE'}, {'number': 874},
    {'authorization_verified': True}, {'destruction_enabled': True}])
def test_invalid_receipt_refused(bad):
    payload = event()
    result = receipt()
    result.update(bad)
    with patch.object(core, 'unit_legacy_exclusions', return_value=set()), \
         patch.object(core, 'unit_preview', return_value=result):
        with pytest.raises(core.Refusal, match='unexpected named preview receipt'):
            delegation.named_preview(api_for(payload), Mock(), SHA, payload['comment'])


@pytest.fixture
def native_ports(tmp_path, monkeypatch):
    """Use actual GitStage, ReadOnlyAPI routing, legacy checks and native planner.

    REST responses and the protected manifest contents are synthetic. All Git
    reads target a disposable local bare repo; no network access is required.
    """
    from copy import deepcopy

    source_dir = tmp_path / 'remote.git'
    source_dir.mkdir()
    source = core.GitStage(str(source_dir))
    for number in (3205, 8418):
        raw = core.encode({'version': 1, 'repository': core.REPO, 'p0': number,
                           'snapshots': [{'issue': {'number': number}}]})
        commit = source.make_commit(raw)
        source.run('update-ref', core.stage_ref(number), commit)
        monkeypatch.setattr(core, f'LEGACY_{number}_COMMIT', commit)
        monkeypatch.setattr(core, f'LEGACY_{number}_DIGEST', core.sha256(raw))
    source.run('update-ref', core.stage_ref(core.STOCK_874_KEY),
               source.make_commit(core.encode({'synthetic': 874})))
    read_dir = tmp_path / 'reader.git'
    read_dir.mkdir()
    stage = core.GitStage(str(read_dir))
    stage.remote = str(source_dir)
    observed = []
    real_run = stage.run

    def read_git(*args, **kwargs):
        observed.append(args[0])
        assert args[0] in {'ls-remote', 'fetch', 'rev-parse', 'rev-list', 'ls-tree', 'cat-file', 'show'}
        return real_run(*args, **kwargs)

    monkeypatch.setattr(stage, 'run', read_git)
    ts = '2026-12-01T14:19:15Z'
    user = {'login': 'pzia', 'id': core.OWNER_ID}
    target = {'id': 6694301634, 'number': 8542, 'title': 'Synthetic named pilot',
              'body': 'Synthetic evidence #2433. ' * 60, 'state': 'closed',
              'state_reason': 'completed', 'created_at': ts, 'updated_at': ts,
              'closed_at': ts, 'html_url': 'https://github.com/pzia/cifereca/issues/8542',
              'user': user, 'labels': [], 'sub_issues_summary': {'total': 0}, 'comments': 1}
    target_comments = [{'id': 1234, 'body': 'Synthetic technical receipt. ' * 60,
                        'html_url': target['html_url'] + '#issuecomment-1234',
                        'created_at': ts, 'updated_at': ts, 'user': user}]
    legacy_receipt = core.legacy_3205_receipt()
    markers = ['BACKLOG-STAGING-START v1 ' + legacy_receipt]
    markers += ['BACKLOG-STAGING-PROGRESS v1 ' + legacy_receipt + ' ' + str(i)
                for i in (10, 20, 30)]
    markers += ['BACKLOG-STAGING-DONE v1 ' + legacy_receipt]
    legacy_comments = [{'id': i + 10, 'body': marker, 'user': core.UNIT_BOT}
                       for i, marker in enumerate(markers)]
    legacy = {'number': 3205, 'id': 6028807045, 'state': 'closed', 'state_reason': 'completed',
              'closed_at': '2026-11-30T17:45:48Z', 'body': 'synthetic', 'comments': len(markers)}
    master = {'number': 8249, 'id': 6653848355, 'state': 'closed',
              'updated_at': '2026-11-27T20:46:26Z',
              'body': '\n'.join(f'<!-- backlog-master-lot-v1: {10000+i} ; {20000+i} ; public -->'
                                for i in range(100))}
    payload = event()
    rows = {'/git/ref/heads/main': {'ref': 'refs/heads/main', 'object': {'sha': SHA}},
            '/issues/8564/comments?per_page=100&page=1': [payload['comment']],
            '/issues/3205': legacy, '/issues/3205/comments?per_page=100&page=1': legacy_comments,
            '/issues/8249': master, '/issues/8542': target,
            '/issues/8542/comments?per_page=100&page=1': target_comments}
    api = core.ReadOnlyAPI('synthetic')
    requests = []

    def transport(method, path, status, payload=None):
        assert method == 'GET' and status == 200 and payload is None
        requests.append(path)
        assert api.remaining > 0
        api.remaining -= 1
        return deepcopy(rows[path])

    monkeypatch.setattr(api, '_request', transport)
    return source, stage, api, rows, payload, observed, requests


def test_native_preview_equivalence_and_physical_refs(native_ports):
    source, stage, api, rows, payload, observed, requests = native_ports
    from copy import deepcopy
    before_rows = deepcopy(rows)
    before_refs = source.run('show-ref')
    result = delegation.named_preview(api, stage, SHA, payload['comment'])
    exclusions = core.unit_legacy_exclusions(api, stage)
    assert result == {**core.unit_preview(api, 8542, exclusions),
                      'main_sha': SHA, 'comment_id': 123456}
    assert result['pending'] == 2 and result['applied'] == 0
    assert result['before']['bytes'] > result['after']['bytes']
    assert result['authorization_verified'] is False
    assert source.run('show-ref') == before_refs and rows == before_rows
    assert 'fetch' in observed and 'ls-remote' in observed
    assert requests.count('/issues/8564/comments?per_page=100&page=1') == 2


@pytest.mark.parametrize('kind,reason', [
    ('protected', 'protected issue'), ('missing', 'protected legacy staging missing'),
    ('pu', 'suspended issue'), ('secret', 'possible secret'),
    ('child', 'unresolved native sub-issues'), ('no_gain', 'no unit gain'),
])
def test_native_preview_refusals_leave_refs_and_corpus_intact(native_ports, kind, reason):
    source, stage, api, rows, payload, observed, requests = native_ports
    from copy import deepcopy
    if kind == 'protected':
        rows['/issues/8249']['body'] = rows['/issues/8249']['body'].replace('20000', '8542', 1)
    elif kind == 'missing':
        source.run('update-ref', '-d', core.stage_ref(8418))
    elif kind == 'pu':
        rows['/issues/8542']['labels'] = [{'name': 'PU'}]
    elif kind == 'secret':
        rows['/issues/8542']['body'] += '-----BEGIN PRIVATE KEY-----'
    elif kind == 'child':
        rows['/issues/8542']['sub_issues_summary']['total'] = 1
    else:
        rows['/issues/8542']['body'] = 'short'
        rows['/issues/8542/comments?per_page=100&page=1'][0]['body'] = 'short'
    before_rows = deepcopy(rows)
    before_refs = source.run('show-ref')
    with pytest.raises(core.Refusal, match=reason):
        delegation.named_preview(api, stage, SHA, payload['comment'])
    assert source.run('show-ref') == before_refs and rows == before_rows
