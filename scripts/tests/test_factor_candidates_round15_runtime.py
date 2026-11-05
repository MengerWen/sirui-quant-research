from datetime import datetime
import importlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

REPO=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(REPO/'scripts'),str(REPO/'lv2_snapshot_workspace/src')]
import factor_candidates_round15_runtime as runtime


@pytest.fixture
def authorized(tmp_path,monkeypatch):
    path=tmp_path/'authorization.json'
    value=dict(task_id=runtime.TASK,runtime_date=runtime.DAY,user_quote=runtime.QUOTE,
        root=runtime.ROOT,guard_policy='off')
    path.write_text(json.dumps(dict(opening_window_authorization=value)),encoding='utf-8')
    monkeypatch.setattr(runtime,'POLICY',path)
    monkeypatch.setattr(runtime,'host_identity',lambda:(1007,'/home/wangly','published'))
    monkeypatch.setattr(runtime.window,'now_beijing',lambda:datetime.fromisoformat('2026-11-05T08:55:00+08:00'))
    monkeypatch.delenv(runtime.ENV,raising=False)
    args=SimpleNamespace(root=runtime.ROOT,revision='published',stage='gate',opening_window_exemption=True)
    yield args,path
    runtime.restore()


def bindings():
    return {name:importlib.import_module(name).seconds_until_allowed for name in runtime.MODULES}


def test_selected_task_can_query_in_window_and_restores_all_call_sites(authorized):
    args,_=authorized
    before=bindings();now=runtime.window.now_beijing()
    assert all(fn(now)>0 for fn in before.values())
    import factor_candidates_round10_support as guard
    from snapshot import bounded_page_io as pages
    identity,slot=guard.identity,pages.query_slot
    with pytest.raises(RuntimeError,match='operation stopped'):
        with runtime.authorization(args) as audit:
            assert audit['task_id']==runtime.TASK and audit['factor_information_cutoff_unchanged']
            assert all(fn(now,query_budget_seconds=120)==0 for fn in bindings().values())
            assert pages.query_slot is slot and guard.identity is identity
            assert pages.MAX_PAGE_BYTES==64<<20 and pages.QUERY_TIMEOUT_SECONDS==120
            assert runtime.authorized_wait(datetime.fromisoformat('2026-11-06T08:55:00+08:00'))>0
            assert json.loads(os.environ[runtime.ENV])['policy_sha256']==audit['policy_sha256']
            raise RuntimeError('operation stopped')
    assert bindings()==before and runtime.current() is None and runtime.ENV not in os.environ


@pytest.mark.parametrize('key,value',[('root',runtime.ROOT+'/../batch3b'),('revision','different'),('stage','benchmark')])
def test_scope_revision_and_entry_are_bound_to_the_authorized_task(authorized,key,value):
    args,_=authorized;setattr(args,key,value);before=bindings()
    with pytest.raises(ValueError):
        with runtime.authorization(args):pytest.fail('unauthorized entry ran')
    assert bindings()==before and runtime.ENV not in os.environ


def test_default_entry_keeps_the_quiet_window_and_does_not_forward_stale_receipts(authorized,monkeypatch):
    args,_=authorized;args.opening_window_exemption=False
    before=bindings();monkeypatch.setenv(runtime.ENV,'stale')
    with runtime.authorization(args) as audit:
        assert audit is None and bindings()==before and runtime.ENV not in os.environ
    assert os.environ[runtime.ENV]=='stale'


def test_spawn_handoff_checks_the_published_receipt_before_querying(authorized,monkeypatch):
    args,path=authorized;before=bindings()
    with runtime.authorization(args):receipt=os.environ[runtime.ENV]
    monkeypatch.setenv(runtime.ENV,receipt)
    monkeypatch.setattr(runtime.mp,'current_process',lambda:SimpleNamespace(name='SpawnProcess-1'))
    assert runtime.inherited()['root']==runtime.ROOT
    assert all(fn(runtime.window.now_beijing())==0 for fn in bindings().values())
    runtime.restore();assert bindings()==before
    path.write_text(path.read_text(encoding='utf-8')+' ',encoding='utf-8')
    with pytest.raises(ValueError,match='handoff bytes changed'):runtime.inherited()
    assert bindings()==before


@pytest.mark.parametrize('identity',[(1005,'/home/wenjie','published'),(1007,'/home/other','published'),(1007,'/home/wangly','unpublished')])
def test_account_and_running_version_must_match(authorized,monkeypatch,identity):
    args,_=authorized;monkeypatch.setattr(runtime,'host_identity',lambda:identity)
    with pytest.raises(ValueError,match='account or published revision'):
        with runtime.authorization(args):pytest.fail('wrong execution identity ran')


def test_authorization_does_not_extend_to_another_runtime_date(authorized,monkeypatch):
    args,_=authorized
    monkeypatch.setattr(runtime.window,'now_beijing',lambda:datetime.fromisoformat('2026-11-06T08:55:00+08:00'))
    with pytest.raises(ValueError,match='runtime date'):
        with runtime.authorization(args):pytest.fail('another runtime date ran')
