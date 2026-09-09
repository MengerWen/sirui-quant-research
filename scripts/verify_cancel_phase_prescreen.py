#!/usr/bin/env python3
"""独立复核订单副本、盘口、输出覆盖、源版本及完整业务计时。"""
from __future__ import annotations
import argparse
import json
import math
from pathlib import Path
import subprocess
import time
import numpy as np
import pandas as pd
from run_cancel_phase_prescreen import ROOT,read_json,write_json,file_hash,compare_baseline
from algobench.cancel_phase_prescreen import Orders,explicit_sample_bank,draw_weights,descriptor_names,DIRECTIONS


def verify_reference(root):
    from snapshot.orderbook import OrderBook
    checks=[]
    for path in sorted(root.glob('*.npz')):
        with np.load(path,allow_pickle=False) as data:
            orders=Orders(*(data[k] for k in ('submit_ms','side','lag_ms','event_order')))
            maximum=0.
            for seconds in (5,10,20):
                weights,_=draw_weights(path.stem,seconds)
                for direction in DIRECTIONS:
                    actual=data[f'draws_{seconds}_{direction}']
                    for rep in (0,63,127):
                        expected=explicit_sample_bank(orders,seconds,weights[rep],direction)
                        np.testing.assert_allclose(actual[rep,:24],expected,atol=1e-12,rtol=1e-12,equal_nan=True)
                        diff=abs(actual[rep,:24]-expected);finite=diff[np.isfinite(diff)]
                        if len(finite):maximum=max(maximum,float(finite.max()))
        frame=pd.read_parquet(root/(path.stem+'-book.parquet'))
        book=OrderBook(strict=False);checked=0
        if len(frame) and 'checkpoint_0' not in frame: raise ValueError('selected real reference has no observable book')
        for row in frame.itertuples(index=False):
            if row.etype=='order':book.apply_order(row.order_id,row.side,row.price_tick,row.qty,row.ord_type)
            elif row.etype=='trade':book.apply_trade(row.bid_id,row.ask_id,row.qty)
            else:book.apply_cancel(row.order_id,row.qty)
            expected=[]
            for side in ('B','S'):
                prices,qty=book.depth(side,2)
                expected.extend([int(prices[0]) if len(prices) else -1,int(qty[0]) if len(qty) else 0,int(prices[1]) if len(prices)>1 else -1])
            np.testing.assert_array_equal([getattr(row,f'checkpoint_{i}') for i in range(6)],expected)
            checked+=1
        checks.append(dict(code=path.stem,replicate_indices=[0,63,127],bootstrap_comparisons=27,
                           max_absolute_error=maximum,explicit_book_events=checked))
    if len(checks)<2: raise ValueError('real support/reference sample inventory incomplete')
    return checks


def check_guard(g):
    if g.get('exit_code')!=0 or g.get('guard_error') or g.get('killed_by_guard') or g.get('watchdog',{}).get('triggered'):
        raise ValueError('guard did not complete successfully')
    for section in ('scope','parent_slice'):
        if any(g[section]['events_delta'].get(k,0) for k in ('oom','oom_kill','oom_group_kill')): raise ValueError('OOM occurred')
    if g.get('scope_empty_after_cleanup') is not True:
        if g.get('scope_empty_after_cleanup') is False or not g.get('scope_unit'): raise ValueError('scope completion not established')
        state=subprocess.check_output(['systemctl','--user','show',g['scope_unit'],'--property=ActiveState','--value'],text=True).strip()
        if state not in ('inactive','failed'):raise ValueError('guard scope still active')


def compare_business_tables(current,previous):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    keys={
        'factor_diagnostics':['date','code','direction'],
        'market_states':['date','code'],
        'age_block_statistics':['date','code','direction','block_seconds','block_index'],
        'peak_statistics':['date','code','direction','submit_window','anchor_ms','halfwidth_ms'],
        'uncertainty':['date','code','direction','block_seconds','descriptor'],
        'return_diagnostics':['date','direction','descriptor','analysis','target','stratum','stratum_group','peak_group'],
        'descriptor_correlations':['direction','descriptor','reference'],
        'support_diagnostics':['direction','descriptor','block_seconds','support_layer','factor_group'],
        'evaluation_labels':['date','code']}
    result={}
    def read_sorted(path,sort):
        table=pq.read_table(path)
        for i,field in enumerate(table.schema):
            if pa.types.is_dictionary(field.type):table=table.set_column(i,field.name,table.column(i).cast(field.type.value_type))
        return table.sort_by([(k,'ascending') for k in sort])
    for name,sort in keys.items():
        a=read_sorted(current/(name+'.parquet'),sort)
        b=read_sorted(previous/(name+'.parquet'),sort)
        if a.num_rows!=b.num_rows or set(a.column_names)!=set(b.column_names):raise ValueError('comparison inventory differs: '+name)
        maximum=0.
        for column in a.column_names:
            x,y=a[column].combine_chunks(),b[column].combine_chunks()
            if pa.types.is_dictionary(x.type):x=x.cast(x.type.value_type)
            if pa.types.is_dictionary(y.type):y=y.cast(y.type.value_type)
            if not x.is_null().equals(y.is_null()):raise ValueError(f'comparison missing mask: {name}/{column}')
            if pa.types.is_list(x.type) or pa.types.is_large_list(x.type):
                if not x.offsets.equals(y.offsets):raise ValueError('comparison list boundaries differ')
                x,y=pc.list_flatten(x),pc.list_flatten(y)
            if pa.types.is_floating(x.type):
                xv,yv=x.to_numpy(zero_copy_only=False),y.to_numpy(zero_copy_only=False)
                np.testing.assert_allclose(xv,yv,atol=1e-12,rtol=1e-12,equal_nan=True,err_msg=f'{name}/{column}')
                finite=np.isfinite(xv)&np.isfinite(yv)
                if finite.any():maximum=max(maximum,float(abs(xv[finite]-yv[finite]).max()))
            elif pa.types.is_string(x.type) or pa.types.is_large_string(x.type):
                if not x.cast(pa.large_string()).equals(y.cast(pa.large_string())):raise ValueError(f'comparison strings differ: {name}/{column}')
            elif not x.equals(y):raise ValueError(f'comparison values differ: {name}/{column}')
        result[name]=dict(rows=a.num_rows,columns=a.num_columns,max_absolute_error=maximum)
    return result


def verify_run(root,*,comparison=None):
    started=time.monotonic();root=Path(root)
    if (root/'RUN_SEAL.json').exists(): raise ValueError('sealed run cannot be changed')
    manifest=read_json(root/'run_manifest.json');c=manifest['contract'];day=manifest['input_identity']['date']
    if manifest.get('business_complete') is not True: raise ValueError('business incomplete')
    timing=read_json(root/'timing.json');guard=read_json(root/'guard_manifest.json');check_guard(guard)
    if timing['exit_code']!=0 or not math.isfinite(timing['full_day_wall_seconds']) or timing['full_day_wall_seconds']<=0:
        raise ValueError('invalid full process timing')
    day_root=root/'output'/('day='+day);completion=read_json(day_root/'completion.json')
    if completion['status']!='complete' or completion['contract_hash']!=c['contract_hash']:raise ValueError('completion contract mismatch')
    required=('factor_diagnostics.parquet','age_block_statistics.parquet','peak_statistics.parquet','market_states.parquet',
              'uncertainty.parquet','return_diagnostics.parquet','descriptor_correlations.parquet','support_diagnostics.parquet','peak_shapes.svg')
    if not all(name in completion['files'] for name in required):raise ValueError('required business artifact absent')
    for name,digest in completion['files'].items():
        if file_hash(day_root/name)!=digest:raise ValueError('business artifact hash mismatch')
    actual_files={str(p.relative_to(day_root)) for p in day_root.rglob('*') if p.is_file() and p.name!='completion.json'}
    if actual_files!=set(completion['files']):raise ValueError('unexpected artifact inventory')
    factors=pd.read_parquet(day_root/'factor_diagnostics.parquet')
    if factors.duplicated(['date','code','direction']).any() or len(factors)!=len(completion['codes'])*3:raise ValueError('incomplete direction keys')
    correct=compare_baseline(factors,c,day)
    uncertainty=pd.read_parquet(day_root/'uncertainty.parquet')
    if len(uncertainty)!=len(completion['codes'])*3*3*len(descriptor_names()) or uncertainty.duplicated(['date','code','direction','descriptor','block_seconds']).any():
        raise ValueError('uncertainty workload incomplete')
    if uncertainty.valid_repeats.max()!=128 or uncertainty.valid_repeats.min()<0:raise ValueError('invalid replicate inventory')
    probs=uncertainty[[f'group_{i}_probability' for i in range(1,6)]]
    np.testing.assert_allclose(probs.sum(axis=1,min_count=1).dropna(),1,atol=1e-12)
    blocks=pd.read_parquet(day_root/'age_block_statistics.parquet')
    for (code,side,seconds),part in blocks.groupby(['code','direction','block_seconds'],sort=False):
        reference=factors.loc[factors.code.eq(code)&factors.direction.eq(side)].iloc[0]
        hist=np.zeros(900,dtype=np.int64)
        for row in part.itertuples(index=False):
            idx=np.asarray(row.age_bin_index,dtype=np.int64);n=np.asarray(row.age_bin_count,dtype=np.int64)
            if len(idx)!=len(n) or len(idx)!=len(np.unique(idx)) or np.any(n<=0):raise ValueError('invalid sparse age block')
            hist[idx]+=n
        np.testing.assert_array_equal(hist,reference.age_histogram)
        if part.eligible_orders.sum()!=reference.eligible_orders:raise ValueError('block denominator mismatch')
    markets=pd.read_parquet(day_root/'market_states.parquet')
    for row in markets.itertuples(index=False):
        mask=np.asarray(row.quote_valid_grid,bool);mid=np.asarray(row.quote_mid_grid,float)
        pair=mask[1:]&mask[:-1]
        if not np.isclose(pair.mean(),row.rv_pair_coverage):raise ValueError('RV coverage mismatch')
        if pair.mean()>=.8:
            rv=np.sum((np.log(mid[1:][pair])-np.log(mid[:-1][pair]))**2)
            np.testing.assert_allclose([row.rv_squared,row.rv],[rv,np.sqrt(rv)],rtol=1e-12,atol=1e-12)
        elif np.isfinite(row.rv):raise ValueError('RV fabricated below required coverage')
    returns=pd.read_parquet(day_root/'return_diagnostics.parquet')
    for side in DIRECTIONS:
        if set(returns.loc[returns.direction.eq(side),'descriptor'])!=set(descriptor_names()):raise ValueError('missing return descriptor family')
    groups=returns.loc[returns.analysis.eq('conditional_groups')&returns.status.eq('valid')]
    np.testing.assert_allclose(groups.mean_return,groups.up_contribution-groups.down_loss_contribution,atol=1e-15)
    references=verify_reference(day_root/'reference')
    scratch=Path(manifest['scratch'])
    if not scratch.is_dir() or any(scratch.iterdir()):raise ValueError('unexpected scratch artifacts')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    clean=not subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip()
    if revision!=manifest['revision'] or not clean:raise ValueError('verification checkout differs from business revision')
    comparison_record=None
    if comparison:
        previous=read_json(Path(comparison)/'PRESCREEN_RESULT.json')
        if previous['contract_hash']!=c['contract_hash']:raise ValueError('cannot compare different workload contracts')
        all_tables=compare_business_tables(day_root,Path(comparison)/'output'/('day='+day))
        comparison_record=dict(comparison_type='equivalent_business_revision_comparison',
            before_revision=previous['business_revision'],after_revision=manifest['revision'],contract_hash=c['contract_hash'],
            before_seconds=previous['full_day_wall_seconds'],after_seconds=timing['full_day_wall_seconds'],
            all_factor_values_equal=True,all_business_tables=all_tables,input_identity=manifest['input_identity']['input_identity'])
    correct.update(independent_reference_passed=True,references=references,block_histograms_conserved=True,
        full_uncertainty_inventory=True,rv_reference=True,return_decomposition=True,
        independent_reference_wall_seconds=time.monotonic()-started,passed=True)
    write_json(root/'correctness.json',correct)
    elapsed=timing['full_day_wall_seconds'];passed=elapsed<=c['full_day_wall_limit_seconds']
    result=dict(business_complete=True,correctness_passed=True,performance_passed=passed,review_ready=passed,
        history_authorized=False,business_revision=manifest['revision'],server_head=revision,server_clean=clean,
        source_total_revision=c['source_total_revision'],source_directions_revision=c['source_directions_revision'],
        contract_hash=c['contract_hash'],full_day_wall_seconds=elapsed,
        guard_wall_seconds=guard['resource_usage']['wall_seconds'],guard_resource_usage=guard['resource_usage'],
        launcher_timing=read_json(root/'launcher_timing.json'),failure_reasons=[] if passed else ['full_day_wall_seconds exceeds 30.0'],
        mechanical_history_extrapolation_seconds=elapsed*601,extrapolation_excludes='date variation, source waits, cross-day diagnostics and sealing',
        defaults_human_approved=False,unapproved_defaults=c,sealed=False,sync_to_wenjie='not_requested')
    write_json(root/'PRESCREEN_RESULT.json',result)
    (root/'STATUS').write_text('REVIEW_READY\n' if passed else 'PERFORMANCE_FAILED\n')
    if comparison_record is not None:write_json(root/'iteration_comparison.json',comparison_record)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--run-root',type=Path,required=True);parser.add_argument('--compare',type=Path)
    args=parser.parse_args()
    try:
        result=verify_run(args.run_root,comparison=args.compare)
    except Exception as error:
        if not (args.run_root/'RUN_SEAL.json').exists() and (args.run_root/'PRESCREEN_RESULT.json').exists():
            result=read_json(args.run_root/'PRESCREEN_RESULT.json')
            result.update(correctness_passed=False,review_ready=False,history_authorized=False,
                          failure_reasons=[type(error).__name__+': '+str(error)])
            write_json(args.run_root/'PRESCREEN_RESULT.json',result)
            (args.run_root/'STATUS').write_text('VERIFICATION_FAILED\n')
        raise
    print(json.dumps(result,ensure_ascii=False,indent=2))
