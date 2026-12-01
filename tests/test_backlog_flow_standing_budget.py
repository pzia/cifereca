"""Offline nominal FLUX budget qualification; real engine and disposable local Git."""
from copy import deepcopy
import re
from unittest.mock import Mock

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_flow as flow

MAIN = 'a' * 40
NOW = '2026-12-03T00:00:00Z'
CLOSED = '2026-12-01T14:19:15Z'
TARGET = 9000
RESERVE = 9 * (2 + core.MAX_PAGES)


def policy():
    return {'version': 2, 'repository': core.REPO, 'cutoff': flow.CUTOFF,
            'scope': 'owner-public-quiescent', 'public_and_inactive': True,
            'quiet_hours': 24, 'allowed_labels': ['P1']}


def context(tmp_path, kind='issues', approved=None):
    event = tmp_path / 'event.json'
    event.write_bytes(core.encode({'action': 'closed', 'repository': {'full_name': core.REPO},
                                  'issue': {'number': TARGET}}))
    return {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': core.REPO,
            'GITHUB_REF': 'refs/heads/main', 'GITHUB_RUN_ATTEMPT': '1',
            'GITHUB_SHA': MAIN, 'GITHUB_EVENT_NAME': kind,
            'GITHUB_WORKFLOW_REF': core.REPO + '/.github/workflows/backlog-compaction.yml@refs/heads/main',
            'GITHUB_ACTOR': 'pzia', 'GITHUB_TRIGGERING_ACTOR': 'pzia',
            'GITHUB_ACTOR_ID': str(core.OWNER_ID), 'GITHUB_EVENT_PATH': str(event),
            'BACKLOG_FLOW_CURSOR_ENABLED': 'true', 'BACKLOG_FLOW_COMPACTION_ENABLED': 'true',
            'BACKLOG_FLOW_APPROVALS': core.encode(policy() if approved is None else approved).decode()}


@pytest.fixture
def ports(tmp_path, monkeypatch):
    """Real core GitStage, exclusions, reference guard, planner and writer.

    All REST responses (including writes) are synthetic and budgeted; the Git
    remote is a local temporary bare repository, never a GitHub URL. Protected
    digest constants are replaced solely to bind synthetic fixture manifests.
    """
    monkeypatch.setattr(flow, 'FLOW_CURSOR_WRITES_ENABLED', True)
    monkeypatch.setattr(flow, 'FLOW_COMPACTION_ENABLED', True)
    remote = tmp_path / 'remote.git'; remote.mkdir()
    source = core.GitStage(str(remote))
    for number in (3205, 8418):
        raw = core.encode({'version': 1, 'repository': core.REPO, 'p0': number,
                           'snapshots': [{'issue': {'number': number}}]})
        commit = source.make_commit(raw)
        source.run('update-ref', core.stage_ref(number), commit)
        monkeypatch.setattr(core, f'LEGACY_{number}_COMMIT', commit)
        monkeypatch.setattr(core, f'LEGACY_{number}_DIGEST', core.sha256(raw))
    raw874 = core.encode({'synthetic': 874})
    c874 = source.make_commit(raw874)
    source.run('update-ref', core.stage_ref(core.STOCK_874_KEY), c874)
    monkeypatch.setattr(core, 'STOCK_874_COMMIT', c874)
    monkeypatch.setattr(core, 'STOCK_874_DIGEST', core.sha256(raw874))
    directory = tmp_path / 'writer.git'; directory.mkdir()
    stage = core.GitStage(str(directory)); stage.remote = str(remote)
    protected = source.run('show-ref').splitlines()
    user = {'login': 'pzia', 'id': core.OWNER_ID}
    target = {'id': 6694301634, 'number': TARGET, 'title': 'Synthetic nominal target',
              'body': 'Synthetic operational history. ' * 60, 'state': 'closed',
              'state_reason': 'completed', 'created_at': CLOSED, 'updated_at': CLOSED,
              'closed_at': CLOSED, 'html_url': f'https://github.com/{core.REPO}/issues/{TARGET}',
              'user': user, 'closed_by': user, 'author_association': 'OWNER',
              'performed_via_github_app': None, 'locked': False, 'milestone': None,
              'labels': [{'name': 'P1'}], 'sub_issues_summary': {'total': 0}, 'comments': 1}
    comments = [{'id': 1234, 'body': 'Synthetic receipt. ' * 100,
                 'html_url': target['html_url'] + '#issuecomment-1234',
                 'created_at': CLOSED, 'updated_at': CLOSED, 'user': user,
                 'author_association': 'OWNER', 'performed_via_github_app': None}]
    legacy_receipt = core.legacy_3205_receipt()
    markers = ['BACKLOG-STAGING-START v1 ' + legacy_receipt]
    markers += ['BACKLOG-STAGING-PROGRESS v1 ' + legacy_receipt + ' ' + str(i) for i in (10, 20, 30)]
    markers += ['BACKLOG-STAGING-DONE v1 ' + legacy_receipt]
    legacy_comments = [{'id': i + 10, 'body': marker, 'user': core.UNIT_BOT} for i, marker in enumerate(markers)]
    legacy = {'number': 3205, 'id': 6028807045, 'state': 'closed', 'state_reason': 'completed',
              'closed_at': '2026-11-30T17:45:48Z', 'body': 'synthetic', 'comments': len(markers)}
    master = {'number': 8249, 'id': 6653848355, 'state': 'closed',
              'updated_at': '2026-11-27T20:46:26Z',
              'body': '\n'.join(f'<!-- backlog-master-lot-v1: {10000+i} ; {20000+i} ; public -->' for i in range(100))}
    # Observed production cardinalities, not a copy of private ticket texts.
    active = [{'number': i+100, 'state': 'open', 'body': 'Unrelated',
               'comments': int(i < 48), **({'pull_request': {}} if i >= 71 else {'sub_issues_summary': {'total': 0}})}
              for i in range(78)]
    active_comments = {row['number']: [{'id': 100000+row['number'], 'body': 'Unrelated'}]
                       for row in active if row['comments']}
    rows = {'/git/ref/heads/main': {'ref': 'refs/heads/main', 'object': {'sha': MAIN}},
            '': {'full_name': core.REPO, 'private': False, 'visibility': 'public'},
            '/issues/3205': legacy, '/issues/3205/comments?per_page=100&page=1': legacy_comments,
            '/issues/8249': master, f'/issues/{TARGET}': target}
    calls = []
    visits = []

    def new_api():
        api = core.WriteAPI('synthetic')
        def request(method, path, status, payload=None):
            core.require(api.remaining > 0, 'API request budget exhausted')
            api.remaining -= 1
            calls.append((method, path))
            if method == 'GET':
                assert status == 200 and payload is None
                if path in rows:
                    return deepcopy(rows[path])
                if path.startswith('/issues?state=open&'):
                    page = int(path.rsplit('=', 1)[1]); return deepcopy(active[(page-1)*100:page*100])
                if path.startswith('/issues?state=closed&'):
                    return [deepcopy(target)]
                match = re.fullmatch(r'/issues/(\d+)/comments\?per_page=100&page=(\d+)', path)
                if match:
                    n, page = map(int, match.groups()); data = comments if n == TARGET else active_comments[n]
                    return deepcopy(data[(page-1)*100:page*100])
                if path.endswith('/sub_issues?per_page=100&page=1'):
                    return [{'number': TARGET}]
                raise AssertionError(path)
            if method == 'POST' and path == f'/issues/{TARGET}/comments':
                assert status == 201
                cid = 200000 + len(comments)
                c = {'id': cid, 'body': payload['body'], 'html_url': target['html_url'] + f'#issuecomment-{cid}',
                     'created_at': NOW, 'updated_at': NOW, 'user': core.UNIT_BOT}
                comments.append(c); target['comments'] += 1; target['updated_at'] = NOW
                return deepcopy(c)
            if method == 'PATCH' and path == f'/issues/{TARGET}':
                target['body'] = payload['body']; target['updated_at'] = NOW
                return deepcopy(target)
            if method == 'PATCH' and path == '/issues/comments/1234':
                comments[0]['body'] = payload['body']; comments[0]['updated_at'] = NOW; target['updated_at'] = NOW
                return deepcopy(comments[0])
            raise AssertionError((method, path))
        api._request = request
        return api

    new_api.fixture_comments = comments
    actual_apply = core.unit_apply
    def observe_apply(api, stage, n, approval, excluded=(), **kw):
        visits.append(api.remaining)
        return actual_apply(api, stage, n, approval, excluded, **kw)
    monkeypatch.setattr(core, 'unit_apply', observe_apply)
    return source, stage, protected, active, active_comments, rows, calls, visits, new_api


def run(tmp_path, ports, kind='issues', api=None, approved=None):
    _, stage, _, _, _, _, _, _, new_api = ports
    api = new_api() if api is None else api
    result = flow.run_flow(context(tmp_path, kind, approved), MAIN, NOW, engine=core, api=api,
                           stage=stage, accept=lambda _: True)
    return (result if kind == 'issues' else result['results'][0]), api


@pytest.mark.parametrize('kind,remaining', [('issues', 255), ('schedule', 254)])
def test_360_real_guard_and_writer(tmp_path, ports, kind, remaining):
    source, stage, protected, _, _, _, calls, visits, _ = ports
    result, api = run(tmp_path, ports, kind)
    assert result['status'] == 'UNIT_DONE' and result['pending'] == 0 and result['applied'] == 2
    assert visits == [remaining] and visits[0] >= RESERVE == 198
    assert sum(path.startswith('/issues?state=open&') for _, path in calls) == 2
    assert sum(method == 'GET' and re.match(r'/issues/1\d\d/comments\?', path) is not None for method,path in calls) == 96
    assert sum(method == 'PATCH' for method,_ in calls) == 2
    assert sum(method == 'POST' for method,_ in calls) == 2
    assert 0 <= api.remaining < 360
    assert all(row in source.run('show-ref').splitlines() for row in protected)
    assert stage.read_remote(core.unit_key(ports[5][f'/issues/{TARGET}']), result['stage_sha'])
    # New invocation, unchanged terminal corpus: no PATCH/POST replay.
    calls.clear(); visits.clear()
    second, _ = run(tmp_path, ports, 'issues')
    assert second['status'] == 'UNIT_DONE' and second['manifest_sha256'] == result['manifest_sha256']
    assert all(method == 'GET' for method,_ in calls)


@pytest.mark.parametrize('kind', ['issues', 'schedule'])
def test_original_budget_300_refuses_before_corpus_writer(tmp_path, ports, monkeypatch, kind):
    monkeypatch.setattr(flow, 'FLOW_STANDING_MAX_API_REQUESTS', 300)
    source, _, protected, _, _, _, calls, visits, _ = ports
    result, api = run(tmp_path, ports, kind)
    assert result == {'number': TARGET, 'status': 'REFUSED', 'reason': 'active reference budget insufficient'}
    assert not visits and api.remaining == RESERVE + 1
    assert all(method == 'GET' for method,_ in calls)
    assert all(row in source.run('show-ref').splitlines() for row in protected)
    assert not any(b'issue-9000-' in row for row in source.run('show-ref').splitlines())


def test_ceiling_exhaustion_still_fails_closed(tmp_path, ports):
    _, _, _, active, active_comments, _, calls, visits, _ = ports
    for row in active:
        row['comments'] = 1
        active_comments.setdefault(row['number'], [{'id': 100000+row['number'], 'body': 'Unrelated'}])
    result, api = run(tmp_path, ports)
    assert result['reason'] == 'active reference budget insufficient'
    assert api.remaining == RESERVE + 1 and not visits and all(method == 'GET' for method,_ in calls)


@pytest.mark.parametrize('kind', ['text', 'comment', 'native', 'private', 'pu', 'quiet'])
def test_admission_checks_preserved(tmp_path, ports, kind):
    source, _, protected, active, active_comments, rows, calls, visits, _ = ports
    if kind == 'text': active[0]['body'] = f'Open reference #{TARGET}'
    elif kind == 'comment': active_comments[100][0]['body'] = f'Open reference #{TARGET}'
    elif kind == 'native': active[0]['sub_issues_summary']['total'] = 1
    elif kind == 'private': rows['']['private'] = True
    elif kind == 'pu': rows[f'/issues/{TARGET}']['labels'] = [{'name': 'PU'}]
    elif kind == 'quiet': rows[f'/issues/{TARGET}']['updated_at'] = NOW
    if kind == 'private':
        with pytest.raises(core.Refusal, match='public repository not attested'):
            run(tmp_path, ports)
    else:
        result, _ = run(tmp_path, ports)
        assert result['status'] == 'REFUSED'
        assert result['reason'] == {'text': 'active incoming reference', 'comment': 'active incoming reference',
                                   'native': 'active incoming reference', 'pu': 'suspended issue',
                                   'quiet': 'flow standing quiescence pending'}[kind]
    assert all(method == 'GET' for method,_ in calls)
    assert source.run('show-ref').splitlines() == protected


def test_reference_inventory_drift_preserved(tmp_path, ports):
    _, _, _, active, _, _, calls, visits, new_api = ports
    api = new_api(); transport = api._request; scans = 0
    def changed(method, path, status, payload=None):
        nonlocal scans
        if path.startswith('/issues?state=open&'):
            scans += 1
            if scans == 2: active[-1]['body'] = 'Changed between scans'
        return transport(method,path,status,payload)
    api._request = changed
    with pytest.raises(core.Refusal, match='active reference observation drift'):
        run(tmp_path, ports, api=api)
    assert scans == 2 and not visits and all(method == 'GET' for method,_ in calls)


def test_budget_grant_scope_and_no_refill():
    approvals = flow.parse_flow_policy(core.encode(policy()).decode(), core)
    api = core.WriteAPI('synthetic')
    flow.grant_standing_flow_budget(approvals, core, api)
    assert api.remaining == 360
    api.remaining = 300
    with pytest.raises(core.Refusal, match='conflicting flow budget grant'):
        flow.grant_standing_flow_budget(approvals, core, api)
    with pytest.raises(core.Refusal, match='conflicting flow budget grant'):
        flow.grant_reference_review_budget({TARGET: (CLOSED, {}, {})}, core, api)
    assert api.remaining == 300
    other = core.WriteAPI('synthetic')
    flow.grant_reference_review_budget({TARGET: (CLOSED, {}, {})}, core, other)
    assert other.remaining == 360
    other.remaining = 300
    with pytest.raises(core.Refusal, match='conflicting flow budget grant'):
        flow.grant_standing_flow_budget(approvals, core, other)
    flow.grant_reference_review_budget({TARGET: (CLOSED, {}, {})}, core, other)
    assert other.remaining == 300


@pytest.mark.parametrize('case', ['spent', 'read-only', 'mixed', 'v1'])
def test_grant_refuses_other_ports_and_scopes(case):
    approvals = flow.parse_flow_policy(core.encode(policy()).decode(), core)
    api = core.ReadOnlyAPI('synthetic') if case == 'read-only' else core.WriteAPI('synthetic')
    if case == 'spent': api.remaining -= 1
    elif case == 'mixed': approvals[TARGET] = (CLOSED, {})
    elif case == 'v1': approvals = {TARGET: (CLOSED, {})}
    before = api.remaining
    with pytest.raises(core.Refusal): flow.grant_standing_flow_budget(approvals, core, api)
    assert api.remaining == before


@pytest.mark.parametrize('case', ['cursor_gate', 'writer_gate', 'context', 'bad_policy', 'read-only_port'])
def test_authorization_precedes_grant(tmp_path, monkeypatch, case):
    monkeypatch.setattr(flow, 'FLOW_CURSOR_WRITES_ENABLED', case != 'cursor_gate')
    monkeypatch.setattr(flow, 'FLOW_COMPACTION_ENABLED', case != 'writer_gate')
    env = context(tmp_path)
    if case == 'context': env['GITHUB_RUN_ATTEMPT'] = '2'
    elif case == 'bad_policy': env['BACKLOG_FLOW_APPROVALS'] = '{}'
    api = core.ReadOnlyAPI('synthetic') if case == 'read-only_port' else core.WriteAPI('synthetic')
    api._request = Mock(side_effect=AssertionError('unexpected transport'))
    stage = Mock()
    with pytest.raises((core.Refusal, KeyError)):
        flow.run_flow(env, MAIN, NOW, engine=core, api=api, stage=stage, accept=lambda _: True)
    assert api.remaining == 300 and not api._request.called and not stage.mock_calls


def test_read_only_and_v1_budgets_unchanged(tmp_path, ports, monkeypatch):
    _, stage, _, _, _, _, calls, _, new_api = ports
    env = context(tmp_path); env['BACKLOG_FLOW_COMPACTION_ENABLED'] = 'false'
    api = new_api()
    result = flow.run_flow(env, MAIN, NOW, engine=core, api=api, stage=stage, accept=lambda _: True)
    assert result['status'] == 'FLOW_PREVIEW' and api.remaining == 300 - len(calls)
    assert all(method == 'GET' for method,_ in calls)
    ordinary = core.WriteAPI('synthetic')
    flow.grant_reference_review_budget({TARGET: (CLOSED, {})}, core, ordinary)
    assert ordinary.remaining == 300 and core.MAX_API_REQUESTS == 300


def connector_policy():
    return {**policy(), 'owner_connector': dict(flow.OWNER_CONNECTOR)}


def connector_corpus(ports):
    target = ports[5][f'/issues/{TARGET}']
    app = {**flow.OWNER_CONNECTOR, 'owner': {'login': 'openai'}}
    target['performed_via_github_app'] = app
    comment = ports[-1].fixture_comments[0]
    comment['performed_via_github_app'] = app
    return target, comment


@pytest.mark.parametrize('kind', ['issues', 'schedule'])
def test_exact_owner_connector_full_writer_and_resume(tmp_path, ports, kind):
    target, comment = connector_corpus(ports)
    result, _ = run(tmp_path, ports, kind, approved=connector_policy())
    assert result['status'] == 'UNIT_DONE' and result['applied'] == 2
    ports[6].clear()
    again, _ = run(tmp_path, ports, approved=connector_policy())
    assert again['status'] == 'UNIT_DONE' and again['manifest_sha256'] == result['manifest_sha256']
    assert all(method == 'GET' for method, _ in ports[6])


@pytest.mark.parametrize('case', ['no_opt_in','other_app','wrong_slug','wrong_id_type',
                                  'other_user','wrong_login','other_association',
                                  'missing_app','malformed_app','comment_app','comment_author'])
def test_connector_scope_refuses_before_mutation(tmp_path, ports, case):
    source, _, protected, _, _, _, calls, _, _ = ports
    target, comment = connector_corpus(ports)
    approved = connector_policy()
    if case == 'no_opt_in': approved = policy()
    elif case == 'other_app': target['performed_via_github_app'] = {'id': 42, 'slug': 'other'}
    elif case == 'wrong_slug': target['performed_via_github_app'] = {**flow.OWNER_CONNECTOR, 'slug': 'other'}
    elif case == 'wrong_id_type': target['performed_via_github_app'] = {**flow.OWNER_CONNECTOR, 'id': 1144995.0}
    elif case == 'other_user': target['user'] = {'id': 42, 'login': 'pzia'}
    elif case == 'wrong_login': target['user'] = {'id': core.OWNER_ID, 'login': 'other'}
    elif case == 'other_association': target['author_association'] = 'MEMBER'
    elif case == 'missing_app': del target['performed_via_github_app']
    elif case == 'malformed_app': target['performed_via_github_app'] = []
    elif case == 'comment_app': comment['performed_via_github_app'] = {'id': 42, 'slug': 'other'}
    elif case == 'comment_author': comment['user'] = {'id': 42, 'login': 'other'}
    result, _ = run(tmp_path, ports, approved=approved)
    assert result == {'number': TARGET, 'status': 'REFUSED', 'reason': 'flow standing provenance or scope refused'}
    assert all(method == 'GET' for method, _ in calls)
    assert source.run('show-ref').splitlines() == protected


@pytest.mark.parametrize('value', [None, True, {}, {'id': 42, 'slug': 'chatgpt-codex-connector'},
    {'id': 1144995, 'slug': 'other'}, {'id': 1144995.0, 'slug': 'chatgpt-codex-connector'},
    {'id': 1144995, 'slug': 'chatgpt-codex-connector', 'all': True}])
def test_policy_cannot_grant_arbitrary_app(value):
    with pytest.raises(core.Refusal):
        flow.parse_flow_policy(core.encode({**policy(), 'owner_connector': value}).decode(), core)


@pytest.mark.parametrize('case', ['text', 'native', 'quiet'])
def test_connector_does_not_bypass_other_controls(tmp_path, ports, case):
    target, _ = connector_corpus(ports)
    source, _, protected, active, _, _, calls, _, _ = ports
    if case == 'text': active[0]['body'] = f'Open reference #{TARGET}'
    elif case == 'native': active[0]['sub_issues_summary']['total'] = 1
    else: target['updated_at'] = NOW
    result, _ = run(tmp_path, ports, approved=connector_policy())
    assert result['status'] == 'REFUSED'
    assert result['reason'] == ('flow standing quiescence pending' if case == 'quiet' else 'active incoming reference')
    assert all(method == 'GET' for method, _ in calls)
    assert source.run('show-ref').splitlines() == protected


@pytest.mark.parametrize('when', ['before', 'after_inventory'])
def test_exact_main_guard_stops_before_writer(tmp_path, ports, when):
    source, _, protected, _, _, _, calls, visits, new_api = ports
    api = new_api(); transport = api._request
    def changed(method, path, status, payload=None):
        result = transport(method, path, status, payload)
        if path == '/git/ref/heads/main' and (when == 'before' or calls.count(('GET', path)) == 2):
            result['object']['sha'] = 'b' * 40
        return result
    api._request = changed
    with pytest.raises(core.Refusal, match='main changed'):
        run(tmp_path, ports, api=api)
    assert not visits and all(method == 'GET' for method, _ in calls)
    assert source.run('show-ref').splitlines() == protected


@pytest.mark.parametrize('key', ['BACKLOG_UNIT_ENABLED', 'BACKLOG_LEGACY_3205_ENABLED',
                                 'BACKLOG_FLOW_V1_8542_ENABLED'])
def test_nominal_conflicts_refused_before_any_port(tmp_path, monkeypatch, key):
    monkeypatch.setattr(flow, 'FLOW_CURSOR_WRITES_ENABLED', True)
    monkeypatch.setattr(flow, 'FLOW_COMPACTION_ENABLED', True)
    env = context(tmp_path); env[key] = 'true'
    api = core.WriteAPI('synthetic'); api._request = Mock()
    stage = Mock()
    with pytest.raises(core.Refusal, match='conflicting flow admission'):
        flow.run_flow(env, MAIN, NOW, engine=core, api=api, stage=stage, accept=lambda _: True)
    assert api.remaining == 300 and not api._request.called and not stage.mock_calls


@pytest.mark.parametrize('kind', ['issues', 'schedule'])
def test_nominal_preserves_serialized_stock_and_purge_policy(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(flow, 'FLOW_CURSOR_WRITES_ENABLED', True)
    env = context(tmp_path, kind)
    for key in ('BACKLOG_FLOW_PURGE_ENABLED', 'BACKLOG_STOCK_ENABLED', 'BACKLOG_STOCK_PURGE_ENABLED'):
        env[key] = 'true'
    assert flow.workflow_context(env, MAIN, core) == kind


@pytest.mark.parametrize('case', ['protected', 'bad_action'])
def test_early_nominal_event_refusal_has_no_remote_reads(tmp_path, monkeypatch, case):
    monkeypatch.setattr(flow, 'FLOW_CURSOR_WRITES_ENABLED', True)
    monkeypatch.setattr(flow, 'FLOW_COMPACTION_ENABLED', True)
    env = context(tmp_path)
    from pathlib import Path
    event = Path(env['GITHUB_EVENT_PATH'])
    event.write_bytes(core.encode({'action': 'closed' if case == 'protected' else 'opened',
                                   'repository': {'full_name': core.REPO}, 'issue': {'number': 874}}))
    api = core.WriteAPI('synthetic'); api._request = Mock()
    stage = Mock()
    if case == 'protected':
        assert flow.run_flow(env, MAIN, NOW, engine=core, api=api, stage=stage,
                             accept=lambda _: True)['status'] == 'EXCLUDED'
    else:
        with pytest.raises(core.Refusal, match='invalid unit closure event'):
            flow.run_flow(env, MAIN, NOW, engine=core, api=api, stage=stage, accept=lambda _: True)
    assert not api._request.called and not stage.mock_calls
