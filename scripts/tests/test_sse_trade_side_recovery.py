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


def test_production_identity_preserves_normal_input_and_binds_recovery():
    from dataclasses import dataclass,asdict
    import run_sse_public340_factor_production as production
    from algobench.formal_exactness import frame_exactness_identity
    from algobench.formal_sse_clock_stream import stock_clock_part
    @dataclass
    class Phase:
        excluded:bool=False
    item=sample();phase=Phase()
    expected=content_hash(dict(date=item.date,code=item.code,phase=asdict(phase),
        frames={name:frame_exactness_identity(getattr(item,name)) for name in production.FIELDS}))
    assert production.stock_input_identity(item,phase)==expected
    original=iter([item])
    assert production.recovered_inputs(original,{}) is original
    fixed=next(production.recovered_inputs(iter([item]),dict(trade_side_recovery=dict(policy=policy()))))
    clock=stock_clock_part(fixed)
    assert clock['source']==stock_clock_part(recovery.recover_stock(item,policy()))['source']
    assert clock['source']!=stock_clock_part(item)['source']
    before=production.stock_input_identity(fixed,phase)
    fixed.trade.attrs[recovery.MARKER]['policy_content_sha256']='changed'
    assert production.stock_input_identity(fixed,phase)!=before


def test_production_policy_rejects_normal_dates_and_old_clock(tmp_path):
    import json
    from types import SimpleNamespace
    import run_sse_public340_factor_production as production
    path=tmp_path/'policy.json';path.write_text(json.dumps(policy()))
    accepted=production.trade_side_recovery(path,list(recovery.DATES))
    assert accepted['policy']==policy() and len(accepted['sha256'])==64
    with pytest.raises(ValueError,match='独立追加'):
        production.trade_side_recovery(path,['2026-07-15'])
    args=SimpleNamespace(hot=tmp_path/'hot',clock_root=None)
    directory=args.hot/'clocks'/recovery.DATES[0];directory.mkdir(parents=True)
    (directory/'clock.json').write_text(json.dumps(dict(date=recovery.DATES[0],indices={})))
    with pytest.raises(ValueError,match='时钟与成交方向'):
        production.ensure_clock(args,dict(trade_side_recovery=accepted),recovery.DATES[0])


def test_recovered_descriptor_cannot_be_reused_with_another_policy():
    from types import SimpleNamespace
    from inspect_sse_factor_admission import day_identity,checked_descriptor,SCHEMA
    day=recovery.DATES[0]
    preflight=dict(runtime_sha256='runtime',manifest={'scope_sha256':'scope'},
        members={day:['600000']},phase_catalog_sha256='phase',incremental_inputs={},
        trade_side_recovery=dict(policy=policy()))
    expected=day_identity(SimpleNamespace(expected_revision='a'*40),preflight,day)
    value=dict(schema_version=SCHEMA,identity=expected,date=day,
        stocks=[dict(code='600000',status='excluded',input_rows=0,candidate_edges=0,
            f40_maximum_side_edges=0,f40_retained_candidates=0)],
        factor_production_accepted=False,parameters_reestimated=False,raw_three_tables_persisted=False)
    value['content_sha256']=content_hash(value)
    assert checked_descriptor(value,expected,['600000']) is value
    with pytest.raises(ValueError):
        checked_descriptor(value,{**expected,'trade_side_recovery':{}},['600000'])


def test_complete_channel_clock_and_stock_input_share_recovered_directions(tmp_path,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    import run_sse_public340_factor_production as production
    from algobench.formal_sse_clock_stream import clock_source_identity, stock_clock_part
    items=[]
    for channel in range(1,7):
        item=sample();code=f'60000{channel}'
        for frame in (item.order,item.trade,item.cancel):
            frame['channel_no']=channel;frame['code']=code
        items.append(replace(item,code=code))
    def read(plan,**kwargs):
        assert 'side' in plan.columns_by_table['order']
        assert plan.data_time_upper_bound=='2026-07-13 09:35:00'
        return iter(items)
    monkeypatch.setattr(production,'context_plan',lambda day:SimpleNamespace(codes=[i.code for i in items]))
    monkeypatch.setattr(production,'iter_raw_day_by_code',read)
    monkeypatch.setattr(production,'publication',lambda:None)
    monkeypatch.setattr(production,'publish_file',lambda *a,**k:None)
    monkeypatch.setattr(production,'counter',lambda:{})
    monkeypatch.setattr(production,'delta',lambda *a:{})
    args=SimpleNamespace(hot=tmp_path/'hot',output=tmp_path/'out',clock_root=None)
    p=dict(path='policy.json',sha256='a'*64,policy=policy())
    proof=production.ensure_clock(args,dict(trade_side_recovery=p),'2026-07-13')
    assert len(proof['indices'])==6 and proof['trade_side_recovery']==p
    for item in items:
        fixed=recovery.recover_stock(item,p['policy'])
        assert proof['stock_sources'][item.code]==clock_source_identity(fixed)
        assert item.trade.side.tolist()==['NULL']*3
    monkeypatch.setattr(production, 'observed_stock_clock_part', stock_clock_part)
    batched_args = SimpleNamespace(hot=tmp_path/'batched', output=args.output, clock_root=None)
    with ThreadPoolExecutor(max_workers=2) as workers:
        shared = production.SharedCompute(workers, workers=6, memory_bytes=512*1024**2)
        batched = production.ensure_clock(batched_args, dict(trade_side_recovery=p,
            resources={'clock_stock_batch_size': 2}), '2026-07-13', shared)
    assert batched['phases']['stock_tasks'] == 3 and proof['phases']['stock_tasks'] == 6
    assert batched['content_sha256'] == proof['content_sha256']
    assert {key: row['identity'] for key, row in batched['indices'].items()} == {
        key: row['identity'] for key, row in proof['indices'].items()}
