from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import sse_visible_acceptance_diagnostics as audit


def test_data_rejection_records_missing_references_and_window(monkeypatch):
    import snapshot.replay.options as options
    def reject(*args,**kwargs):
        raise ValueError('corrected replay has unknown order references')
    monkeypatch.setattr(options,'validate_replay_plan',reject)
    raw = [pd.DataFrame({'order_id':[1]}),
        pd.DataFrame({'bid_id':[7,8],'ask_id':[1,1],
            'data_time':['2026-06-30 09:30:00.520','2026-06-30 09:35:01']}),pd.DataFrame()]
    with pytest.raises(audit.UnavailableStockDay) as caught:
        audit.validate_stock_day(raw,pd.DataFrame(),SimpleNamespace(diagnostics={}),None,'2026-06-30')
    evidence = caught.value.evidence
    assert evidence['missing_order_ids'] == [7,8]
    assert evidence['missing_trade_rows'] == 2
    assert evidence['missing_trade_rows_in_window'] == 1


def test_programming_error_is_never_classified_as_unavailable(monkeypatch):
    import snapshot.replay.options as options
    def reject(*args,**kwargs):
        raise ValueError('corrected replay source identity differs from its matching plan')
    monkeypatch.setattr(options,'validate_replay_plan',reject)
    with pytest.raises(ValueError,match='source identity'):
        audit.validate_stock_day([],None,None,None,'2026-06-30')


def test_queue_sensitivity_changes_quantity_only_and_restores_default():
    from algobench import formal_impacts as impacts
    frame = pd.DataFrame(dict(action_order_id=[1,2,3],action_side=['B']*3,
        price_tick=[101]*3,qty=[100]*3,best_bid_tick_pre=[100]*3,best_ask_tick_pre=[102]*3,
        bid_depth_topn_pre=[100]*3,ask_depth_topn_pre=[100]*3,etype=['order']*3,ord_type=['L']*3))
    facts = pd.DataFrame(dict(order_id=[1,2,3],initial_quantity=[100,40,0],
        has_add=[False,True,True])).set_index('order_id')
    original = frame.copy(deep=True)
    _, native = impacts._queue_dilution_arrays(frame)
    rows = []
    with audit.queue_residual_only(facts,rows):
        _, changed = impacts._queue_dilution_arrays(frame)
        assert np.array_equal(changed,np.array([0.,60./160.,.5]))
        assert impacts._queue_dilution(frame.iloc[0]) == ('',0.)
        impacts._queue_dilution_arrays(frame)
    pd.testing.assert_frame_equal(frame,original,check_exact=True)
    assert np.array_equal(impacts._queue_dilution_arrays(frame)[1],native)
    assert {r['category']:r['events'] for r in rows if r['side']=='B'} == {
        'fully_immediate':1,'partial_then_rest':1,'passive':1,'other_unrested':0}
    assert sum(r['events'] for r in rows)==3


def test_public_dm_rebuilds_values_after_hidden_type_mutation(monkeypatch):
    import run_sse_visible_v3_acceptance as common
    import algobench.depth_match_factors as dm
    calls = []
    def aggregate(frame, *, collect_diagnostics):
        assert collect_diagnostics
        calls.append(frame.copy())
        return {'dm':float(frame.A.sum())},{}
    monkeypatch.setattr(dm,'aggregate_depth_match',aggregate)
    book = pd.DataFrame(dict(order_key=['2026-06-30:300577:1:2'],A=[1],D1=[100],D2=[0],p1=[101]))
    facts = pd.DataFrame([dict(order_id=2,quantity=100,first_time='2026-06-30 09:30:00',
        initial_quantity=100,has_add=False,complete=True,execution_price=101)]).set_index('order_id')
    events = pd.DataFrame(dict(etype=['trade'],ord_type=['M'],order_id=[0],bid_id=[2],ask_id=[1],
        seq=[3],qty=[100]))
    before = common.public_depth_projection(book,events,facts)[0]
    events['ord_type'] = 'UNPUBLISHED'
    after = common.public_depth_projection(book,events,facts)[0]
    assert before == after and len(calls) == 2
    pd.testing.assert_frame_equal(calls[0],calls[1],check_exact=True)


def test_full_market_receipt_uses_bounded_verified_shards(tmp_path):
    import run_sse_visible_substitution_acceptance as run
    records=[dict(code=f'{i:06}',value=i) for i in range(130)]
    path=tmp_path/'full.json.gz'
    run.save_acceptance_receipt(path,dict(identity={'version':1},records=records))
    header=run.read_receipt(path)
    assert [r['records'] for r in header['record_shards']]==[64,64,2]
    assert run.read_acceptance_receipt(path)['records']==records
    first=tmp_path/header['record_shards'][0]['path']
    first.write_bytes(b'changed')
    with pytest.raises(ValueError,match='哈希'):
        run.read_acceptance_receipt(path)
