import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_sse_priorityworse_acceptance as run


def test_union_statistics_align_identity_and_include_no_evidence_confusions():
    def capture(ids, union, winner, member):
        return dict(ids=np.array(ids),union=np.array(union),winner=np.array(winner),
            family_winners={f:np.array(member) for f in ('L','P','C','R')},
            family_names={f:('no_evidence','one','two') for f in ('L','P','C','R')})
    native=capture([10,20,30],[.2,.8,0.],[0,1,-1],[0,1,-1])
    public=capture([30,10],[.5,.3],[3,0],[1,0])
    result=run.union_statistics(native,public)
    assert result['moments']==pytest.approx(dict(n=2,x=.2,y=.8,xx=.04,yy=.34,xy=.06))
    assert result['family_winner_changed']==1
    assert result['family_confusion'][0][4]==1
    assert result['family_member_winners']['P']['confusion'][0][2]==1
    public['ids'][0]=40
    with pytest.raises(ValueError,match='identity absent'):
        run.union_statistics(native,public)


def test_three_heaviest_stock_versions_start_before_cost_sorted_tasks(monkeypatch):
    monkeypatch.setattr(run,'EXPECTED',{c:dict(timing=dict(native=dict(cpu_seconds=v))) for c,v in [('000725',1),('000001',20),('300750',60)]})
    monkeypatch.setattr(run,'CURRENT',{c:dict(timing=dict(px=dict(cpu_seconds=v),act=dict(cpu_seconds=v+1))) for c,v in [('000725',2),('000001',30),('300750',50)]})
    tasks=run.ordered_tasks(['000001','300750','000725'])
    assert tasks[:3]==[('000725','native'),('000725','px'),('000725','act')]
    assert tasks[3:]==[('300750','native'),('300750','act'),('300750','px'),('000001','act'),('000001','px'),('000001','native')]


def test_pair_changes_cover_old_and_both_new_endpoints():
    member='f16_priorityworse_c'
    def payload(new):
        return dict(edges={member:pd.DataFrame(dict(cancel_order_id=[1],replacement_order_id=[new],cancel_seq=[3]))},primitives={},chains={})
    flags=run.pair_difference_flags(payload(2),payload(4),member,np.array([1,2,4,8]))
    assert flags['配对对象不同'].tolist()==[True,True,True,False]


def test_act_chase_counterfactual_and_residual_close_per_order(monkeypatch):
    column='f76_algo_trend8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935'
    member=column.split('__')[0]
    monkeypatch.setattr(run,'ATTRIBUTION',{'000001':[(column,'act')]})
    def payload(score):
        return dict(ids=np.array([1,2]),scores={member:np.array(score)},base=np.ones(2,bool),buy=np.ones(2,bool),
            sell=np.zeros(2,bool),denominator=2.,edges={},primitives={},chains={},
            flags={f:np.zeros(2,bool) for f in ('public_price_differs_native','public_quantity_differs_native','public_first_time_differs_native')})
    rows,checks=run.decompose_stock('000001',dict(native=payload([.1,.4]),px=payload([.1,.5]),act=payload([.3,.2])))
    by_reason={r['reason']:r for r in rows}
    assert by_reason['act 版追价口径']['signed_contribution']==pytest.approx(-.05)
    assert by_reason['未解释']['signed_contribution']==pytest.approx(.05)
    assert checks[0]['closure_maximum']<1e-15


def test_resume_requires_three_vectors_union_moments_and_selected_attribution():
    rows=[]
    for code in ('000001','000002','000003'):
        for variant in ('native','px','act'):
            row=dict(code=code,variant=variant,status='completed')
            if variant=='act':row['union']=dict(px={},act={})
            rows.append(row)
    rows.pop(4)
    receipt=dict(identity=dict(code_revision='saved-sha'),records=rows)
    selected={'000003':[('column','px')]}
    assert {r['code'] for r in run.reusable_records(receipt,selected)}=={'000001'}
    receipt['attribution_checks']=[dict(code='000003',column='column',version='px')]
    reused=run.reusable_records(receipt,selected)
    assert {r['code'] for r in reused}=={'000001','000003'}
    assert all(r['execution_revision']=='saved-sha' for r in reused)
