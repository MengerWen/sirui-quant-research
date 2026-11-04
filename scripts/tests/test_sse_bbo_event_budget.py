from types import SimpleNamespace
from dataclasses import replace,fields
import json
import os

import pytest
import pandas as pd
import numpy as np

import recover_sse_bbo_grid as recovery
from snapshot.resource_ledger import ResourceLedger


@pytest.mark.parametrize('fails', [False, True])
def test_event_workers_share_parent_budget_and_release_after_call(tmp_path, monkeypatch, fails):
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 80 * 1024**3)
    parent = ledger.acquire(1, 73419580000, label='probe-parent')
    def calculate(source, task, args):
        state = ledger.snapshot()
        assert state['active_slots'] == 16
        assert state['reserved_bytes'] == 85499175520
        if fails:
            raise RuntimeError('candidate failure')
        return 'complete'
    monkeypatch.setattr(recovery, '_bounded_side', calculate)
    with parent:
        if fails:
            with pytest.raises(RuntimeError, match='candidate failure'):
                recovery.bounded_side({'resource_ledger': ledger}, (1, 1), SimpleNamespace(event_workers=16))
        else:
            assert recovery.bounded_side({'resource_ledger': ledger}, (1, 1), SimpleNamespace(event_workers=16)) == 'complete'
        assert ledger.snapshot()['active_slots'] == 1
        assert ledger.snapshot()['reserved_bytes'] == 73419580000
    assert ledger.snapshot()['active_slots'] == 0


def test_busy_parent_budget_rejects_event_dispatch(tmp_path, monkeypatch):
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 80 * 1024**3)
    def calculate(*args):
        pytest.fail('unadmitted event calculation')
    monkeypatch.setattr(recovery, '_bounded_side', calculate)
    with ledger.acquire(2, 73419580000, label='occupied'):
        with pytest.raises(MemoryError, match='worker'):
            recovery.bounded_side({'resource_ledger': ledger}, (1, 1), SimpleNamespace(event_workers=16))


@pytest.mark.parametrize('fails',[False,True])
def test_parallel_windows_and_event_queues_share_sixteen_slots_and_release(tmp_path,monkeypatch,fails):
    ledger=ResourceLedger(str(tmp_path/'ledger'),16,80*1024**3)
    args=SimpleNamespace(event_workers=8,window_workers=8,buffered_events=True,parallel_event_dispatch=True)
    def calculate(*unused):
        state=ledger.snapshot()
        assert state['active_slots']==16
        assert state['reserved_bytes']==73419580000+6*1024**3
        if fails:raise RuntimeError('parallel-window-failure')
        return 'complete'
    monkeypatch.setattr(recovery,'_bounded_side',calculate)
    with ledger.acquire(1,73419580000,label='parent'):
        if fails:
            with pytest.raises(RuntimeError,match='parallel-window-failure'):
                recovery.bounded_side({'resource_ledger':ledger},(1,1),args)
        else:
            assert recovery.bounded_side({'resource_ledger':ledger},(1,1),args)=='complete'
        assert ledger.snapshot()['active_slots']==1
        assert ledger.snapshot()['reserved_bytes']==73419580000


@pytest.mark.parametrize('events,windows,buffered,parallel',[(9,8,True,True),(8,8,False,False),(2,8,True,True)])
def test_parallel_admission_rejects_oversubscription_and_missing_owner_queues(events,windows,buffered,parallel):
    with pytest.raises(ValueError):
        recovery.execution_resources(SimpleNamespace(event_workers=events,window_workers=windows,
            buffered_events=buffered,parallel_event_dispatch=parallel))


@pytest.mark.parametrize('own',[False,True])
def test_recovery_threaded_side_preserves_complete_source_matching_and_counts(tmp_path,own):
    from test_recover_sse_bbo_exclusive import (_store,_artifacts,_ts,PARAMS,PairReductionPlan,
        plan_pair_execution,PAIR_REDUCER_STREAM_COLUMNS,PairCandidateBatchConfig,
        build_pair_stock_context,PairShardExecution)
    lifecycle,prestate,store,_=_store(tmp_path,replacements=9,include_groups=True)
    lifecycle['terminal_ts']=_ts(100)
    prestate=pd.concat([pd.DataFrame(dict(seq=[5,6],event_leg=['order']*2,
        action_order_id=[999,998],spread_ticks_pre=[200.]*2)),prestate],ignore_index=True)
    prestate['event_pos']=np.arange(len(prestate));prestate['channel_no']=2014
    prestate['ts']=[_ts(int(value)) for value in prestate.seq]
    prestate['best_bid_tick_pre']=[9900.,9950.,9950.,9950.]
    prestate['best_ask_tick_pre']=[10400.,10400.,10450.,10450.]
    plan=PairReductionPlan.from_parameter_specs([('best_quote_response',replace(PARAMS,
        contract_version=2,lambda42=.001,matching='match_global1to1',registered_logic=
        'best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo'))])
    context=_artifacts(lifecycle,prestate,store)
    context=replace(context,pair_stock_context=build_pair_stock_context(context,include_responses=True))
    kwargs=dict(execution=plan_pair_execution(phase='score',train_artifact_mode='sufficient',
        pair_scoring_mode='stream',has_active_pair_specs=True),pair_scoring_mode='stream',
        pair_candidate_staging_path=None,date=context.date,code=context.code,max_wall_seconds=3.11,
        projected_columns=PAIR_REDUCER_STREAM_COLUMNS,compute_logical_fingerprint=False,
        batch_config=PairCandidateBatchConfig(cancel_batch_size=1,max_pairs_per_batch=3))
    ledger=ResourceLedger(str(tmp_path/'ledger'),16,16*1024**3)
    settings=PairShardExecution(enabled=True,ledger=ledger,
        bbo_native_build_manifest=os.environ.get('SIRUI_TEST_BBO_NATIVE_BUILD'))
    source,_=recovery.exclusive.complete_side_source(lifecycle,prestate,context,plan,settings,kwargs)
    reference=recovery.sides.run_bbo_side(source,(0,0))
    control=tmp_path/'threaded';control.mkdir()
    (control/'bbo-execution.json').write_text(json.dumps(dict(event_workers=8,range_index_enabled=False)))
    args=SimpleNamespace(grid_side_only=False,control=control,profile_first_bbo_batch=False,
        prefault_grid=False,event_workers=8,window_workers=8,buffered_events=True,
        event_owner_block=128,event_dispatch_batch=8,range_engine='direct',parallel_event_dispatch=True)
    with ledger.acquire(1,1024,label='parent'):
        candidate=recovery.bounded_side(source,(0,0),args)
        assert ledger.snapshot()['active_slots']==1
    pd.testing.assert_frame_equal(candidate['matches'],reference['matches'],check_exact=True)
    np.testing.assert_array_equal(candidate['best_positive'].view(np.uint64),reference['best_positive'].view(np.uint64))
    for name in ('positive_response_candidates','penalty_rejected_candidates','matching_graph_edges','matched_edges'):
        assert candidate['telemetry'][name]==reference['telemetry'][name]
    assert candidate['graph_edges']>0
    for field in fields(reference['stats']):
        if field.name.endswith('_count'):
            assert getattr(candidate['stats'],field.name)==getattr(reference['stats'],field.name)


@pytest.mark.parametrize('fails', [False, True])
def test_construction_affinity_restores_original_mask_after_side_exit(tmp_path, monkeypatch, fails):
    state={'mask':set(range(16))}
    monkeypatch.setattr(recovery.os,'sched_getaffinity',lambda pid:set(state['mask']),raising=False)
    monkeypatch.setattr(recovery.os,'sched_setaffinity',
        lambda pid,mask:state.update(mask=set(mask)),raising=False)
    def calculate(source, task):
        assert state['mask']=={0,1,2,3}
        if fails:
            raise RuntimeError('bounded side failure')
        return 'complete'
    monkeypatch.setattr(recovery.sides,'run_bbo_side',calculate)
    args=SimpleNamespace(grid_side_only=False,control=tmp_path,profile_first_bbo_batch=False,
        construction_cpus='0,1,2,3')
    if fails:
        with pytest.raises(RuntimeError,match='bounded side failure'):
            recovery._bounded_side({},(1,1),args)
    else:
        assert recovery._bounded_side({},(1,1),args)=='complete'
    assert state['mask']==set(range(16))


def test_construction_affinity_rejects_unavailable_cpu_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery.os,'sched_getaffinity',lambda pid:{0,1,2,3},raising=False)
    args=SimpleNamespace(grid_side_only=False,control=tmp_path,profile_first_bbo_batch=False,
        construction_cpus='0,4')
    with pytest.raises(ValueError,match='亲和性'):
        recovery._bounded_side({},(1,1),args)
