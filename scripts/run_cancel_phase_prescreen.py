#!/usr/bin/env python3
"""完整单日业务的进程外计时；全历史必须提供绑定合同的人工批准。"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import io
import tempfile

_AUDITED_TABLES={}

ROOT=Path(__file__).resolve().parents[1]
for source in ('scripts','因子/algobench/src','因子/lowlat/src','lv2_snapshot_workspace/src'):
    sys.path.insert(0,str(ROOT/source))


def read_json(path): return json.loads(Path(path).read_text(encoding='utf-8'))


def file_hash(path):
    with Path(path).open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()


def write_json(path,data,*,atomic=True):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    content=json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+'\n'
    if atomic:
        # 每个写入者独占同目录临时文件，替换前关闭句柄，读者只看见完整 JSON。
        fd,name=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
        temp=Path(name)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as stream:stream.write(content)
            os.replace(temp,path)
        finally:
            temp.unlink(missing_ok=True)
    else:
        with path.open('x',encoding='utf-8') as stream:stream.write(content)


def load_contract(path):
    import yaml
    from algobench.cancel_phase_registry import cancel_phase_registry_hash
    c=yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    expected=dict(schema='mechanical-cancel-prescreen-v1',bootstrap_repeats=128,seed=20260909,
        block_seconds=[5,10,20],age_ms=[1000,10000],bin_ms=10,anchor_halfwidth_ms=[20,50],
        full_day_wall_limit_seconds=30.,grid_seconds=1,quote_expiry_seconds=1,
        rv_min_valid_pair_fraction=.8,workers=14,queue=28,worker_threads=1,
        benchmark_date='2026-06-30',registry_hash=cancel_phase_registry_hash())
    if any(c.get(k)!=v for k,v in expected.items()): raise ValueError('configuration differs from implemented v1 contract')
    c['contract_hash']=file_hash(path)
    return c


def source_roots(c,day):
    base,bs=Path(c['source_total']),Path(c['source_directions'])
    return {'total':base/'panel/days'/day,'buy':bs/'buy/panel/days'/day,'sell':bs/'sell/panel/days'/day}


def audit_inputs(c,day,global_identity=None):
    from run_open5m_cancel_phase_panel import validate_day,digest,validate_dates
    from build_open5m_intraday_labels import validate_label,load_spec
    base,bs=Path(c['source_total']),Path(c['source_directions'])
    identities={}
    if global_identity is None:
        for name,root in (('total',base),('directions',bs)):
            seal=read_json(root/'RUN_SEAL.json')
            if seal['status']!='sealed' or seal['revision']!=c['source_'+name+'_revision']: raise ValueError('source seal/revision mismatch')
            if name=='total':
                if file_hash(root/'CANCEL_PHASE_2024_2026Q2_RESULT.json')!=seal['result_sha256']: raise ValueError('total result seal mismatch')
            else:
                for relative,expected in seal['files'].items():
                    if file_hash(root/relative)!=expected: raise ValueError('direction seal component mismatch')
            identities[name+'_seal_sha256']=file_hash(root/'RUN_SEAL.json')
        run=read_json(base/'panel/run_manifest.json')
        days=validate_dates(run['dates'],full_history=True)
        if digest(list(days))!=c['dates_hash'] or run['dates_hash']!=c['dates_hash']: raise ValueError('calendar hash mismatch')
        if [sum(d.startswith(str(y)) for d in days) for y in (2024,2025,2026)]!=c['history_year_counts']: raise ValueError('calendar year inventory mismatch')
        if not all(f'2026-03-{d}' in days for d in range(23,28)): raise ValueError('March dates absent')
    else:
        if global_identity['contract_hash']!=c['contract_hash'] or global_identity['dates_hash']!=c['dates_hash']:raise ValueError('global audit mismatch')
        days=global_identity['dates']
        identities={k:global_identity[k] for k in ('total_seal_sha256','directions_seal_sha256')}
    if day not in days:raise ValueError('date outside audited history')
    manifests={direction:validate_day(path) for direction,path in source_roots(c,day).items()}
    total=manifests['total']['identity']
    for direction,m in manifests.items():
        for key in ('codes','input_identity','registry_hash','date','universe_hash'):
            if m['identity'][key]!=total[key]: raise ValueError('baseline direction identity mismatch')
        expected=c['source_total_revision' if direction=='total' else 'source_directions_revision']
        if m['identity']['revision']!=expected: raise ValueError('factor source revision mismatch')
    if day==c['benchmark_date'] and (total['universe_hash']!=c['benchmark_universe_hash'] or len(total['codes'])!=c['benchmark_stocks']):
        raise ValueError('benchmark pool changed')
    label=base/'labels/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards'/f'date={day}.parquet'
    _,lm=validate_label(label,day=day,codes=total['codes'],spec=load_spec())
    files=[base/'RUN_SEAL.json',bs/'RUN_SEAL.json',base/'panel/run_manifest.json',label,label.with_suffix('.manifest.json'),label.with_suffix('.complete.json')]
    for root in source_roots(c,day).values():
        files.extend(root/name for name in ('manifest.json','COMPLETE.json','factors.parquet','diagnostics.parquet'))
    identities.update(date=day,contract_hash=c['contract_hash'],dates=list(days),dates_hash=c['dates_hash'],codes=total['codes'],
        universe_hash=total['universe_hash'],input_identity=total['input_identity'],label_path=str(label),
        label_spec_hash=lm['label_spec_hash'],files={str(p):file_hash(p) for p in files},
        source_total_revision=c['source_total_revision'],source_directions_revision=c['source_directions_revision'])
    return identities


def validate_approval(c,approval,revision):
    if approval is None: raise ValueError('history requires explicit human approval record')
    a=read_json(approval)
    expected=dict(approved=True,business_revision=revision,contract_hash=c['contract_hash'],dates_hash=c['dates_hash'],
                  workers=c['workers'],memory_max=c['memory_max'],source_total=c['source_total'],source_directions=c['source_directions'])
    if any(a.get(k)!=v for k,v in expected.items()) or not a.get('approved_by') or not a.get('user_message') or not a.get('output_root'):
        raise ValueError('history approval identity mismatch')
    return a


def compute_stock(frame,day,code,sample_store=None,sample_index=None):
    import numpy as np
    import pandas as pd
    from algobench.cancel_phase_panel import canonicalize_phase_events
    from algobench.event_windows import split_event_windows
    from algobench.formal_lifecycle import build_cancel_phase_lifecycle
    from algobench.cancel_phase_prescreen import orders_from_lifecycle,measure_orders,clean_order_arrays
    from algobench.cancel_phase_prescreen_market import market_states,attach_numeric_events
    start=time.perf_counter();cpu=time.process_time();stages={}
    import pyarrow as pa
    from algobench.cancel_phase_prescreen_inputs import canonical_arrow_events,prepare_order_index
    canonical=None
    if isinstance(frame,(str,Path)):
        with pa.memory_map(str(frame),'r') as stream:frame=pa.ipc.open_file(stream).read_all()
    if isinstance(frame,pa.Table):canonical=canonical_arrow_events(frame,day=day,code=code)
    numeric_arrow_projection=canonical is not None
    if canonical is not None:frame=canonical.frame
    if isinstance(frame,pa.Table):
        for name in ('code','etype','side','ord_type'):
            column=frame.column(name)
            if pa.types.is_dictionary(column.type):frame=frame.set_column(frame.schema.get_field_index(name),name,column.cast(pa.string()))
        frame=frame.to_pandas(use_threads=False)
    stages['source_frame_decode']=time.perf_counter()-start
    normalized_start=time.perf_counter()
    if canonical is None and len(frame):
        ts=frame.ts if frame.ts.dtype==np.dtype('datetime64[ns]') else pd.to_datetime(frame.ts).astype('datetime64[ns]')
        if ts.isna().any() or not (ts.ge(pd.Timestamp(day)) & ts.lt(pd.Timestamp(day)+pd.Timedelta(days=1))).all() or not frame.code.eq(code).all(): raise ValueError('stock/day identity mismatch')
        before=ts.lt(pd.Timestamp(day+' 09:35:00'))
        frame=frame.copy(deep=False) if before.all() else frame.loc[before].copy()
        frame['ts']=ts.loc[frame.index]
    if canonical is None:canonical=attach_numeric_events(canonicalize_phase_events(frame,day=day))
    if canonical.frame.channel_no.nunique()==1:
        sequence=canonical.frame.seq.to_numpy()
        duplicate=np.any(sequence[1:]==sequence[:-1])
    else:duplicate=canonical.frame.duplicated(['channel_no','seq']).any()
    if duplicate:raise ValueError('duplicate source event sequence')
    windows=split_event_windows(canonical)
    t=time.perf_counter();stages['normalize']=t-normalized_start
    order_index=prepare_order_index(canonical)
    orders=clean_order_arrays(canonical,day=day,order_index=order_index)
    clean_projection=orders is not None
    if orders is None:
        lifecycle=build_cancel_phase_lifecycle(windows)
        orders=orders_from_lifecycle(lifecycle,canonical.frame,day=day)
    stages['lifecycle_and_order_index']=time.perf_counter()-t;t=time.perf_counter()
    market,mid,mask,market_reference=market_states(canonical,windows,day=day,order_index=order_index)
    stages['causal_market']=time.perf_counter()-t;t=time.perf_counter()
    result=measure_orders(orders,code=code)
    stages['measure_and_bootstrap']=time.perf_counter()-t
    startup=sys.modules.get('algobench.cancel_phase_prescreen_startup')
    result['startup_profile']=getattr(startup,'startup_profile',{})
    result['clean_order_projection']=clean_projection
    result['numeric_arrow_projection']=numeric_arrow_projection
    result.update(date=day,code=code,market=market,quote_mid=mid,quote_valid=mask,
        reference_orders=orders,
        market_reference=market_reference,
        status='no_source_data' if frame.empty else 'no_eligible_orders' if not len(orders.submit_ms) else 'no_qualified_cancels' if not len(orders.lag_ms) else 'observed',
        raw_events=len(frame),stages=stages,worker_wall=time.perf_counter()-start,worker_cpu=time.process_time()-cpu)
    if sample_store is not None:
        from algobench.cancel_phase_prescreen_output import compact_result
        t=time.perf_counter()
        compact_result(result,sample_store,sample_index)
        stages['compact_output']=time.perf_counter()-t
        result['worker_wall']=time.perf_counter()-start;result['worker_cpu']=time.process_time()-cpu
    return result


def compute_return_diagnostics(factors,markets,labels,minimum):
    from evaluate_cancel_phase_prescreen import evaluate_day
    started=time.perf_counter()
    result=evaluate_day(factors,markets,labels,minimum=minimum)
    return result,time.perf_counter()-started


def materialize_day(results,labels,output,c,stage_sink=None,post_materialize=None,executor=None):
    import numpy as np
    import pandas as pd
    from algobench.cancel_phase_prescreen import descriptor_names,anchor_statistics,shape_statistics,DIRECTIONS
    from evaluate_cancel_phase_prescreen import evaluate_day,summarize_uncertainty
    from algobench.cancel_phase_prescreen_output import sample_values,sample_panel,write_blocks,write_peaks,persist_parquet,start_parquet_stream,fixed_list_table
    from concurrent.futures import ThreadPoolExecutor,ProcessPoolExecutor
    import multiprocessing
    from contextlib import nullcontext
    import pyarrow as pa
    output.mkdir(parents=True,exist_ok=False)
    stage_start=time.perf_counter()
    def mark(name):
        nonlocal stage_start
        now=time.perf_counter()
        if stage_sink is not None:stage_sink(name,now-stage_start)
        stage_start=now
    names=descriptor_names()
    codes=np.array([r['code'] for r in results]);day=results[0]['date']
    point_values={d:np.stack([r['point'][d] for r in results]) for d in DIRECTIONS}
    histograms={d:np.stack([r['histograms'][d] for r in results]) for d in DIRECTIONS}
    counts={d:h.sum(axis=1) for d,h in histograms.items()}
    layers={d:np.where(n<20,0,np.where(n<100,1,2)) for d,n in counts.items()}
    supports={}
    for direction in DIRECTIONS:
        for seconds in c['block_seconds']:
            rows=[r['support'][seconds,direction] for r in results]
            supports[seconds,direction]={k:np.asarray([v[k] for v in rows]) for k in ('estimable','active_blocks','cancel_blocks')}
            supports[seconds,direction]['singleton_strata_count']=np.asarray([len(v['singleton_blocks']) for v in rows])
    if 'sample_store' in results[0]:
        if any(r['sample_store']!=results[0]['sample_store'] or r['sample_index']!=i for i,r in enumerate(results)):
            raise ValueError('shared panel order mismatch')
    def reduce_uncertainty(task):
        direction,seconds,lo,hi=task
        points=point_values[direction][:,lo:hi]
        values=sample_panel(results,seconds,direction,lo,hi,validated=True)
        support=supports[seconds,direction]
        table=summarize_uncertainty(points,values,estimable=support['estimable'],names=names[lo:hi],as_arrow=True)
        indices=table['stock_index'].to_numpy();table=table.drop(['stock_index']);n=len(table)
        def dictionary(values,keys):return pa.DictionaryArray.from_arrays(pa.array(values),pa.array(keys))
        table=table.append_column('code',dictionary(indices,codes))
        for key,value in [('date',day),('direction',direction)]:table=table.append_column(key,dictionary(np.zeros(n,np.int8),[value]))
        table=table.append_column('block_seconds',pa.array(np.full(n,seconds,np.int64)))
        for key in ('active_blocks','cancel_blocks','singleton_strata_count'):
            table=table.append_column(key,pa.array(support[key].astype(np.int64,copy=False)[indices]))
        ranks=table['point_rank'].to_numpy();group=np.where(np.isfinite(ranks),np.minimum(4,np.floor(np.nan_to_num(ranks)*5))+1,-1)
        compact=pd.DataFrame(dict(descriptor_index=np.repeat(np.arange(hi-lo),len(results)),support_index=layers[direction][indices],
            factor_group=group,standard_error=table['standard_error'].to_numpy(),
            migration_probability=table['migration_probability'].to_numpy(),active_blocks=table['active_blocks'].to_numpy()))
        summary=compact.groupby(['descriptor_index','support_index','factor_group'],sort=True,dropna=False).agg(
            stocks=('standard_error','size'),estimated=('standard_error','count'),mean_se=('standard_error','mean'),
            mean_migration=('migration_probability','mean'),mean_active_blocks=('active_blocks','mean')).reset_index()
        summary['descriptor']=np.asarray(names[lo:hi])[summary.pop('descriptor_index').to_numpy()]
        summary['support_layer']=np.asarray(['n<20','20<=n<100','n>=100'])[summary.pop('support_index').to_numpy()]
        summary['direction']=direction;summary['block_seconds']=seconds
        return table,summary
    tasks=[(direction,seconds,lo,min(lo+16,len(names))) for direction in DIRECTIONS for seconds in c['block_seconds'] for lo in range(0,len(names),16)]
    def timed(function,*args,**kwargs):
        started=time.perf_counter();value=function(*args,**kwargs)
        return value,time.perf_counter()-started
    def collect(future,name):
        value,seconds=future.result()
        if stage_sink is not None:stage_sink(name,seconds)
        return value
    def peaks_to_disk():write_peaks(results,output/'peak_statistics.parquet')
    context=multiprocessing.get_context('forkserver' if os.name=='posix' else 'spawn')
    return_context=nullcontext(executor) if executor is not None else ProcessPoolExecutor(max_workers=1,mp_context=context)
    with ThreadPoolExecutor(max_workers=11) as pool,return_context as return_pool,ThreadPoolExecutor(max_workers=1) as output_pool:
        blocks_future=pool.submit(timed,write_blocks,results,output/'age_block_statistics.parquet')
        peaks_future=pool.submit(timed,peaks_to_disk)
        def side_totals(field):
            sides=np.stack([r['blocks'][10][field].sum(axis=1) for r in results])
            return np.column_stack((sides.sum(axis=1),sides)).ravel()
        norders=side_totals('count');squares=side_totals('self_count')
        n=np.column_stack([counts[d] for d in DIRECTIONS]).ravel()
        point_matrix=np.stack([point_values[d] for d in DIRECTIONS],axis=1).reshape(-1,len(names))
        histogram_matrix=np.stack([histograms[d] for d in DIRECTIONS],axis=1).reshape(-1,900)
        last=np.asarray([r['time_comparison'][d,'last10s']['eligible_orders'] for r in results for d in DIRECTIONS])
        with np.errstate(divide='ignore',invalid='ignore'):
            effective=np.where(squares>0,n*n/squares,np.nan);last_fraction=np.where(norders>0,last/norders,np.nan)
        factor_frame=pd.DataFrame(dict(date=day,code=np.repeat(codes,3),direction=np.tile(DIRECTIONS,len(results)),
            **{name:point_matrix[:,i] for i,name in enumerate(names)},eligible_orders=norders,cancel_events=n,n_eff=effective,
            cancel_orders=side_totals('cancelled_orders'),age_histogram=list(histogram_matrix),event_pair_weight=n*(n-1),
            cross_order_pair_weight=n*n-squares,source_status=np.repeat([r['status'] for r in results],3),
            support_layer=np.asarray(['n<20','20<=n<100','n>=100'])[np.column_stack([layers[d] for d in DIRECTIONS]).ravel()],
            last10s_order_fraction=last_fraction))
        mids=np.stack([r['quote_mid'] for r in results]);valid_grid=np.stack([r['quote_valid'] for r in results])
        market_frame=pd.DataFrame(dict(date=day,code=codes,**{key:[r['market'][key] for r in results] for key in results[0]['market']},
            source_status=[r['status'] for r in results],quote_mid_grid=list(mids),quote_valid_grid=list(valid_grid)))
        return_calculation=return_pool.submit(compute_return_diagnostics,factor_frame.drop(columns=['age_histogram']),market_frame.drop(columns=['quote_mid_grid','quote_valid_grid']),labels,c['minimum_cell_count'])
        post_future=pool.submit(timed,post_materialize,factor_frame) if post_materialize is not None else None
        render_future=pool.submit(timed,render_daily_evidence,results,factor_frame,None,output)
        from collections import deque
        task_clock=time.perf_counter();task_profiles=[];support_parts=[]
        def reduce_timed(index,task,submitted):
            began=time.perf_counter();value=reduce_uncertainty(task);ended=time.perf_counter()
            return value,dict(task=index,submitted=submitted-task_clock,started=began-task_clock,completed=ended-task_clock,seconds=ended-began)
        def uncertainty_chunks():
            pending=deque();remaining=iter(enumerate(tasks))
            def submit_one():
                try:index,task=next(remaining)
                except StopIteration:return
                pending.append(pool.submit(reduce_timed,index,task,time.perf_counter()))
            for _ in range(22):submit_one()
            while pending:
                future=pending.popleft();(table,summary),profile=future.result()
                profile['write_ready']=time.perf_counter()-task_clock;task_profiles.append(profile);support_parts.append(summary)
                del future
                yield table
                del table
                submit_one()
        uncertainty_write=start_parquet_stream(uncertainty_chunks(),output/'uncertainty.parquet',output_pool)
        def return_tables():
            table,compute_seconds=return_calculation.result()
            if stage_sink is not None:stage_sink('return_compute_seconds',compute_seconds)
            persist_parquet(table,output/'return_diagnostics.parquet')
            persist_parquet(labels,output/'evaluation_labels.parquet')
            return table
        return_future=pool.submit(timed,return_tables)
        persist_parquet(fixed_list_table(factor_frame,{'age_histogram':histogram_matrix}),output/'factor_diagnostics.parquet')
        persist_parquet(fixed_list_table(market_frame,{'quote_mid_grid':mids,'quote_valid_grid':valid_grid}),output/'market_states.parquet')
        mark('point_and_market_tables')
        stream_result=uncertainty_write.result()
        for profile in task_profiles:
            if stage_sink is not None:stage_sink(f"uncertainty_task_{profile['task']}",profile['seconds'])
        write_json(output/'reduction_timing.json',dict(tasks=task_profiles,max_pending=22))
        support_summary=pd.concat(support_parts,ignore_index=True)
        persist_parquet(support_summary,output/'support_diagnostics.parquet')
        collect(render_future,'plots_correlations')
        if stage_sink is not None:stage_sink('uncertainty_stream_wall_seconds',stream_result['seconds'])
        if post_future is not None:collect(post_future,'baseline_and_references')
        collect(blocks_future,'block_statistics_table');collect(peaks_future,'peak_statistics_table')
        return_diag=collect(return_future,'return_diagnostics_and_write')
    write_json(output/'model_protocol.json',dict(models=c['history_models'],train_test_splits=c['model_date_splits'],
        shape_knots=c['model_shape_knots'],x_columns=[*c['controls'],'selected_direction_state'],
        direction_states=['return_5m','volume_imbalance'],target=c['label'],single_day_status='interface_verified_without_fitting',
        interpretation='historical diagnostic; not untouched out-of-sample evidence'))
    return factor_frame,market_frame,return_diag


def render_daily_evidence(results,factors,uncertainty,output,*,support_summary=None):
    import numpy as np
    import pandas as pd
    from algobench.cancel_phase_prescreen import DIRECTIONS,descriptor_names
    from algobench.cancel_phase_prescreen_output import persist_parquet
    from evaluate_cancel_phase_prescreen import pairwise_spearman
    correlations=[]
    for direction,part in factors.groupby('direction',sort=False):
        matrix=pairwise_spearman(part[list(descriptor_names())],minimum=30)
        flat=matrix.rename_axis('descriptor').reset_index().melt(id_vars='descriptor',var_name='reference',value_name='spearman')
        flat['direction']=direction;correlations.append(flat)
    persist_parquet(pd.concat(correlations,ignore_index=True),output/'descriptor_correlations.parquet')
    # 图以静态 SVG 保存，事件加权和股票等权分别归一化。
    lines=['<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="700" viewBox="0 0 1200 700">',
           '<rect width="1200" height="700" fill="white"/><text x="40" y="28" font-size="18">取消年龄分布：上图事件加权，下图股票等权；1s 为观察边界</text>']
    colors=['#222222','#1565c0','#d84315']
    for panel in (0,1):
        for direction,color in zip(DIRECTIONS,colors):
            hist=np.stack([r['histograms'][direction] for r in results])
            if panel==0: density=hist.sum(axis=0);density=density/max(1,density.sum())
            else:
                good=hist.sum(axis=1)>0
                density=(hist[good]/hist[good].sum(axis=1)[:,None]).mean(axis=0) if good.any() else np.zeros(900)
            scale=max(float(density.max()),1e-12)
            points=' '.join(f'{50+i*1.2:.1f},{300+panel*330-v/scale*245:.1f}' for i,v in enumerate(density))
            lines.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1"/>')
            lines.append(f'<text x="{50+DIRECTIONS.index(direction)*260}" y="{65+panel*330}" fill="{color}">{direction}, y最大值={scale:.6g}</text>')
        for age in (1,3,6,10):
            x=50+(age-1)*120
            lines.append(f'<text x="{x}" y="{320+panel*330}">{age}s</text>')
    lines.append('</svg>');(output/'peak_shapes.svg').write_text('\n'.join(lines),encoding='utf-8')
    from algobench.cancel_phase_prescreen_output import publish_closed_file
    publish_closed_file(output/'peak_shapes.svg')
    if support_summary is not None:
        persist_parquet(support_summary,output/'support_diagnostics.parquet')
        return
    if uncertainty is None:return
    merged=uncertainty.merge(factors[['date','code','direction','support_layer']],on=['date','code','direction'],validate='many_to_one')
    merged['factor_group']=np.where(merged.point_rank.notna(),np.minimum(4,np.floor(merged.point_rank.fillna(-1)*5))+1,-1)
    summary=merged.groupby(['direction','descriptor','block_seconds','support_layer','factor_group'],observed=True,dropna=False).agg(
        stocks=('code','size'),estimated=('standard_error','count'),mean_se=('standard_error','mean'),
        mean_migration=('migration_probability','mean'),mean_active_blocks=('active_blocks','mean')).reset_index()
    persist_parquet(summary,output/'support_diagnostics.parquet')


def compare_baseline(factors,c,day):
    import numpy as np
    import pandas as pd
    from algobench.cancel_phase_registry import cancel_phase_columns,expand_cancel_phase_specs
    summaries={}
    for direction,root in source_roots(c,day).items():
        actual=factors.loc[factors.direction.eq(direction)].sort_values('code').reset_index(drop=True)
        expected=(pd.read_parquet(io.BytesIO(_AUDITED_TABLES[str(root/'factors.parquet')])) if str(root/'factors.parquet') in _AUDITED_TABLES else pd.read_parquet(root/'factors.parquet')).sort_values('code').reset_index(drop=True)
        diag=(pd.read_parquet(io.BytesIO(_AUDITED_TABLES[str(root/'diagnostics.parquet')])) if str(root/'diagnostics.parquet') in _AUDITED_TABLES else pd.read_parquet(root/'diagnostics.parquet')).sort_values('code').reset_index(drop=True)
        pd.testing.assert_frame_equal(actual[['date','code']],expected[['date','code']])
        a=actual[list(cancel_phase_columns())].to_numpy(float);b=expected[list(cancel_phase_columns())].to_numpy(float)
        np.testing.assert_array_equal(np.isnan(a),np.isnan(b))
        np.testing.assert_allclose(a,b,atol=1e-12,rtol=1e-12,equal_nan=True)
        for field in ('eligible_orders','cancel_events','cancel_orders','event_pair_weight','cross_order_pair_weight'):
            np.testing.assert_array_equal(actual[field],diag[field])
        histogram=np.stack(actual.age_histogram)
        np.testing.assert_array_equal(histogram.sum(axis=1),actual.cancel_events)
        families={}
        for family in dict.fromkeys(s.family_id for s in expand_cancel_phase_specs()):
            cols=[i for i,s in enumerate(expand_cancel_phase_specs()) if s.family_id==family]
            diff=abs(a[:,cols]-b[:,cols]);finite=diff[np.isfinite(diff)]
            families[family]=float(finite.max()) if len(finite) else 0.
        # CKA = CKE*n*(n-1)/N^2，各自保持正式缺失掩码。
        n=actual.cancel_events.to_numpy(float);N=actual.eligible_orders.to_numpy(float)
        with np.errstate(divide='ignore',invalid='ignore'): attention=a[:,:4]*(n*(n-1)/N**2)[:,None]
        np.testing.assert_allclose(a[:,12:16],attention,atol=1e-12,rtol=1e-12,equal_nan=True)
        summaries[direction]=dict(stocks=len(actual),factors=24,counts_exact=True,nan_masks_equal=True,max_error_by_family=families)
    sides={s:factors.loc[factors.direction.eq(s)].sort_values('code') for s in ('total','buy','sell')}
    for field in ('eligible_orders','cancel_events','cancel_orders'):
        np.testing.assert_array_equal(sides['total'][field],sides['buy'][field].to_numpy()+sides['sell'][field].to_numpy())
    np.testing.assert_array_equal(np.stack(sides['total'].age_histogram),np.stack(sides['buy'].age_histogram)+np.stack(sides['sell'].age_histogram))
    return dict(baseline_directions=summaries,direction_conservation=True,cka_cke_identity=True,passed=True)


def save_references(results,output):
    import numpy as np
    from algobench.cancel_phase_prescreen_output import sample_values,publish_closed_file,persist_parquet
    counts=np.array([r['histograms']['total'].sum() for r in results])
    positive=np.flatnonzero(counts>0)
    selected={int(np.argmax([r['raw_events'] for r in results])),int(np.argmax(counts))}
    if len(positive): selected.add(int(positive[np.argmin(counts[positive])]))
    root=output/'reference';root.mkdir()
    for i in sorted(selected):
        r=results[i];orders=r['reference_orders']
        arrays={name:getattr(orders,name) for name in ('submit_ms','side','lag_ms','event_order')}
        arrays.update({f'draws_{seconds}_{direction}':sample_values(r,seconds,direction) for seconds in (5,10,20) for direction in ('total','buy','sell')})
        np.savez_compressed(root/(r['code']+'.npz'),**arrays)
        publish_closed_file(root/(r['code']+'.npz'))
        persist_parquet(r['market_reference'],root/(r['code']+'-book.parquet'))
    return [results[i]['code'] for i in sorted(selected)]


def stream_source_to_local(day,codes,root,queue):
    """独立解析进程只向协调器发送已关闭的临时输入文件。"""
    import pyarrow as pa
    from run_open5m_cancel_phase_panel import iter_source
    from contextlib import closing
    import traceback
    root=Path(root);root.mkdir(parents=True,exist_ok=False);telemetry={};spool_seconds=queue_seconds=0.
    try:
        with closing(iter_source(day,codes,telemetry,arrow_transport=True)) as source:
            for code,table in source:
                path=root/(code+'.arrow')
                started=time.perf_counter()
                with pa.OSFile(str(path),'wb') as stream:
                    with pa.ipc.new_file(stream,table.schema) as writer:writer.write_table(table.unify_dictionaries())
                spool_seconds+=time.perf_counter()-started;started=time.perf_counter()
                queue.put(('stock',code,str(path)))
                queue_seconds+=time.perf_counter()-started
        telemetry.update(source_spool_seconds=spool_seconds,source_queue_wait_seconds=queue_seconds)
        queue.put(('complete',telemetry))
    except BaseException:queue.put(('error',traceback.format_exc()))


def prepare_evaluation_import():
    import importlib
    started=time.perf_counter()
    for name in ('evaluate_cancel_phase_prescreen','build_open5m_intraday_labels'):importlib.import_module(name)
    return time.perf_counter()-started


def worker_ready():return os.getpid()


def single_threaded_process():
    import threading
    import psutil
    return threading.active_count()==1 and psutil.Process().num_threads()==1


def business_day(args,c,identity):
    from contextlib import ExitStack
    with ExitStack() as resources:
        return business_day_with_resources(args,c,identity,resources)


def business_day_with_resources(args,c,identity,resources):
    import numpy as np
    import pandas as pd
    from concurrent.futures import ProcessPoolExecutor,ThreadPoolExecutor,wait,FIRST_COMPLETED
    import multiprocessing
    from algobench.cancel_phase_prescreen import descriptor_names
    import psutil
    import pyarrow as pa
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    root=args.output.parent
    for k,v in identity['files'].items():
        content=Path(k).read_bytes()
        if hashlib.sha256(content).hexdigest()!=v: raise ValueError('audited source changed: '+k)
        if Path(k).name in ('factors.parquet','diagnostics.parquet'):_AUDITED_TABLES[k]=content
    if identity['contract_hash']!=c['contract_hash'] or identity['date']!=args.date: raise ValueError('input audit scope mismatch')
    if int(os.environ.get('SIRUI_CPU_QUOTA','0'))<c['cpu_budget']: raise ValueError('CPU quota below frozen budget')
    codes=identity['codes'];code_indices={code:i for i,code in enumerate(codes)}
    seen=set();pending={};results=[];telemetry={};last_progress=0.
    from algobench.cancel_phase_prescreen_inputs import ReferenceCandidates
    reference_candidates=ReferenceCandidates()
    start=time.perf_counter()
    args.progress_hot_path.parent.mkdir(parents=True,exist_ok=True)
    sample_store=str(args.progress_hot_path.parent/'bootstrap.npy')
    if Path(sample_store).exists():raise FileExistsError('fresh shared bootstrap workspace required')
    np.lib.format.open_memmap(sample_store,mode='w+',dtype=np.float64,shape=(3,3,len(descriptor_names()),len(codes),128))
    def progress(stage):
        write_json(args.progress_hot_path,dict(stage=stage,date=args.date,completed_stocks=len(results),total_stocks=len(codes),monotonic=time.monotonic()))
    progress('source_and_compute')
    source_native_threads=psutil.Process().num_threads()
    if os.name=='posix':
        multiprocessing.set_forkserver_preload(['algobench.cancel_phase_prescreen_startup'])
        context=multiprocessing.get_context('fork' if single_threaded_process() else 'forkserver')
    else:context=multiprocessing.get_context('spawn')
    prefetched=context.Queue(maxsize=c['queue'])
    source_root=args.progress_hot_path.parent/'source'
    loader=context.Process(target=stream_source_to_local,args=(args.date,codes,str(source_root),prefetched))
    loader_start=time.perf_counter();loader.start()
    pipeline_stages=dict(loader_start_seconds=time.perf_counter()-loader_start,source_start_method=context.get_start_method(),native_threads_before_source=source_native_threads)
    try:
        prepare_start=time.perf_counter()
        if context.get_start_method()=='fork':
            import algobench.cancel_phase_prescreen_startup
            if not single_threaded_process():context=multiprocessing.get_context('forkserver')
        pipeline_stages['shared_runtime_preparation_seconds']=time.perf_counter()-prepare_start
        pipeline_stages['native_threads_before_workers']=psutil.Process().num_threads()
        pool=resources.enter_context(ProcessPoolExecutor(max_workers=c['workers'],mp_context=context))
        ready_start=time.perf_counter();pool.submit(worker_ready).result()
        pipeline_stages['worker_pool_start_seconds']=time.perf_counter()-ready_start
        import_pool=resources.enter_context(ThreadPoolExecutor(max_workers=1))
        evaluation_import=import_pool.submit(prepare_evaluation_import)
        def consume():
            nonlocal pending,last_progress
            done,_=wait(pending,return_when=FIRST_COMPLETED)
            for future in done:
                code,path=pending.pop(future);result=future.result()
                reference_candidates.retain(result);results.append(result)
                if path is not None:
                    owned=Path(path)
                    if owned.resolve().parent!=source_root.resolve():raise ValueError('source spool ownership mismatch')
                    owned.unlink()
            if time.monotonic()-last_progress>=5:progress('source_and_compute');last_progress=time.monotonic()
        while True:
            from queue import Empty
            try:item=prefetched.get(timeout=5)
            except Empty:
                if not loader.is_alive():raise RuntimeError('source process exited without complete identity')
                continue
            if item[0]=='complete':telemetry.update(item[1]);pipeline_stages['source_complete_from_start_seconds']=time.perf_counter()-start;break
            if item[0]=='error':raise RuntimeError(item[1])
            _,code,path=item
            if not seen:pipeline_stages['first_source_block_from_start_seconds']=time.perf_counter()-start
            if code not in code_indices or code in seen:raise ValueError('unexpected or duplicate source stock')
            seen.add(code)
            while len(pending)>=c['queue']:consume()
            pending[pool.submit(compute_stock,path,args.date,code,sample_store,code_indices[code])]=(code,path)
        empty=pd.DataFrame(columns=['code','channel_no','seq','ts','qty','etype','side','price_tick','order_id','bid_id','ask_id','ord_type'])
        for code in sorted(set(codes)-seen):
            while len(pending)>=c['queue']:consume()
            pending[pool.submit(compute_stock,empty,args.date,code,sample_store,code_indices[code])]=(code,None)
        while pending:consume()
        loader.join(timeout=15)
        if loader.exitcode!=0:raise RuntimeError('source process did not exit successfully')
        if any(source_root.iterdir()):raise ValueError('unconsumed source spool files')
    finally:
        if loader.is_alive():loader.terminate();loader.join(timeout=15)
        prefetched.close();prefetched.join_thread()
    compute_wall=time.perf_counter()-start
    pipeline_stages['compute_tail_seconds']=compute_wall-pipeline_stages['source_complete_from_start_seconds']
    if telemetry['input_identity']!=identity['input_identity']: raise ValueError('real L2 source identity differs from sealed baseline')
    results.sort(key=lambda r:r['code'])
    if [r['code'] for r in results]!=codes: raise ValueError('incomplete stock pool')
    import_wait=time.perf_counter();evaluation_import_seconds=evaluation_import.result();import_pool.shutdown(wait=True)
    evaluation_import_wait_seconds=time.perf_counter()-import_wait
    progress('labels_and_daily_diagnostics');started=time.perf_counter()
    from build_open5m_intraday_labels import validate_label,load_spec
    labels,lm=validate_label(identity['label_path'],day=args.date,codes=codes,spec=load_spec())
    day_root=args.output/('day='+args.date)
    staging=args.progress_hot_path.parent/('day='+args.date)
    from algobench.cancel_phase_prescreen_output import start_publication,end_publication
    start_publication(staging,day_root)
    daily_stages={}
    def daily_stage(name,seconds):
        daily_stages[name]=seconds;progress(name)
    post_results={}
    def finish_business_checks(factors):
        post_results['correct']=compare_baseline(factors,c,args.date)
        post_results['selected']=save_references(results,staging)
    try:
        factors,markets,diagnostics=materialize_day(results,labels,staging,c,stage_sink=daily_stage,post_materialize=finish_business_checks,executor=pool)
    finally:
        publish_wait=time.perf_counter();publication_files=end_publication()
        daily_stages['persistent_publication_wait']=time.perf_counter()-publish_wait
    correct=post_results['correct'];selected=post_results['selected']
    publication_wall=time.perf_counter()-started
    profile=dict(date=args.date,contract_hash=c['contract_hash'],source_and_compute_wall_seconds=compute_wall,
        daily_stage_seconds=daily_stages,publication_files=publication_files,pipeline_stages=pipeline_stages,evaluation_import_seconds=evaluation_import_seconds,evaluation_import_wait_seconds=evaluation_import_wait_seconds,
        diagnostics_validation_and_write_wall_seconds=publication_wall,source=telemetry,
        clean_order_projection_stocks=sum(r['clean_order_projection'] for r in results),
        numeric_arrow_projection_stocks=sum(r['numeric_arrow_projection'] for r in results),
        source_decode_scope='Arrow decode includes numeric projection proof; other inputs normalize separately',
        shared_startup=next((r['startup_profile'] for r in results if r['startup_profile']),{}),
        worker_cpu_seconds=sum(r['worker_cpu'] for r in results),worker_wall_seconds_sum=sum(r['worker_wall'] for r in results),
        worker_stage_seconds={name:sum(r['stages'][name] for r in results) for name in results[0]['stages']},
        heaviest_stocks=sorted([dict(code=r['code'],events=r['raw_events'],wall_seconds=r['worker_wall'],cpu_seconds=r['worker_cpu'],stages=r['stages']) for r in results],key=lambda r:r['wall_seconds'],reverse=True)[:20],
        parent_rss_bytes=psutil.Process().memory_info().rss,reference_codes=selected,
        sections=['query_parse','normalization_shared_state','age_peak_statistics','bootstrap','parallel_tail','representation_IPC','IO_progress','validation_summary','resources'])
    finalization_started=time.perf_counter()
    final_pool=resources.enter_context(ThreadPoolExecutor(max_workers=2));final_writes=[]
    final_writes.append(final_pool.submit(write_json,root/'correctness.json',{**correct,'independent_reference_passed':False,'independent_reference_status':'pending'},atomic=False))
    label_valid=int(labels[c['label']].notna().sum())
    summary=(f'# {args.date} 机械撤单单日预检\n\n股票 {len(codes)} 只，因子 72 列，有效标签 {label_valid} 只。\n\n'
        '结果包括固定锚点、年龄结构、提交时段、三种块长各 128 次重采样、因果盘口状态和条件收益表。'
        '抽样区间描述股票内的条件测量误差；共同市场时钟冲击未被完整覆盖。单日结果不支持跨年稳定性判断。\n\n'
        '当前等待独立参考、guard 终态及 30 秒验收。全历史未经人工批准。\n')
    args.output.mkdir(exist_ok=True);final_writes.append(final_pool.submit((args.output/'summary.md').write_text,summary,encoding='utf-8'))
    from algobench.cancel_phase_prescreen_output import WRITTEN_HASHES
    hash_started=time.perf_counter()
    components={str(p.relative_to(staging)):(WRITTEN_HASHES[str(p)] if str(p) in WRITTEN_HASHES else file_hash(p)) for p in staging.rglob('*') if p.is_file()}
    profile['completion_inventory_seconds']=time.perf_counter()-hash_started
    final_writes.append(final_pool.submit(write_json,day_root/'completion.json',dict(status='complete',date=args.date,codes=codes,contract_hash=c['contract_hash'],files=components,
        factor_rows=len(factors),market_rows=len(markets),return_diagnostic_rows=len(diagnostics),history_authorized=args.mode=='history'),atomic=False))
    progress('business_complete')
    final_writes.append(final_pool.submit(write_json,root/'run_manifest.json',dict(business_complete=True,revision=args.expected_revision,contract=c,input_identity=identity,
        status_counts={s:sum(r['status']==s for r in results) for s in sorted({r['status'] for r in results})},
        numba_cache=os.environ.get('NUMBA_CACHE_DIR'),cache_state='fresh business process; OS/database cache not flushed; existing Numba cache disclosed by launcher',
        arrow_jemalloc_conf=os.environ.get('JE_ARROW_MALLOC_CONF'),arrow_memory_pool=pa.default_memory_pool().backend_name,
        python_bytecode_cache=sys.pycache_prefix,
        shared_sample_workspace=sample_store,shared_sample_shape=[3,3,len(descriptor_names()),len(codes),128],
        shared_sample_axes=['block_seconds','direction','descriptor','stock','replicate'],
        shared_sample_status='owned temporary workspace; persisted block statistics permit deterministic reconstruction',
        source_prefetch_capacity=c['queue'],source_transport='owned local Arrow IPC files; removed after worker completion',
        publication_staging=str(staging),publication_workers=2,worker_start_method=context.get_start_method(),daily_reduction_threads=11,daily_encoding_threads=1,
        progress_hot_path=str(args.progress_hot_path),scratch=str(args.scratch),reference_codes=selected,history_authorized=args.mode=='history'),atomic=False))
    for future in final_writes:future.result()
    final_pool.shutdown(wait=True)
    profile['finalization_before_profile_seconds']=time.perf_counter()-finalization_started
    write_json(root/'profile.json',profile,atomic=False)


def main():
    os.environ.setdefault('JE_ARROW_MALLOC_CONF','background_thread:false')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=['day','history'],default='day');p.add_argument('--date',default='2026-06-30')
    p.add_argument('--config',type=Path,default=ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    p.add_argument('--expected-revision',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--scratch',type=Path,required=True);p.add_argument('--progress-hot-path',type=Path,required=True)
    p.add_argument('--input-audit',type=Path,required=True);p.add_argument('--approval',type=Path)
    p.add_argument('--audit-only',action='store_true');p.add_argument('--business',action='store_true')
    p.add_argument('--history-day',action='store_true')
    p.add_argument('--reuse-history',type=Path,help='校验并复用既有历史运行根目录中的完整日')
    args=p.parse_args()
    if args.reuse_history and (args.mode!='history' or args.history_day or args.audit_only):
        raise ValueError('history reuse requires the history controller')
    if args.audit_only:
        c=load_contract(args.config);write_json(args.input_audit,audit_inputs(c,args.date));return 0
    if not args.business:
        if args.output.exists(): raise FileExistsError('fresh business output required')
        root=args.output.parent
        if (root/'timing.json').exists(): raise FileExistsError('fresh timing root required')
        command=[sys.executable,str(Path(__file__).resolve()),*sys.argv[1:],'--business']
        started=time.monotonic()
        process=subprocess.run(command,check=False)
        elapsed=time.monotonic()-started
        write_json(root/'timing.json',dict(full_day_wall_seconds=elapsed,exit_code=process.returncode,
            boundary='before fresh business Python start to process exit after persistent mandatory outputs',
            business_command=command))
        write_json(root/'PRESCREEN_RESULT.json',dict(business_complete=process.returncode==0,correctness_passed=False,
            performance_passed=False,review_ready=False,history_authorized=False,full_day_wall_seconds=elapsed,
            preliminary_time_gate=elapsed<=30.,failure_reasons=['independent correctness and guard finalization pending'] if process.returncode==0 else ['business failed']))
        return process.returncode
    c=load_contract(args.config)
    if c.get('research_lifecycle') == 'retired_after_point_estimate_acceptance':
        raise ValueError('机械撤单稳定性研究已结束，不再生成逐股bootstrap、uncertainty及配套研究明细；冻结因子评分使用正式因子入口')
    actual=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if actual!=args.expected_revision: raise ValueError('business revision mismatch')
    if subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip(): raise ValueError('business checkout must be clean')
    if args.mode=='history':
        approval=validate_approval(c,args.approval,args.expected_revision)
        approved_root=args.output.parents[3] if args.history_day else args.output.parent
        if str(approved_root.resolve())!=approval['output_root']: raise ValueError('approved result location mismatch')
        if args.history_day:
            identity=read_json(args.input_audit)
            if args.date not in identity['dates']:raise ValueError('unapproved history date')
            business_day(args,c,identity)
        else:run_history(args,c)
    else:
        if args.date!=c['benchmark_date']: raise ValueError('single-day date differs from frozen benchmark')
        business_day(args,c,read_json(args.input_audit))
    return 0


def reusable_history_days(root,c,approval,dates):
    """复用范围由批准记录绑定；失败日不在完整日期清单中。"""
    if root is None:return {},None
    root=Path(root).resolve()
    if approval.get('reuse_history_root')!=str(root):raise ValueError('history reuse root is not approved')
    revision=approval.get('reuse_history_revision')
    source_approval=validate_approval(c,root/'history_approval.json',revision)
    if source_approval['output_root']!=str(root):raise ValueError('source approval location mismatch')
    records=read_json(root/'output/completed_days.json')
    if [r['date'] for r in records]!=dates[:len(records)]:raise ValueError('reusable days must be a complete calendar prefix')
    reusable={}
    for record in records:
        day=record['date'];day_run=root/'output/runs'/day
        if Path(record['run_root']).resolve()!=day_run.resolve():raise ValueError('reusable day location mismatch')
        reusable[day]=day_run
    return reusable,revision


def validate_history_day(day_run,day,c,identity,revision):
    """完整输入身份、成功退出和所有必需产物共同决定日包能否进入汇总。"""
    day_root=day_run/'output'/('day='+day)
    completion=read_json(day_root/'completion.json')
    if (completion.get('status')!='complete' or completion.get('date')!=day
            or completion.get('codes')!=identity['codes'] or completion.get('contract_hash')!=c['contract_hash']):
        raise ValueError('history completion identity mismatch')
    manifest=read_json(day_run/'run_manifest.json')
    if (manifest.get('business_complete') is not True or manifest.get('revision')!=revision
            or manifest.get('input_identity')!=identity or manifest.get('contract')!=c):
        raise ValueError('historical run identity mismatch')
    timing=read_json(day_run/'timing.json')
    if timing.get('exit_code')!=0:raise ValueError('historical business exit was not successful')
    if read_json(day_run/'correctness.json').get('passed') is not True:raise ValueError('historical business invariants failed')
    required={'factor_diagnostics.parquet','market_states.parquet','evaluation_labels.parquet',
              'return_diagnostics.parquet','uncertainty.parquet','support_diagnostics.parquet',
              'age_block_statistics.parquet','peak_statistics.parquet','descriptor_correlations.parquet',
              'model_protocol.json','peak_shapes.svg','reduction_timing.json'}
    if not required.issubset(completion['files']):raise ValueError('history completion lacks required files')
    for relative,expected in completion['files'].items():
        target=(day_root/relative).resolve()
        if not target.is_relative_to(day_root.resolve()):raise ValueError('history completion path escapes day root')
        if file_hash(target)!=expected:raise ValueError('history completion file mismatch')
    return dict(date=day,run_root=str(day_run),stocks=len(identity['codes']),
                full_day_wall_seconds=timing['full_day_wall_seconds'],revision=revision)


def run_history(args,c):
    import pandas as pd
    from evaluate_cancel_phase_prescreen import summarize_history
    from cancel_phase_prescreen_history import diagnostic_models,model_period_summary,HistoryProjectionStore
    from algobench.cancel_phase_prescreen_output import persist_parquet
    base=read_json(args.input_audit)
    from run_open5m_cancel_phase_panel import digest
    if len(base['dates'])!=c['history_days'] or base['dates_hash']!=c['dates_hash'] or digest(base['dates'])!=c['dates_hash']:raise ValueError('history calendar mismatch')
    reusable,reuse_revision=reusable_history_days(args.reuse_history,c,read_json(args.approval),base['dates'])
    args.output.mkdir(parents=True,exist_ok=False)
    inventory=[]
    projection=HistoryProjectionStore(args.progress_hot_path.parent/'history-projections')
    with projection:
        for day in base['dates']:
            write_json(args.progress_hot_path,dict(stage='validate_reusable_day' if day in reusable else 'audit_day',
                date=day,completed_days=len(inventory),total_days=len(base['dates']),monotonic=time.monotonic()))
            identity=audit_inputs(c,day,global_identity=base)
            if day in reusable:
                day_run=reusable[day]
                record=validate_history_day(day_run,day,c,identity,reuse_revision)
                projection.add_day(day_run/'output'/('day='+day))
                inventory.append({**record,'reused':True})
                write_json(args.output/'completed_days.json',inventory)
                continue
            day_run=args.output/'runs'/day;day_run.mkdir(parents=True)
            hot=args.progress_hot_path.parent/'days'/day;hot.mkdir(parents=True,exist_ok=False)
            scratch=args.scratch/day;scratch.mkdir(parents=True,exist_ok=False)
            audit=day_run/'input_identities.json';write_json(audit,identity)
            command=[sys.executable,str(Path(__file__).resolve()),'--mode','history','--history-day',
                '--date',day,'--config',str(args.config),'--expected-revision',args.expected_revision,
                '--output',str(day_run/'output'),'--scratch',str(scratch),'--progress-hot-path',str(hot/'progress.json'),
                '--input-audit',str(audit),'--approval',str(args.approval)]
            last=None
            with (day_run/'business.log').open('wb') as log:
                child=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT)
                try:
                    while child.poll() is None:
                        try:child.wait(timeout=5)
                        except subprocess.TimeoutExpired:pass
                        if (hot/'progress.json').exists():
                            progress=read_json(hot/'progress.json')
                            if progress!=last:
                                write_json(args.progress_hot_path,{**progress,'completed_days':len(inventory)});last=progress
                except BaseException:
                    child.terminate();child.wait(timeout=30);raise
            if child.returncode:raise RuntimeError(f'history business failed on {day}; evidence retained at {day_run}')
            day_root=day_run/'output'/('day='+day)
            record=validate_history_day(day_run,day,c,identity,args.expected_revision)
            projection.add_day(day_root)
            inventory.append({**record,'reused':False})
            write_json(args.output/'completed_days.json',inventory)
            # 仅释放本轮新建、已完成持久核验的共享数组，日志和日包继续保留。
            shared=hot/'bootstrap.npy'
            if shared.resolve().parent!=hot.resolve():raise ValueError('shared workspace ownership mismatch')
            if shared.exists():shared.unlink()
            import shutil
            staging=hot/('day='+day)
            if staging.resolve().parent!=hot.resolve():raise ValueError('staging ownership mismatch')
            if staging.exists():shutil.rmtree(staging)
            write_json(day_run/'hot_cleanup.json',dict(verified_persistent_completion=True,removed=[str(shared),str(staging)]))
    started=time.perf_counter()
    daily_digest=projection.write_daily(args.output/'daily_return_diagnostics.parquet')
    summaries=[];model_parts=[];fits=[]
    markets=projection.read('markets');labels=projection.read('labels')
    for direction in ('total','buy','sell'):
        day_table=projection.read('daily_'+direction)
        summaries.append(summarize_history(day_table));del day_table
        factor_table=projection.read('factors_'+direction)
        part,side_fits=diagnostic_models(factor_table,markets,labels,c)
        model_parts.append(part);fits.extend(side_fits);del factor_table
    persist_parquet(pd.concat(summaries,ignore_index=True),args.output/'period_summary.parquet')
    model_daily=pd.concat(model_parts,ignore_index=True)
    persist_parquet(model_daily,args.output/'model_daily.parquet')
    persist_parquet(model_period_summary(model_daily),args.output/'model_period_summary.parquet')
    write_json(args.output/'model_fits.json',fits)
    write_json(args.output/'history_summary_timing.json',dict(seconds=time.perf_counter()-started,
        projection_root=str(projection.root),assembly='local Arrow projections; one direction at a time'))
    (args.output/'prescreen_decisions.md').write_text(
        '# 机械撤单历史预检\n\n逐日及日期等权的全年、季度、HAC 表已完成。模型按 2024→2025、2024—2025→2026H1 顺序训练评价，'
        '全部中心、尺度与折点只取训练期。历史已经被查看，结果属于历史诊断。\n\n'
        '保留全部描述符和中间组；研究取舍须结合分期稳定性、共同样本损失、支持度、测量误差与方向不对称，不能按单一显著性筛选。\n',encoding='utf-8')
    from algobench.cancel_phase_prescreen_output import WRITTEN_HASHES
    expected={'daily_return_diagnostics.parquet':daily_digest}
    for name in ('period_summary.parquet','model_daily.parquet','model_period_summary.parquet'):
        expected[name]=WRITTEN_HASHES[str(args.output/name)]
    for name,digest in expected.items():
        if file_hash(args.output/name)!=digest:raise ValueError('historical summary persistence mismatch: '+name)
    write_json(args.output/'history_completion.json',dict(status='complete',dates=base['dates'],dates_hash=c['dates_hash'],
        contract_hash=c['contract_hash'],revision=args.expected_revision,history_authorized=True,summary_files=expected))
    if projection.root.resolve().parent!=args.progress_hot_path.parent.resolve():raise ValueError('historical projection ownership mismatch')
    del markets,labels
    import gc,shutil
    gc.collect();shutil.rmtree(projection.root)


if __name__=='__main__':
    raise SystemExit(main())
