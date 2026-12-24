from dataclasses import replace
import pytest
from cifereca.updater_retention import RetentionObject, plan_retention, RetentionPolicyError
NOW=1_000_000
DAY=86400

def row(i, age=DAY+1, **kw):
    return RetentionObject(str(i), 'test', 'unit', str(i), None if age is None else NOW-age, **{'owned_by_updater':True, **kw})

def plan(rows, **kw):
    return plan_retention(rows, now=NOW, strict_24h=True, **kw)

def test_7_young():
    assert plan([row(i, i) for i in range(7)])['candidates']==0

def test_no_minimum_at_boundary():
    assert plan([row(i, DAY+i) for i in range(7)])['candidates']==7

def test_active_old_kept():
    assert plan([row(0, active=True), row(1)])['candidates']==1

def test_17_orphan_edges_from_expired_history():
    p=plan([row(i,references=(f'missing-{i}',)) for i in range(17)])
    assert p['candidates']==17 and p['safe_to_apply'] is False

@pytest.mark.parametrize('root',[row(0,0),row(0,active=True),row(0,pinned=True),row(0,None),row(0,owned_by_updater=False),row(0,-1)])
def test_live_or_unknown_missing_edge_blocks(root):
    p=plan([replace(root,references=('missing',)),row(1)])
    assert p['candidates']==0 and p['blockers']==['incomplete_reference_graph']

def test_transitive_missing_edge_blocks():
    p=plan([row(0,active=True,references=('1',)),row(1,references=('2',)),row(2,references=('missing',)),row(3)])
    assert p['candidates']==0

def test_unreachable_cycle_expires():
    assert plan([row(0,references=('1',)),row(1,references=('0',))])['candidates']==2

def test_active_cycle_kept():
    assert plan([row(0,active=True,references=('1',)),row(1,references=('0',)),row(2)])['candidates']==1

def test_atomic_generation():
    p=plan([row(0,active=True),replace(row(1,references=('missing',)),generation='0'),row(2)])
    assert p['candidates']==0

def test_legacy_defaults_unchanged():
    assert plan_retention([row(i) for i in range(7)],now=NOW)['candidates']==5
    assert plan_retention([row(0,references=('missing',)),row(1),row(2)],now=NOW)['candidates']==0

def test_validation():
    with pytest.raises(RetentionPolicyError): plan_retention([row(0)],now=NOW,strict_24h=1)
    with pytest.raises(RetentionPolicyError): plan([row(0),row(0)])
