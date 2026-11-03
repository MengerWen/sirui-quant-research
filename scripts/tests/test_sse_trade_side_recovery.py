from dataclasses import replace
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import _bootstrap

import pandas as pd
import pytest

from snapshot.scheduler import CodeDayInput
from algobench import sse_trade_side_recovery as recovery
from algobench.formal_model328_manifest import content_hash


def sample():
    order=pd.DataFrame(dict(seq=[1,5,7],channel_no=[1]*3,code=['600000']*3,
        order_id=[900,100,50],side=['S','B','S'],qty=[100]*3,price=[10.]*3,
        data_time=['2026-07-13 09:30:00']*3,ord_type=['A']*3))
    trade=pd.DataFrame(dict(seq=[2,6,8],channel_no=[1]*3,code=['600000']*3,
        bid_id=[100,100,100],ask_id=[900,50,50],side=['NULL']*3,qty=[1]*3,
        price=[10.]*3,data_time=['2026-07-13 09:30:00']*3))
    cancel=pd.DataFrame(columns=['seq','channel_no','code','order_id','side','qty','data_time'])
    return CodeDayInput(date='2026-07-13',code='600000',order=order,trade=trade,cancel=cancel)


def policy():
    value=dict(schema_version='sse-trade-side-recovery-policy-v1',policy=recovery.POLICY,
        allowed_dates=list(recovery.DATES),algorithm_sha256=recovery.algorithm_sha256(),
        requires_all_source_sides_missing=True,normal_validation=dict(status='accepted',date='2026-07-15',
            stocks_expected=2307,stocks_checked=2307,trades=100000,mismatches=0,unresolved=0,
            source_missing=0,universe_sha256='a'*64))
    value['content_sha256']=content_hash(value)
    return value


def test_native_a_witness_handles_id_reversals_and_auction():
    item=sample()
    assert recovery.derive_trade_directions(item.order,item.trade).tolist()==['B','S','N']


def test_recovery_preserves_raw_source_and_binds_original_input_and_policy():
    item=sample();original=item.trade.copy(deep=True);p=recovery.validate_policy(policy())
    fixed=recovery.recover_stock(item,p)
    assert fixed.trade.side.tolist()==['B','S','N']
    pd.testing.assert_frame_equal(item.trade,original)
    assert fixed.order is item.order and fixed.cancel is item.cancel
    marker=fixed.trade.attrs[recovery.MARKER]
    assert marker['original_input_sha256']==recovery.source_input_identity(item)
    assert marker['policy_content_sha256']==p['content_sha256'] and marker['recovered_rows']==3
    with pytest.raises(ValueError,match='重复'):recovery.recover_stock(fixed,p)


@pytest.mark.parametrize('change',['unknown','channel','conflict'])
def test_ambiguous_or_conflicting_native_legs_fail(change):
    item=sample();order=item.order.copy();trade=item.trade.copy()
    if change=='unknown':trade.loc[0,['bid_id','ask_id']]=[777,888]
    if change=='channel':trade.loc[0,'channel_no']=2
    if change=='conflict':order.loc[0,'side']='B'
    with pytest.raises(ValueError):recovery.derive_trade_directions(order,trade)


def test_source_values_and_date_allowlist_cannot_be_overridden():
    item=sample();item.trade.loc[0,'side']='B'
    with pytest.raises(ValueError,match='非空源字段'):recovery.recover_stock(item,policy())
    assert item.trade.loc[0,'side']=='B'
    with pytest.raises(ValueError,match='仅限'):recovery.recover_stock(replace(item,date='2026-07-15'),policy())


def test_normal_day_comparison_reports_every_source_disagreement():
    from validate_sse_trade_side_recovery import compare_stock
    fixed=recovery.recover_stock(sample(),policy())
    assert compare_stock(fixed)['mismatches']==0
    fixed.trade.loc[0,'side']='S'
    assert compare_stock(fixed)['mismatches']==1


@pytest.mark.parametrize('change',['mismatch','incomplete','algorithm'])
def test_policy_requires_complete_same_algorithm_reference(change):
    value=policy()
    if change=='mismatch':value['normal_validation']['mismatches']=1
    if change=='incomplete':value['normal_validation']['stocks_checked']-=1
    if change=='algorithm':value['algorithm_sha256']='b'*64
    value['content_sha256']=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    with pytest.raises(ValueError,match='完整正常日'):recovery.validate_policy(value)
