"""在认证输入上汇总窗口门槛、价格对象和联合覆盖；不保存逐订单明细。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import ExitStack
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
import algobench.audits.visible_g1 as B
from visible_g1_audit_common import prepare, evaluate
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.audits.server_inputs import ROOT
from algobench.formal_open5m_observation import causal_quote_rows, quote_microprice_spread, grid_from_causal_quote_rows

DAY='2026-06-30'
MODE=None
TARGETS=('f87','f88','f89','f90','f92','f93','f94','f95','f96','f129','f130','f132','f135')


def quote_summary(frame, tick=100.):
    rows=causal_quote_rows(frame)
    if rows.empty:
        return dict(events=0)
    def numeric(name):
        return pd.to_numeric(rows[name],errors='coerce').to_numpy(float,na_value=np.nan)
    bid,ask=numeric('best_bid_tick_pre'),numeric('best_ask_tick_pre')
    _,_,valid=quote_microprice_spread(rows)
    crossed=np.isfinite(bid)&np.isfinite(ask)&(ask<=bid)
    times=pd.to_datetime(rows.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64)
    end=(pd.Timestamp(DAY+' 09:35:00')).value
    duration=np.clip(np.diff(np.r_[times,end])/1e9,0.,1.)
    grid=grid_from_causal_quote_rows(rows,raw_units_per_tick=tick)
    trade=rows.event_leg.astype(str).str.startswith('trade').to_numpy()
    prices=numeric('price_tick')
    return dict(events=len(rows),trade_events=int(trade.sum()),valid_quotes=int(valid.sum()),
        crossed_quotes=int(crossed.sum()),crossed_trade_quotes=int((trade&crossed).sum()),
        invalid_non_crossed_quotes=int((~valid&~crossed).sum()),
        valid_quote_seconds=float(duration[valid].sum()),crossed_quote_seconds=float(duration[crossed].sum()),
        spread_time_coverage=float(duration[valid].sum()/300.),path_coverage=grid.coverage,
        observed_grid_points=int(grid.observed.sum()),valid_grid_changes=int(grid.change_observed.sum()),
        zero_trade_prices=int(np.count_nonzero(trade&(prices==0))))


def actual_trade_rows(frame, trade):
    """反事实只替换成交价格和方向，用于检验原窗口读到了什么对象。"""
    result=frame.copy()
    selected=result.event_leg.astype(str).str.startswith('trade')
    source=trade.set_index('seq')
    result.loc[selected,'price_tick']=np.rint(result.loc[selected,'seq'].map(source.price).to_numpy(float)*10000)
    order=B.TABLES['order'].iloc[B.INDICES['order'].get(str(result.code.iloc[0]),[])].set_index('order_id')
    buy_seq=source.bid_id.map(order.seq)
    sell_seq=source.ask_id.map(order.seq)
    direction=pd.Series(np.sign(buy_seq.to_numpy()-sell_seq.to_numpy()),index=source.index)
    result.loc[selected,'trade_direction']=result.loc[selected,'seq'].map(direction).to_numpy(float)
    return result


def sample_worker(code):
    import algobench.formal_engine as engine
    import algobench.formal_window_states_v2 as states
    import algobench.algorithm_purpose_factors as purposes
    begin,cpu=time.perf_counter(),time.process_time()
    raw_trade=B.TABLES['trade'].iloc[B.INDICES['trade'].get(code,[])]
    outputs={}
    masks={}
    for variant in ('original','v2'):
        captured={}
        original_states=states.build_window_states_v2
        original_purpose=purposes._reduce_purposes_v2
        original_context=engine.build_order_context_matrix
        def window(frame,**kwargs):
            result=original_states(frame,**kwargs)
            corrected=actual_trade_rows(frame,raw_trade)
            actual=original_states(corrected,**kwargs)
            collapsed=causal_quote_rows(frame)
            changed=causal_quote_rows(corrected)
            trade=collapsed.event_leg.astype(str).str.startswith('trade').to_numpy()
            prices=pd.to_numeric(collapsed.price_tick,errors='coerce').to_numpy(float,na_value=np.nan)
            actual_prices=pd.to_numeric(changed.price_tick,errors='coerce').to_numpy(float,na_value=np.nan)
            captured['window']=dict(telemetry=dict(result.telemetry),quotes=quote_summary(frame,kwargs['raw_units_per_tick']),
                states={name:dict(value=float(value),observed=bool(observed)) for name,value,observed in zip(result.ids,result.values,result.coverage)},
                actual_trade_price_counterfactual=dict(telemetry=dict(actual.telemetry),
                    states={name:dict(value=float(value),observed=bool(observed)) for name,value,observed in zip(actual.ids,actual.values,actual.coverage)}),
                trade_action_price_differs_from_T=int(np.count_nonzero(trade&(prices!=actual_prices))))
            return result
        def context(*args,**kwargs):
            result=original_context(*args,**kwargs)
            captured['context']=dict(orders=len(result.order_ids),
                observed_by_context={name:int(result.coverage[:,i].sum()) for i,name in enumerate(result.ids)})
            return result
        def purpose(aggregation,mechanisms,contributions,passive,aggressive,passive_valid,aggressive_valid,refill_valid,withdrawal_valid,window_states,telemetry,**kwargs):
            result=original_purpose(aggregation,mechanisms,contributions,passive,aggressive,passive_valid,aggressive_valid,refill_valid,withdrawal_valid,window_states,telemetry,**kwargs)
            base=aggregation.count_base_mask
            captured['purpose']=dict(telemetry=dict(result.telemetry),base_orders=int(base.sum()),
                union_observed=int(np.count_nonzero(base&mechanisms.observable)),
                refill_observed=int(np.count_nonzero(base&refill_valid)),withdrawal_observed=int(np.count_nonzero(base&withdrawal_valid)),
                joint_observed=int(np.count_nonzero(base&refill_valid&withdrawal_valid)))
            masks[variant]={name:set(aggregation.order_id[mask].tolist()) for name,mask in
                (('base',base),('joint',base&refill_valid&withdrawal_valid),
                 ('passive',base&passive_valid),('aggressive',base&aggressive_valid),
                 ('union',base&mechanisms.observable),('refill',base&refill_valid),('withdrawal',base&withdrawal_valid))}
            return result
        with ExitStack() as stack:
            stack.enter_context(patch.object(states,'build_window_states_v2',window))
            stack.enter_context(patch.object(engine,'build_order_context_matrix',context))
            stack.enter_context(patch.object(purposes,'_reduce_purposes_v2',purpose))
            result=evaluate(code,variant,execution='stream')
        captured['values']={c:v for c,v in zip(B.COLUMNS,result['values']) if c.split('_')[0] in TARGETS}
        captured['wall_seconds']=result['wall_seconds']
        outputs[variant]=captured
    membership={name:dict(removed=len(masks['original'][name]-masks['v2'][name]),
        added=len(masks['v2'][name]-masks['original'][name])) for name in masks['original']}
    passive_counterfactual=dict(new_joint_with_original_passive=len(masks['v2']['joint']&masks['original']['passive']),
        new_joint_without_original_passive=len(masks['v2']['joint']-masks['original']['passive']),
        new_denominator=len(masks['v2']['base']))
    return dict(code=code,variants=outputs,membership_changes=membership,passive_coverage_counterfactual=passive_counterfactual,
        wall_seconds=time.perf_counter()-begin,cpu_seconds=time.process_time()-cpu)


def lightweight_worker(code):
    from algobench.formal_engine import build_shared_artifacts
    from algobench.formal_artifact_graph import Artifact
    from algobench.formal_window_states_v2 import build_window_states_v2
    from algobench.formal_structural_binding import resolve_stock_structural_scales
    begin,cpu=time.perf_counter(),time.process_time()
    raw=[B.TABLES[t].iloc[B.INDICES[t].get(code,[])] for t in ('order','trade','cancel')]
    outputs={}
    scales=resolve_stock_structural_scales(B.ENGINE.structural_parameters,code,date=DAY)
    options=dict(lambda_rv=scales['lambda_rv'],bid_depth_scale=scales['bid_depth_scale'],ask_depth_scale=scales['ask_depth_scale'],raw_units_per_tick=100.)
    visible=B.szse_visible_tables(*raw,day=DAY,capture_price_context=True)
    policy=B.VisibleCandidatePolicy(visible,day=DAY,code=code,metadata=B.METADATA[code],version=2)
    for variant in ('original','pure_no_rest','v2'):
        if variant=='v2':
            tables=(policy.replay_order(visible.order),visible.trade,visible.cancel)
        elif variant=='pure_no_rest':
            order=raw[0].copy()
            pure=order.order_id.isin(policy.pure_ids)
            order.loc[pure,'ord_type']='M'
            order.loc[pure,'price']=0.
            tables=(order,raw[1],raw[2])
        else:tables=raw
        events=B.events_from_tables(*tables,B.CONFIG,continuous_only=False,passthrough_vendor_side=True)
        artifacts=build_shared_artifacts(events,event_replay_mode='fused',window_spec=B.ENGINE.config.window_spec,
            required_artifacts=(Artifact.PRESTATE,Artifact.LIFECYCLE),build_pair_stock_context_on_return=False)
        frame=artifacts.event_prestate
        result=build_window_states_v2(frame,**options)
        actual=build_window_states_v2(actual_trade_rows(frame,raw[1]),**options)
        outputs[variant]=dict(quotes=quote_summary(frame),telemetry=dict(result.telemetry),
            observed=dict(zip(result.ids,result.coverage.tolist())),
            state_values=dict(zip(result.ids,result.values.tolist())),
            actual_trade_price_counterfactual=dict(telemetry=dict(actual.telemetry),observed=dict(zip(actual.ids,actual.coverage.tolist()))))
        if variant=='v2':
            with policy.activate():
                published=build_window_states_v2(frame,**options)
            outputs[variant]['published_observed']=dict(zip(published.ids,published.coverage.tolist()))
            outputs[variant]['published_state_values']=dict(zip(published.ids,published.values.tolist()))
    return dict(code=code,variants=outputs,wall_seconds=time.perf_counter()-begin,cpu_seconds=time.process_time()-cpu)


def additional_day_inventory():
    """只检查已登记来源和旧任务恢复目录，不把掩蔽结果当作认证三表。"""
    from algobench.audits.server_inputs import OLD, RUN
    from algobench.audits.visibility_reuse import LEGACY
    base=OLD.parent
    rows=[]
    for day in ('2024-07-08','2025-06-30'):
        candidates=[base/'sse-original-v2-20261013/raw/XSHE'/day,OLD/('szse-input-'+day),
                    RUN/'integrity'/('raw-'+day),LEGACY/('orig-'+day)]
        masked=LEGACY/('masked-'+day)
        config=masked/'effective_config.json'
        if config.exists():
            known=json.loads(config.read_text())
            candidates.extend(Path(known[k]) for k in ('scratch_root','effective_derived_scratch_root','local_spool_root'))
        checks=[]
        for directory in candidates:
            manifests={t:dict(path=str(directory/(t+'-complete.json')),exists=(directory/(t+'-complete.json')).exists()) for t in ('order','trade','cancel')}
            checks.append(dict(path=str(directory),exists=directory.exists(),manifests=manifests))
        if any(all(v['exists'] for v in r['manifests'].values()) for r in checks):
            raise ValueError('发现可认证的额外日期输入，须按授权先完成身份认证再运行：'+day)
        rows.append(dict(date=day,status='skipped_no_certified_three_table_cache',checks=checks,
            masked_panel=str(masked),masked_panel_is_original_input=False,L1_queries=0,L2_queries=0))
    return dict(status='skipped',days=rows,new_queries=0,
        reason='已登记原始来源及旧任务恢复目录没有认证三表；掩蔽结果和加工桶不能恢复原始限价/类型')


def main():
    global MODE
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('sample','full','pilot'),required=True)
    p.add_argument('--workers',type=int,choices=(4,8,16),default=16)
    p.add_argument('--price-reference',type=Path,required=True)
    p.add_argument('--sample',type=Path,required=True)
    p.add_argument('--runtime-cache',type=Path,required=True)
    p.add_argument('--selection',type=Path,required=True)
    p.add_argument('--codes',nargs='+')
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':p.error('只允许wenjie运行')
    MODE=args.mode
    selection=read_receipt(args.selection)
    codes=selection['codes'] if MODE=='sample' else read_receipt(ROOT/'reports/2026-10/2026-10-17-sse-g1-overnight-evidence/delivery-summary.json.gz')['v2_identity']['codes']
    if MODE=='pilot':codes=['002958','301522','002667','000620']
    if args.codes:
        if MODE!='sample' or not set(args.codes).issubset(selection['sample_codes']):
            p.error('显式股票只接受认证50股的样本诊断')
        codes=args.codes
    begin=time.perf_counter()
    identity=prepare(codes,price_reference=args.price_reference,sample=args.sample,runtime_cache=args.runtime_cache)
    identity.update(selection_sha256=__import__('hashlib').sha256(args.selection.read_bytes()).hexdigest(),codes=codes,mode=MODE)
    worker=sample_worker if MODE=='sample' else lightweight_worker
    records=[]
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('fork')) as pool:
        futures={pool.submit(worker,c):c for c in codes}
        for f in as_completed(futures):
            result=f.result();records.append(result)
            print(json.dumps(dict(code=result['code'],seconds=result['wall_seconds'],complete=len(records),total=len(codes))),flush=True)
    records.sort(key=lambda r:r['code'])
    if MODE=='full':save_receipt(args.output.parent/'additional-days.json.gz',additional_day_inventory())
    result=dict(status='passed',mode=MODE,date=DAY,identity=identity,records=records,stock_days=len(records),
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        wall_seconds=time.perf_counter()-begin,cpu_seconds=sum(r['cpu_seconds'] for r in records),new_queries=0,persisted_detail_rows=0)
    save_receipt(args.output,result)
    print(json.dumps({k:result[k] for k in ('status','mode','stock_days','wall_seconds','cpu_seconds')},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
