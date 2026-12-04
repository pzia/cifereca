"""Read-only #8542 inventory through the existing authenticated comment channel."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
import re

from scripts import backlog_compaction as core
from scripts import backlog_delegation as delegation
from scripts import backlog_flow as flow

SHA = 'a' * 40


def event(mode, request):
    user = {'login': 'pzia', 'id': core.OWNER_ID}
    return {'action': 'created', 'repository': {'full_name': core.REPO},
            'issue': {'number': 8564, 'state': 'closed'}, 'sender': user,
            'comment': {'id': 123456, 'user': user,
                        'created_at': '2026-12-01T08:00:00Z',
                        'updated_at': '2026-12-01T08:00:00Z',
                        'issue_url': core.API + '/issues/8564',
                        'body': delegation.COMMAND_PREFIX + core.encode(
                            {'mode': mode, 'main_sha': SHA, 'request': request}).decode()}}


def env_for(tmp_path, payload):
    path = tmp_path / 'event.json'
    path.write_bytes(core.encode(payload))
    return {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': core.REPO,
            'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': SHA,
            'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_EVENT_NAME': 'issue_comment',
            'GITHUB_WORKFLOW_REF': core.REPO + '/.github/workflows/backlog-compaction.yml@refs/heads/main',
            'GITHUB_ACTOR': 'pzia', 'GITHUB_TRIGGERING_ACTOR': 'pzia',
            'GITHUB_ACTOR_ID': str(core.OWNER_ID), 'GITHUB_EVENT_PATH': str(path),
            'GITHUB_TOKEN': 'synthetic'}

OPEN = '/issues?state=open&sort=created&direction=asc&per_page=100&page='
REF = '/git/ref/heads/main'
COMMAND = '/issues/8564/comments?per_page=100&page=1'
TARGET = 8542


@pytest.fixture
def inventory():
    payload = event('reference-inventory', {'number': TARGET})
    # Same cardinalities as the observed active inventory, no real source text.
    rows = [{'number': i + 100, 'state': 'open', 'body': 'Unrelated',
             'comments': int(i < 48), **({'pull_request': {}} if i >= 71 else
                                        {'sub_issues_summary': {'total': 0}})} for i in range(78)]
    comments = {row['number']: [{'id': row['number'] + 10000, 'body': 'Unrelated'}]
                for row in rows if row['comments']}
    rows[0]['body'] = 'Synthetic coordination #8542'
    comments[100][0]['body'] = 'Synthetic proof /issues/8542'
    rows[-1]['body'] = 'PR coordination #8542'
    rows[1]['body'] = '#85420 not a reference'
    paths = {REF: {'ref': 'refs/heads/main', 'object': {'sha': SHA}},
             COMMAND: [payload['comment']],
             '': {'full_name': core.REPO, 'private': False, 'visibility': 'public'}}
    calls = []
    api = core.ReadOnlyAPI('synthetic')

    def request(method, path, status, payload=None):
        assert method == 'GET' and status == 200 and payload is None
        core.require(api.remaining > 0, 'API request budget exhausted')
        api.remaining -= 1
        calls.append(path)
        if path in paths:
            return deepcopy(paths[path])
        if path.startswith(OPEN):
            page = int(path[len(OPEN):])
            return deepcopy(rows[(page-1)*100:page*100])
        if '/comments?' in path:
            n = int(path.split('/')[2]); page = int(path.rsplit('=', 1)[1])
            return deepcopy(comments[n][(page-1)*100:page*100])
        if '/sub_issues?' in path:
            return [{'number': TARGET}]
        raise AssertionError(path)
    api._request = request
    return api, payload, rows, comments, paths, calls


def test_exact_receipt_and_existing_writer_denial(inventory):
    api, payload, rows, comments, _, calls = inventory
    result = delegation.named_reference_inventory(api, SHA, payload['comment'])
    assert result == {'status': 'ACTIVE_REFERENCE_INVENTORY', 'number': TARGET,
                      'main_sha': SHA, 'comment_id': payload['comment']['id'],
                      'authorization_verified': False, 'destruction_enabled': False,
                      'objects': 78, 'comments': 48, 'native_children': 0,
                      'inventory_sha256': core.fingerprint([(r, comments.get(r['number'], []), []) for r in rows]),
                      'references': [{'number': n, 'comment_id': cid,
                                      'body_sha256': core.sha256(body.encode())}
                                     for n, cid, body in [(100, None, rows[0]['body']),
                                                          (100, 10100, comments[100][0]['body']),
                                                          (177, None, rows[-1]['body'])]]}
    assert len(calls) == 103 and api.remaining == 197
    assert calls.count(OPEN + '1') == 2
    assert sum('/comments?' in p and p != COMMAND for p in calls) == 96
    assert calls[:3] == [REF, COMMAND, ''] and calls[-2:] == [COMMAND, REF]
    assert b'Synthetic' not in core.encode(result)
    # The receipt is deliberately not a writer review; normal guard still refuses.
    with pytest.raises(core.Refusal, match='active incoming reference'):
        core.active_reference_guard(api, TARGET)
    with pytest.raises(core.Refusal, match='unknown or missing plan field'):
        core.active_reference_guard(api, TARGET, review=result, current=SHA)


@pytest.mark.parametrize('case,reason', [
    ('native', 'active incoming reference'), ('missing_native', 'active relation metadata missing'),
    ('count', 'active reference pagination drift'), ('duplicates', 'active reference pagination drift'),
    ('private', 'flow public repository not attested'), ('main', 'main changed'),
    ('comment', 'delegated comment drift'), ('budget', 'active reference budget insufficient'),
    ('too_many', 'active reference inventory limit or duplicate'),
])
def test_inventory_refuses_incomplete_or_untrusted(case, reason, inventory):
    api, payload, rows, comments, paths, _ = inventory
    if case == 'native': rows[0]['sub_issues_summary']['total'] = 1
    elif case == 'missing_native': del rows[0]['sub_issues_summary']
    elif case == 'count': rows[0]['comments'] = 2
    elif case == 'duplicates': rows.append(deepcopy(rows[0]))
    elif case == 'private': paths['']['private'] = True
    elif case == 'main': paths[REF]['object']['sha'] = 'b' * 40
    elif case == 'comment':
        paths[COMMAND] = [{**payload['comment'], 'body': 'changed'}]
    elif case == 'budget': api.remaining = 50
    elif case == 'too_many':
        rows[0]['comments'] = 101
        comments[100] = [{'id': 100000+i, 'body': '#8542'} for i in range(101)]
    with pytest.raises(core.Refusal, match=reason):
        delegation.named_reference_inventory(api, SHA, payload['comment'])
    if case == 'budget': assert api.remaining == 2


@pytest.mark.parametrize('case', ['unrelated', 'reference', 'main', 'command'])
def test_second_observation_and_final_guards_refuse_drift(case, inventory):
    api, payload, rows, _, paths, calls = inventory
    request = api._request
    def changed(method, path, status, payload=None):
        if path == OPEN + '1' and calls.count(path) == 1:
            if case == 'unrelated': rows[3]['body'] = 'Changed unrelated text'
            elif case == 'reference': rows[0]['body'] += ' changed'
            elif case == 'main': paths[REF]['object']['sha'] = 'b' * 40
            elif case == 'command': paths[COMMAND] = [{**paths[COMMAND][0], 'body': 'changed'}]
        return request(method, path, status, payload)
    api._request = changed
    reason = {'unrelated': 'active reference observation drift', 'reference': 'active reference observation drift',
              'main': 'main changed', 'command': 'delegated comment drift'}[case]
    with pytest.raises(core.Refusal, match=reason):
        delegation.named_reference_inventory(api, SHA, payload['comment'])


def test_read_only_port_and_no_staging(inventory, tmp_path, capsys):
    api, payload, _, _, _, _ = inventory
    with pytest.raises(core.Refusal, match='requires read-only port'):
        core.active_reference_inventory(core.WriteAPI('synthetic'), TARGET)
    expected = delegation.named_reference_inventory(api, SHA, payload['comment'])
    with patch.dict(delegation.os.environ, env_for(tmp_path, payload), clear=True), \
         patch.object(delegation.sys, 'argv', ['delegation', 'read-only']), \
         patch.object(core, 'head', return_value=SHA), \
         patch.object(delegation, 'named_reference_inventory', return_value=expected) as audit, \
         patch.object(core, 'ReadOnlyAPI') as read, \
         patch.object(core, 'WriteAPI') as writer, patch.object(core, 'GitStage') as stage:
        assert delegation.main() == 0
        audit.assert_called_once_with(read.return_value, SHA, payload['comment'])
        read.assert_called_once_with('synthetic')
        writer.assert_not_called(); stage.assert_not_called()
    result = core.strict_json(capsys.readouterr().out)
    assert result == expected



@pytest.mark.parametrize('request_data', [{}, {'number': 874}, {'number': '8542'},
                                          {'number': 8542, 'reviewed': True}])
def test_exact_named_scope(tmp_path, request_data):
    with pytest.raises(core.Refusal):
        delegation.comment_request(env_for(tmp_path, event('reference-inventory', request_data)), SHA)


@pytest.mark.parametrize('selector', ['probe', 'flow-purge', 'reference-inventory'])
def test_inventory_wrong_selector_refused(tmp_path, selector):
    payload = event('reference-inventory', {'number': TARGET})
    with patch.dict(delegation.os.environ, env_for(tmp_path, payload), clear=True), \
         patch.object(delegation.sys, 'argv', ['delegation', selector]), \
         patch.object(core, 'head', return_value=SHA), \
         patch.object(core, 'ReadOnlyAPI') as read, patch.object(core, 'WriteAPI') as writer:
        assert delegation.main() == 2
        read.assert_not_called(); writer.assert_not_called()


def test_workflow_same_jobs_guarded_nominal_and_read_only_inventory():
    workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/backlog-compaction.yml').read_text()
    chunks = re.split(r'^  ([a-z][a-z-]+):\n', workflow.split('jobs:\n', 1)[1], flags=re.M)
    jobs = dict(zip(chunks[1::2], chunks[2::2]))
    assert set(jobs) == {'audit', 'stock-preview-scheduled', 'reconcile', 'flow',
                         'flow-compact', 'delegation-probe', 'delegated', 'nightly', 'nightly-probe'}
    for name in ('nightly', 'nightly-probe'):
        assert "github.event_name == 'schedule'" in jobs[name]
        assert 'group: backlog-compaction\n      cancel-in-progress: false' in jobs[name]
        assert 'persist-credentials: false' in jobs[name]
    assert 'permissions:\n      contents: read\n      issues: read' in jobs['nightly-probe']
    assert 'python3 -m scripts.backlog_nightly --probe' in jobs['nightly-probe']
    assert 'contents: write' not in jobs['nightly-probe'] and 'issues: write' not in jobs['nightly-probe']
    assert "vars.BACKLOG_NIGHTLY_ENABLED != 'true'" in jobs['nightly-probe']
    assert "vars.BACKLOG_NIGHTLY_PROBE_ENABLED != 'true'" in jobs['nightly']
    for name in ('stock-preview-scheduled', 'reconcile', 'flow-compact', 'delegated'):
        assert "vars.BACKLOG_NIGHTLY_ENABLED != 'true'" in jobs[name]
        assert "vars.BACKLOG_NIGHTLY_PROBE_ENABLED != 'true'" in jobs[name]
    probe = jobs['delegation-probe']
    assert 'permissions:\n      contents: read\n      issues: read' in probe
    assert '"mode":"reference-inventory"' in probe
    delegated = jobs['delegated']
    assert 'if: >-\n      false &&' in jobs['flow']
    assert 'if: >-\n      false &&' not in delegated
    assert "inputs.mode == 'stock-cycle'" in delegated
    assert 'contains(github.event.comment.body, \'"mode":"stock-cycle"\')' in delegated
    for mode in ('reference-inventory', 'unit-preview', 'probe'):
        assert f'"mode":"{mode}"' not in delegated
        assert f"inputs.mode == '{mode}'" not in delegated
    condition = delegated.split('if: >-\n', 1)[1].split('    concurrency:', 1)[0]
    normalized = ' '.join(condition.split())
    for mode, switch in (
        ('stock-cycle', 'BACKLOG_STOCK_ENABLED'),
        ('flow-purge', 'BACKLOG_FLOW_PURGE_ENABLED'),
        ('stock-purge', 'BACKLOG_STOCK_PURGE_ENABLED'),
    ):
        route = (
            f"(vars.{switch} == 'true' && "
            f"((github.event_name == 'workflow_dispatch' && inputs.mode == '{mode}') || "
            f"(github.event_name == 'issue_comment' && "
            f"contains(github.event.comment.body, '\"mode\":\"{mode}\"'))))"
        )
        assert route in normalized
    for guard in ("github.repository == 'pzia/cifereca'", "github.ref == 'refs/heads/main'",
                  "github.run_attempt == 1", "github.actor == 'pzia'",
                  "github.actor == github.triggering_actor", "github.event.issue.number == 8564",
                  "github.event.issue.state == 'closed'", "!github.event.issue.pull_request",
                  "startsWith(github.event.comment.body, 'BACKLOG-DELEGATED v1')"):
        assert guard in normalized
    assert "permissions:\n      contents: write\n      issues: write" in delegated
    assert "vars.BACKLOG_FLOW_V1_8542_ENABLED != 'true'" in delegated
    assert 'group: backlog-compaction\n      cancel-in-progress: false' in delegated
    nominal = jobs['flow-compact']
    assert "(vars.BACKLOG_FLOW_V1_8542_ENABLED != 'true' &&" in nominal
    assert "vars.BACKLOG_FLOW_CURSOR_ENABLED == 'true'" in nominal
    assert "vars.BACKLOG_FLOW_COMPACTION_ENABLED == 'true'" in nominal
    assert 'group: backlog-compaction\n      cancel-in-progress: false' in nominal
    assert "if: github.event_name == 'workflow_dispatch' && inputs.mode == 'flow-v1-8542'" in nominal
    assert "inputs.mode == 'flow-cycle'" in nominal
    assert 'BACKLOG_FLOW_APPROVALS: ${{ vars.BACKLOG_FLOW_APPROVALS }}' in nominal
    assert 'python3 scripts/backlog_compaction.py flow-cycle' in nominal
    assert flow.FLOW_CURSOR_WRITES_ENABLED and flow.FLOW_COMPACTION_ENABLED
    assert delegation.DELEGATED_REQUESTS_ENABLED
    assert delegation.DELEGATED_PURGES_ENABLED
    assert core.STOCK_PURGE_ENABLED


def test_successful_multi_page_inventory(inventory):
    api, payload, rows, comments, _, calls = inventory
    rows.extend({'number': i+1000, 'state': 'open', 'body': 'Unrelated',
                 'comments': 0, 'sub_issues_summary': {'total': 0}} for i in range(23))
    comments[100].extend({'id': 100000+i, 'body': 'Unrelated'} for i in range(100))
    rows[0]['comments'] = 101
    result = delegation.named_reference_inventory(api, SHA, payload['comment'])
    assert result['objects'] == 101 and result['comments'] == 148
    assert len(result['references']) == 3
    assert calls.count(OPEN + '2') == 2
    assert calls.count('/issues/100/comments?per_page=100&page=2') == 2
    assert len(calls) == 107


def test_native_other_child_is_observed_not_waived(inventory):
    api, payload, rows, _, _, calls = inventory
    rows[0]['sub_issues_summary']['total'] = 1
    request = api._request
    def other_child(method, path, status, payload=None):
        result = request(method, path, status, payload)
        return [{'number': 9876}] if '/sub_issues?' in path else result
    api._request = other_child
    result = delegation.named_reference_inventory(api, SHA, payload['comment'])
    assert result['native_children'] == 1
    assert calls.count('/issues/100/sub_issues?per_page=100&page=1') == 2


def test_inventory_direct_dispatch_refused():
    with patch.dict(delegation.os.environ, {'GITHUB_EVENT_NAME': 'workflow_dispatch'}, clear=True), \
         patch.object(delegation.sys, 'argv', ['delegation', 'reference-inventory']), \
         patch.object(core, 'head', return_value=SHA), \
         patch.object(core, 'ReadOnlyAPI') as read, patch.object(core, 'WriteAPI') as writer:
        assert delegation.main() == 2
        read.assert_not_called(); writer.assert_not_called()
