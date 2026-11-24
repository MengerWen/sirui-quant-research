from dataclasses import replace
import pandas as pd
import pytest

from algobench import formal_f40_stages as module
from algobench import formal_f40_streaming as streaming
from algobench.formal_f40_execution import F40Execution,f40_execution,current_f40_execution
from snapshot import resource_ledger
from snapshot.resource_ledger import ResourceLedger


@pytest.mark.parametrize('release_slots', [0, 3])
def test_large_f40_graph_can_borrow_released_slots_without_leaving_admission_pending(
        tmp_path, monkeypatch, release_slots):
    from types import SimpleNamespace

    ledger = ResourceLedger(str(tmp_path/'cpu'), 5, 1024)
    execution = F40Execution(matching_compute_ledger=ledger)
    active = [ledger.acquire(1) for _ in range(5)]
    monkeypatch.setattr(resource_ledger, 'scope_memory_headroom', lambda **_: 1024)
    now = 0.

    def finish_stocks(_):
        nonlocal now
        now = .75 if not release_slots else .025
        for _ in range(release_slots):
            active.pop().release()
        assert ledger.acquire(1, label='next-stock') is None

    monkeypatch.setattr(streaming, 'time', SimpleNamespace(monotonic=lambda: now, sleep=finish_stocks))
    try:
        assert streaming._borrow_f40_workers(execution, 'ordinary-graph', 100) is None
        lease = streaming._borrow_f40_workers(execution, 'large-graph', 100, prioritize=True)
        if release_slots:
            with lease:
                assert lease.slots == release_slots
                assert ledger.snapshot()['active_slots'] == 5
        else:
            assert lease is None
        assert 'child_admission' not in ledger.snapshot()
    finally:
        for stock in active:
            stock.release()
    assert ledger.snapshot()['active_slots'] == 0


@pytest.mark.parametrize('fail',[False,True])
def test_independent_sides_share_bounded_slots_and_release_on_worker_failure(tmp_path,monkeypatch,fail):
    ledger=ResourceLedger(str(tmp_path/'cpu'),2,1024)
    left,right=pd.DataFrame(index=range(2000)),pd.DataFrame(index=range(2000))
    monkeypatch.setattr(module,'_f40_side_groups',lambda *a:[('B','orders'),('S','orders')])
    original=module._match_f40_sources
    def dispatch(episodes,orders,parameters,**kwargs):
        if current_f40_execution().matching_max_side_workers==2:
            return original(episodes,orders,parameters,**kwargs)
        assert ledger.snapshot()['active_slots']==2
        if fail and episodes=='B':raise RuntimeError('side failed')
        matches=pd.DataFrame(dict(episode_end_seq=[1 if episodes=='B' else 2],
            replacement_submit_seq=[5],replacement_order_id=[10 if episodes=='B' else 20]))
        return matches,dict(candidates=3,retained_candidates=2,
            positive_candidate_degree_by_side=[episodes],positive_candidate_margin_by_side=[episodes])
    monkeypatch.setattr(module,'_match_f40_sources',dispatch)
    base=ledger.acquire(1,label='stock')
    with base,f40_execution(F40Execution(matching_compute_ledger=ledger,matching_max_side_workers=2)):
        if fail:
            with pytest.raises(RuntimeError,match='side failed'):dispatch(left,right,None,raw_units_per_tick=1.)
        else:
            matches,counts=dispatch(left,right,None,raw_units_per_tick=1.)
            assert matches.replacement_order_id.tolist()==[10,20]
            assert counts==dict(candidates=6,retained_candidates=4,
                positive_candidate_degree_by_side=['B','S'],positive_candidate_margin_by_side=['B','S'])
        assert ledger.snapshot()['active_slots']==1
    assert ledger.snapshot()['active_slots']==0 and ledger.snapshot()['peak_slots']==2


def test_side_parallel_matching_preserves_all_selected_edges_and_scientific_counts(tmp_path,monkeypatch):
    pytest.importorskip('numba')
    from test_f40_streaming_matching import graph_case
    episodes,orders,parameters=graph_case(300,tied=True)
    second_episodes,second_orders=episodes.copy(),orders.copy()
    second_episodes['side']=second_orders['side']='S'
    for frame,names in ((second_episodes,('episode_id','order_id')),(second_orders,('order_id',))):
        for name in names:frame[name]+=10000
    episodes=pd.concat([episodes,second_episodes],ignore_index=True)
    orders=pd.concat([orders,second_orders],ignore_index=True)
    expected,expected_counts=module.match_f40_sources(episodes,orders,parameters,raw_units_per_tick=1.)
    monkeypatch.setattr(module,'_SIDE_PARALLEL_MIN_PAIRS',0)
    ledger=ResourceLedger(str(tmp_path/'cpu'),16,64*1024**3)
    with ledger.acquire(1),f40_execution(F40Execution(matching_compute_ledger=ledger,matching_max_side_workers=2)):
        actual,counts=module.match_f40_sources(episodes,orders,parameters,raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual,expected,check_exact=True)
    assert counts==expected_counts and ledger.snapshot()['active_slots']==0
    assert ledger.snapshot()['peak_slots']==2
