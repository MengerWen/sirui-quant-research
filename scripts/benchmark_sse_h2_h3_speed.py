"""Bounded workload selection, cold SQL grading and SSE calibration comparison."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import time
import tempfile

import _bootstrap
import numpy as np
import pandas as pd
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import cfg, Budget
from algobench.anchors.sse_reference import reference_root, load_reference
from algobench.formal_sse_inputs import load_memory_day
from algobench.formal_model328_manifest import content_hash
from algobench.durable_control import durable_json
from sirui_trading_window import active_monotonic
from run_sse_public340_calibration import Calibration, parse_args as calibration_args, canonical, sha, signed
from algobench.formal_sse_calibration_records import read_day_receipt

REPO=Path(__file__).resolve().parents[1]
CONTROL=Path('/home/wenjie/.local/state/sirui/sse-h2-h3-speed-20261027')
OUTPUT=Path('/home/wenjie/hdd-store/outputs/sirui/sse-h2-h3-speed-20261027')
HOT=Path('/tmp/wenjie-sse-h2-h3-speed-20261027')


def persist(name, value, *, retain_control=True):
    local=CONTROL/name
    durable_json(local,value)
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    publication.upload(local,OUTPUT/name)
    if publication.readback_sha256(OUTPUT/name)!=sha(local):
        raise ValueError('speed evidence readback differs')
    # Workload projection still reads its control input; completed diagnostics use S3.
    if not retain_control:
        local.unlink()
    return value


def select_workload(frame, excluded, *, strata=3):
    if frame.date.nunique()!=601 or frame.duplicated(['date','code']).any():
        raise ValueError('workload proxy requires all 601 PIT dates')
    proxy='num_trades' if 'num_trades' in frame and pd.to_numeric(frame.num_trades,errors='coerce').notna().all() else 'volume'
    numeric=pd.to_numeric(frame[proxy],errors='raise')
    if numeric.isna().any() or not np.isfinite(numeric).all() or (numeric<0).any():
        raise ValueError('workload proxy contains unknown values')
    daily=frame.assign(proxy=numeric).groupby('date',sort=True).agg(proxy=('proxy','sum'),
        stock_max=('proxy','max'), stocks=('code','size')).reset_index()
    eligible=daily.loc[~daily.date.isin(excluded)].sort_values(['proxy','date'],kind='stable')
    selected=[]
    for probability in np.linspace(.15,.9,strata):
        center=int(round(probability*(len(eligible)-1)))
        index=eligible.index[center]
        base=eligible.loc[index]
        peers=eligible.loc[eligible.date.ne(base.date)].assign(distance=lambda x:abs(x.proxy-base.proxy)).sort_values(['distance','date'],kind='stable')
        peer=peers.iloc[0]
        selected.append(dict(probability=float(probability),baseline_date=base.date,
            concurrent_date=peer.date,proxy=float(base.proxy),paired_proxy=float(peer.proxy),
            paired_relative_difference=float(abs(peer.proxy/base.proxy-1))))
    return dict(proxy=proxy,unit='full_day_L1_raw_'+proxy,selected=selected,
        dates=sorted(row['baseline_date'] for row in selected),
        sql_grade_3_dates=sorted(row['concurrent_date'] for row in selected),
        full_proxy_total=float(daily.proxy.sum()),days=daily.to_dict('records'))


def inventory(args):
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    catalog=publication.read_json('/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/phases/catalog.json')
    dates=sorted(catalog['days'])
    frame=load_reference(reference_root(cfg()),dates)
    audit=json.loads((REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json').read_text())
    excluded=sorted({row['date'] for row in audit['days']} | {'2024-12-30','2024-10-09','2024-10-10'})
    result=select_workload(frame,excluded)
    result.update(revision=args.expected_revision,excluded_known_hot_dates=excluded,
        reference_identity=frame.attrs['xshg_reference_identity'])
    history={row['date']:sum(row['raw_rows'].values()) for row in audit['days']}
    proxy={row['date']:row['proxy'] for row in result['days']}
    pairs=[(proxy[day],value) for day,value in history.items() if day in proxy]
    result['historical_proxy_vs_rows']=dict(dates=len(pairs),pearson=float(np.corrcoef(np.array(pairs).T)[0,1]),
        observations=[dict(date=day,proxy=proxy[day],raw_rows=value) for day,value in history.items() if day in proxy])
    engineering=Path('/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/p75-r01/summary.json')
    bundle,digest=publication.read_json(engineering,with_sha256=True)
    result['engineering_kernel']=dict(path=str(engineering),sha256=digest,scales=bundle['pilot_scales'])
    persist('workload.json',result)
    print(json.dumps({k:v for k,v in result.items() if k!='days'}),flush=True)


def sql_grade(args):
    if os.getuid()!=1005 or args.grade<2:
        raise ValueError('SQL grading is restricted to wenjie and starts at two')
    from snapshot.account_sql import configure_account_sql
    from run_sse_adapter_acceptance import scope_sample
    definition=json.loads((CONTROL/'workload.json').read_text())
    selected=args.dates or definition['sql_grade_3_dates']
    series=getattr(args,'sql_series',None)
    label='sql-'+(series+'-' if series else '')+str(args.grade)
    result_name='sql-grade-'+(series+'-' if series else '')+str(args.grade)+'.json'
    if (CONTROL/result_name).exists():
        raise FileExistsError('SQL grade evidence already exists: '+result_name)
    ledger=CONTROL/'cold-read-ledger.json'
    previous=json.loads(ledger.read_text()) if ledger.exists() else []
    if set(selected)&set(previous):
        raise ValueError('a SQL cold date may be read only once')
    capacity_args=calibration_args(['--output',str(OUTPUT/label),
        '--control',str(CONTROL/label), '--hot',str(HOT/label),
        '--expected-revision',args.expected_revision,'--dates',*selected,'--timing-only'])
    admission=Calibration(capacity_args).capacity()
    persist(label+'-admission.json',admission)
    configured=configure_account_sql(args.grade)
    budget=Budget(CONTROL/(label+'-query-budget'))
    budget.value['XSHG'].update(max_queries=500*len(selected),max_bytes=5_000_000_000*len(selected))
    budget.install('sse-h2-h3-cold-sql-grade')
    records=[]
    model=None
    if args.page_workload_model is not None:
        from algobench.formal_sse_inputs import workload_page_hints
        from run_sse_public340_calibration import check_signed
        model=check_signed(ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True).read_json(args.page_workload_model))
        reference=load_reference(reference_root(cfg()),selected)
        if reference.attrs['xshg_reference_identity']!=model['reference_identity']:
            raise ValueError('cold page model source identity differs')
    for day in selected:
        previous.append(day)
        durable_json(ledger,previous)
        before=scope_sample()
        raw,telemetry=load_memory_day(day,maximum_bytes=16*1024**3,
            arrow_threads=args.parser_threads,
            page_density_history_path=CONTROL/label/'paging-density.json',
            workload_by_code=None if model is None else workload_page_hints(reference.loc[reference.date.eq(day)],model),
            workload_target=args.page_workload_target)
        after=scope_sample()
        rows=sum(item['retained_rows'] for item in telemetry['tables'])
        records.append(dict(date=day,rows=rows,seconds=telemetry['elapsed_seconds'],
            rows_per_second=rows/telemetry['elapsed_seconds'],cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
            telemetry=telemetry))
        del raw
        persist(result_name,dict(revision=args.expected_revision,configuration=configured,records=records,
            parser_threads=args.parser_threads,
            page_workload_model=None if model is None else model['content_sha256'],page_workload_target=args.page_workload_target))
        print(json.dumps(records[-1]),flush=True)


def paging_model(args):
    from algobench.formal_sse_inputs import TABLES
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    root=OUTPUT/(args.baseline or 'r11-python-base-r01')
    complete=publication.read_json(root/'COMPLETE.json')
    reference=load_reference(reference_root(cfg()),complete['dates'])
    proxy=reference.loc[:,['date','code','num_trades']].copy()
    proxy['num_trades']=pd.to_numeric(proxy.num_trades,errors='raise')
    if not np.isfinite(proxy.num_trades.to_numpy(float)).all() or proxy.num_trades.lt(0).any():
        raise ValueError('page model requires finite full-day trade counts')
    rows=[]
    bytes_per_row={table:[] for table in TABLES}
    for day in complete['dates']:
        receipt=read_day_receipt(publication,root,'kernel',day)
        for stock in publication.read_json(receipt['artifacts']['stocks']['path']):
            rows.append(dict(date=day,code=stock['code'],**{table:stock.get('rows',{}).get(table,0) for table in TABLES}))
        for table in receipt['timing']['extraction']['tables']:
            if table['read_rows']>0:bytes_per_row[table['table']].append(table['bytes_read']/table['read_rows'])
    samples=proxy.merge(pd.DataFrame(rows),on=['date','code'],validate='one_to_one')
    grouped=samples.groupby('code',sort=True)[['num_trades',*TABLES]].sum()
    ridge=max(1.,float(grouped.num_trades.median()))
    tables={}
    for table in TABLES:
        ratio=float(samples[table].sum()/samples.num_trades.sum())
        coefficients=(grouped[table]+ridge*ratio)/(grouped.num_trades+ridge)
        tables[table]=dict(global_ratio=ratio,by_code={str(code):float(value) for code,value in coefficients.items()},
            bytes_per_row=max(bytes_per_row[table]),floor_rows=50.)
    workload=json.loads((CONTROL/'workload.json').read_text())
    ledger=set(json.loads((CONTROL/'cold-read-ledger.json').read_text()))
    ledger.update(workload['excluded_known_hot_dates'])
    grade=publication.read_json(OUTPUT/'sql-grade-paging-v2-3.json')
    by_day={row['date']:row for row in workload['days']}
    eligible=[row for row in workload['days'] if row['date'] not in ledger]
    pairs=[]
    for incumbent in grade['records']:
        target=by_day[incumbent['date']]
        selected=min(eligible,key=lambda row:(abs(row['proxy']/target['proxy']-1),row['date']))
        eligible.remove(selected)
        pairs.append(dict(baseline_date=incumbent['date'],candidate_date=selected['date'],
            relative_proxy_difference=float(selected['proxy']/target['proxy']-1)))
    result=signed(dict(schema_version='sse-code-page-workload-v1',revision=args.expected_revision,
        source_run=str(root),source_complete_sha256=complete['content_sha256'],
        reference_identity=reference.attrs['xshg_reference_identity'],tables=tables,ridge_proxy=ridge,
        cold_date_pairs=pairs,cold_dates=sorted(row['candidate_date'] for row in pairs),
        training_stock_days=len(samples),raw_rows_persisted=False))
    persist('r11-page-workload-model.json',result)
    print(json.dumps({key:value for key,value in result.items() if key!='tables'}),flush=True)


def same_bits(left,right):
    if isinstance(left,dict) and isinstance(right,dict):
        return set(left)==set(right) and all(same_bits(left[key],right[key]) for key in left)
    if isinstance(left,list) and isinstance(right,list):
        return len(left)==len(right) and all(same_bits(a,b) for a,b in zip(left,right))
    if type(left) is not type(right):
        return False
    if isinstance(left,float):
        return np.float64(left).tobytes()==np.float64(right).tobytes()
    return left==right


def compare_gateway_szse(args):
    from dataclasses import asdict
    from algobench.formal_exactness import frame_input_identities
    from snapshot.io import TABLE_COLUMNS
    from snapshot.query_plan import QueryPlan, load_raw_day
    if os.getuid()!=1005:
        raise ValueError('gateway regression is restricted to wenjie')
    name='gateway-szse-comparison.json'
    if (CONTROL/name).exists():
        raise FileExistsError('gateway regression evidence already exists')
    class SzseBudget(Budget):
        def reserve(self,market='XSHE'):
            return super().reserve(market)
        def record(self,row,market='XSHE'):
            return super().record(row,market)
    budget=SzseBudget(CONTROL/'gateway-szse-query-budget')
    budget.value['XSHE'].update(max_queries=20,max_bytes=1_500_000_000)
    budget.install('sse-owned-gateway-szse-regression')
    date='2026-06-30'
    codes=('000001','000002','000005')
    records=[]
    for width,adaptive in ((1,False),(3,True)):
        plan=QueryPlan.for_research(date,codes,tables=tuple(TABLE_COLUMNS),
            data_time_upper_bound=date+' 09:35:00',code_range_page_size=width,
            adaptive_page_size=adaptive)
        telemetry=[]
        raw=load_raw_day(plan,arrow_threads=4,telemetry_sink=telemetry.append)
        if raw.parent_retained_bytes()>256*1024**2:
            raise ValueError('gateway regression exceeded its RAM allowance')
        identities={table:{code:frame_input_identities(frame)['multiset']
            for code,frame in frames.items()} for table,frames in raw.table_frames.items()}
        records.append(dict(width=width,adaptive=adaptive,identities=identities,
            telemetry=[asdict(row) for row in telemetry]))
        del raw
    if not same_bits(records[0]['identities'],records[1]['identities']):
        raise ValueError('SZSE gateway input multiset, dtype or null mask differs')
    result=signed(dict(schema_version='gateway-szse-regression-v1',
        revision=args.expected_revision,date=date,codes=codes,passed=True,
        account='wenjie',raw_persisted=False,cold_timing=False,records=records))
    persist(name,result)
    print(json.dumps(result),flush=True)


def compare_daily_outputs(publication,roots,dates,*,phases=('kernel','structural')):
    from run_sse_public340_calibration import check_signed
    from build_open5m_selected_date_calibration_result import _selected_runs
    fields=('code','status','reason','rows','input_identity','phase_present','events','orders','kernel',
        'support_identity','variant_identity','censoring','special_positive_gap_edges')
    checks=[]
    for phase in phases:
        for day in dates:
            receipts=[check_signed(read_day_receipt(publication,root,phase,day)) for root in roots]
            for field in ('expected_stock_days','passed_stock_days','status_counts','input_content_sha256','censoring','special_positive_gap_edges'):
                if not same_bits(receipts[0][field],receipts[1][field]):
                    raise ValueError('daily scientific aggregate differs: '+phase+'/'+day+'/'+field)
            stock_rows=[publication.read_json(row['artifacts']['stocks']['path']) for row in receipts]
            science=[[{key:row[key] for key in fields if key in row} for row in records] for records in stock_rows]
            if not same_bits(*science):
                raise ValueError('stock support, input or scientific receipt differs: '+phase+'/'+day)
            with tempfile.TemporaryDirectory(prefix='bit-compare-',dir=HOT) as temporary:
                local=[]
                for i,row in enumerate(receipts):
                    reference=row['artifacts']['supports']
                    path=Path(temporary)/str(i)
                    publication.stage_verified(reference['path'],path,expected_sha256=reference['sha256'],maximum_bytes=4*1024**3)
                    local.append(path)
                import pyarrow.ipc as ipc
                import pyarrow as pa
                with pa.memory_map(str(local[0]),'r') as source:
                    reader=ipc.open_file(source)
                    descriptors=json.loads(reader.schema.metadata[b'support_descriptors'])
                    names=sorted({row['name'] for row in descriptors})
                restored=[_selected_runs(path,names,kinds=('support','stock','grouped')) for path in local]
                arrays=[{(kind,name,key):run for kind,name,key,run in values} for _,values in restored]
                if set(arrays[0])!=set(arrays[1]):
                    raise ValueError('support inventory differs')
                for key in arrays[0]:
                    a,b=arrays[0][key],arrays[1][key]
                    if (a.eligible_observations!=b.eligible_observations or a.values.dtype!=b.values.dtype
                            or a.weights.dtype!=b.weights.dtype or a.values.shape!=b.values.shape
                            or a.values.tobytes()!=b.values.tobytes() or a.weights.tobytes()!=b.weights.tobytes()):
                        raise ValueError('persisted support bits differ: '+str(key))
            if phase=='structural':
                sources=[publication.read_json(row['artifacts']['f40_sources']['path']) for row in receipts]
                from sse_f40_exactness import compare_fact_sources
                fact_proof=compare_fact_sources(publication,receipts,sources,HOT)
            checks.append(dict(phase=phase,date=day,persisted_support_arrays=len(arrays[0]),passed=True,
                **(dict(f40_facts=fact_proof) if phase=='structural' else {})))
    return checks


def compare(args):
    from run_sse_public340_calibration import check_signed
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    roots=[OUTPUT/args.baseline,OUTPUT/args.candidate]
    completed=[check_signed(publication.read_json(root/'COMPLETE.json')) for root in roots]
    dates=completed[0]['dates']
    if completed[1]['dates']!=dates:
        raise ValueError('comparison dates differ')
    checks=compare_daily_outputs(publication,roots,dates)
    from calibrate_open5m_f40_stages import _load_sources
    from sse_f40_exactness import validate_stage_binding
    sources_by_root=[_load_sources(root,dates,complete['revision']) for root,complete in zip(roots,completed)]
    runtime=[publication.read_json(root/'runtime_parameters.json') for root in roots]
    if not same_bits(completed[0]['acceptance'],completed[1]['acceptance']):
        raise ValueError('runtime resolver acceptance coverage differs')
    for field in ('schema_version','scope_sha256','timing_only','execution_policy','parameters'):
        if not same_bits(runtime[0][field],runtime[1][field]):
            raise ValueError('runtime values differ')
    structures=[value['structural_calibration'] for value in runtime]
    for field in ('parameter_groups','response_variant_quantiles','kernel_values_used'):
        def remove_locations(value):
            if isinstance(value,dict):
                return {k:remove_locations(v) for k,v in value.items() if k not in
                    ('stage_evidence','wall_seconds','phase_wall_seconds','daily_receipt_hashes')}
            if isinstance(value,list):
                return [remove_locations(v) for v in value]
            return value
        if not same_bits(remove_locations(structures[0][field]),remove_locations(structures[1][field])):
            raise ValueError('full-period group or runtime content differs: '+field)
    frozen=[publication.read_json(root/'FROZEN_KERNEL_SCALE_BUNDLE.json') for root in roots]
    if not same_bits(frozen[0]['scales'],frozen[1]['scales']):
        raise ValueError('hierarchical six-kernel reduction differs')
    for field in ('date_medians.json',):
        if not same_bits(publication.read_json(roots[0]/field),publication.read_json(roots[1]/field)):
            raise ValueError('date reduction differs')
    for a,b in zip(structures[0]['f40_stages']['stages'],structures[1]['f40_stages']['stages']):
        if not same_bits({k:v for k,v in a.items() if k!='daily_receipt_hashes'},
                {k:v for k,v in b.items() if k!='daily_receipt_hashes'}):
            raise ValueError('F40 stage quantiles differ')
        stage=a['stage']
        for day in dates:
            paths=[root/'f40/f40_stages'/stage/('date='+day) for root in roots]
            records=[publication.read_json(path/'receipt.json') for path in paths]
            for record,sources in zip(records,sources_by_root):validate_stage_binding(record,sources[day][1])
            for field in ('schema_version','stage','parameters','eligible','counts','completed_stocks'):
                if not same_bits(records[0][field],records[1][field]):
                    raise ValueError('F40 stage scientific receipt differs: '+stage+'/'+day+'/'+field)
            with tempfile.TemporaryDirectory(prefix='f40-bit-compare-',dir=HOT) as temporary:
                files=[]
                for i,(path,record) in enumerate(zip(paths,records)):
                    local=Path(temporary)/str(i)
                    publication.stage_verified(path/'supports.npz',local,
                        expected_sha256=record['support_sha256'],maximum_bytes=4*1024**3)
                    files.append(local)
                    audit=Path(temporary)/(str(i)+'.jsonl')
                    publication.stage_verified(path/'stock_audit.jsonl',audit,
                        expected_sha256=record['audit_sha256'],maximum_bytes=64*1024**2)
                with np.load(files[0],allow_pickle=False) as left,np.load(files[1],allow_pickle=False) as right:
                    if set(left.files)!=set(right.files) or any(left[key].dtype!=right[key].dtype
                            or left[key].shape!=right[key].shape or left[key].tobytes()!=right[key].tobytes() for key in left.files):
                        raise ValueError('F40 stage support bits differ: '+stage+'/'+day)
                audits=[[{key:value for key,value in json.loads(line).items() if key not in
                    ('worker_pid','worker_process_peak_rss_bytes','worker_wall_seconds')}
                    for line in (Path(temporary)/(str(i)+'.jsonl')).read_text().splitlines()] for i in range(2)]
                if not same_bits(*audits):
                    raise ValueError('F40 stock scientific audit differs: '+stage+'/'+day)
            checks.append(dict(phase='f40_'+stage,date=day,passed=True))
    result=signed(dict(passed=True,baseline=args.baseline,candidate=args.candidate,checks=checks,
        covered=['stock_values_weights','input_multiset','support_identity','f40_facts','date_and_period_reductions',
            'six_kernels','eight_groups','runtime_values','scientific_counts']))
    persist(args.candidate+'-comparison.json',result)
    print(json.dumps(result),flush=True)


def steady_effective_cores(samples,times,*,inflight):
    if len(samples)<2 or len(times)<3 or not all(
            {'compute_started_active_seconds','ended_active_seconds'}<=row.keys() for row in times):
        raise ValueError('overlap projection requires sampled phase CPU and day boundaries')
    ordered=sorted(times,key=lambda row:row['compute_started_active_seconds'])
    cycles=[dict(start_active_seconds=row['compute_started_active_seconds'],
        end_active_seconds=max(row['ended_active_seconds'],following['compute_started_active_seconds']))
        for row,following in zip(ordered[1:-1],ordered[2:])]
    boundaries=sorted({value for row in cycles for value in row.values()})
    sampled_time=np.array([row['active_seconds'] for row in samples],float)
    sampled_cpu=np.array([row['cpu_seconds'] for row in samples],float)
    if (not np.isfinite(sampled_time).all() or not np.isfinite(sampled_cpu).all()
            or np.any(np.diff(sampled_time)<=0) or np.any(np.diff(sampled_cpu)<0)
            or not all(np.isfinite(boundaries)) or np.any(np.diff(boundaries)<=0)
            or boundaries[0]<sampled_time[0] or boundaries[-1]>sampled_time[-1]):
        raise ValueError('day cycle boundaries require monotone samples covering every boundary')
    for row in cycles:
        a,b=row['start_active_seconds'],row['end_active_seconds']
        if b<=a:raise ValueError('complete day cycle must end after its compute start')
        row.update(seconds=b-a,cpu_seconds=float(np.interp(b,sampled_time,sampled_cpu)
            -np.interp(a,sampled_time,sampled_cpu)))
        row['effective_cores']=min(16.,row['cpu_seconds']/row['seconds'])
    # 多日在途的完整周期会相交；按区间并集积分，交叠CPU只计一次。
    intervals=[]
    for row in cycles:
        a,b=row['start_active_seconds'],row['end_active_seconds']
        if intervals and a<=intervals[-1][1]:intervals[-1][1]=max(intervals[-1][1],b)
        else:intervals.append([a,b])
    seconds=sum(b-a for a,b in intervals)
    cpu=sum(float(np.interp(b,sampled_time,sampled_cpu)-np.interp(a,sampled_time,sampled_cpu)) for a,b in intervals)
    if seconds<1 or cpu<=0:
        raise ValueError('complete day cycles have insufficient sampled evidence')
    return dict(seconds=seconds,cpu_seconds=cpu,effective_cores=min(16.,cpu/seconds),
        boundary='complete_interior_day_intervals_with_handoff_union',
        cycle_boundaries=boundaries,cycle_intervals=intervals,cycles=cycles,configured_inflight_days=inflight)


def complete_dispatch_cycles(samples,jobs,*,inflight):
    ordered=sorted(jobs,key=lambda row:row['compute_started_active_seconds'])
    if inflight<1 or len(ordered)<3*inflight:
        raise ValueError('complete dispatch cycles require three full scheduling waves')
    times=np.array([row['active_seconds'] for row in samples],float)
    cpus=np.array([row['cpu_seconds'] for row in samples],float)
    starts=np.array([row['compute_started_active_seconds'] for row in ordered],float)
    ends=np.array([row['ended_active_seconds'] for row in ordered],float)
    if (len(times)<2 or not np.isfinite(times).all() or not np.isfinite(cpus).all()
            or not np.isfinite(starts).all() or not np.isfinite(ends).all() or np.any(ends<starts)
            or np.any(np.diff(times)<=0)
            or np.any(np.diff(cpus)<0) or np.any(np.diff(starts)<=0)
            or starts[0]<times[0] or max(ends)>times[-1]):
        raise ValueError('dispatch cycles require monotone samples covering every middle boundary')
    cycles=[]
    for a,b in zip(starts[inflight:-inflight],starts[inflight+1:len(starts)-inflight+1]):
        cpu=float(np.interp(b,times,cpus)-np.interp(a,times,cpus))
        cycles.append(dict(start_active_seconds=float(a),end_active_seconds=float(b),seconds=float(b-a),
            cpu_seconds=cpu,effective_cores=min(16.,cpu/(b-a))))
    seconds=sum(row['seconds'] for row in cycles);cpu=sum(row['cpu_seconds'] for row in cycles)
    if seconds<1 or cpu<=0:raise ValueError('middle dispatch cycles have insufficient sampled evidence')
    return dict(seconds=seconds,cpu_seconds=cpu,effective_cores=min(16.,cpu/seconds),cycles=cycles,
        boundary='complete_middle_dispatch_to_next_dispatch_cycles',configured_inflight_days=inflight,
        excluded_fill_jobs=inflight,excluded_drain_jobs=inflight,
        cycle_intervals=[[row['start_active_seconds'],row['end_active_seconds']] for row in cycles])


def proportional_backtest(proxies,observed):
    x,y=np.asarray(proxies,float),np.asarray(observed,float)
    errors=[((y.sum()-y[i])/(x.sum()-x[i])*x[i])/y[i]-1 for i in range(len(x))]
    return dict(pearson=float(np.corrcoef(x,y)[0,1]),leave_one_out_relative_errors=errors,
        maximum_absolute_relative_error=max(abs(value) for value in errors))


def anchor_configuration(args, target, day, engineering, research_sha):
    options=['--output',str(OUTPUT/target),'--control',str(CONTROL/target),
        '--hot',str(HOT/target),'--expected-revision',args.expected_revision,'--timing-only','--dates',day,
        '--engineering-kernel',str(engineering/'summary.json'),'--engineering-kernel-sha256',research_sha,
        '--overlap-days','3','--batch-input-identities','--sql-limit','3',
        '--parser-threads',str(getattr(args,'parser_threads',4))]
    if args.pair_native_build is not None:
        options.extend(['--pair-native-build',str(args.pair_native_build),'--pair-native-threads',str(args.pair_native_threads)])
    for name in ('pair_dispatch_policy','pair_dispatch_build','priority_build','f40_assignment_build','exact_object_build','event_order_build'):
        value=getattr(args,name,None)
        if value is not None:options.extend(['--'+name.replace('_','-'),str(value)])
    if getattr(args,'page_workload_model',None) is not None:
        options.extend(['--page-workload-model',str(args.page_workload_model),
            '--page-workload-target',str(args.page_workload_target)])
    settings=calibration_args(options)
    from snapshot.resource_ledger import ResourceLedger
    settings.resource_ledger=ResourceLedger(str(settings.hot/'anchor-resource-ledger'),16,64*1024**3)
    return settings


def anchor(args):
    import gc
    import run_sse_public340_calibration as job
    from algobench.formal_factor_resources import observe_scope_resources
    resources=observe_scope_resources()
    if os.getuid()!=1005 or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('P75 anchor requires the wenjie sixteen-core guard')
    from build_open5m_selected_date_calibration_result import _selected_runs
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.formal_lifecycle_accel import prepare_lifecycle_kernel
    from algobench.formal_real_data_calibration import _prepare_structural_numeric_kernels
    prepare_event_prestate_kernel();prepare_lifecycle_kernel();_prepare_structural_numeric_kernels()
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    reference=Path('/home/wenjie/hdd-store/outputs/sirui/sse-public-v5-calibration-pilot-20261024/p75-r01')
    original,original_sha=publication.read_json(reference/'summary.json',with_sha256=True)
    if original_sha!='00eabff0733c5279e143bcdb45894ee0ef31a21bc381f794dbaa29529347b41c':
        raise ValueError('P75 r01 reference identity differs')
    engineering=Path('/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/p75-r01')
    research,research_sha=publication.read_json(engineering/'summary.json',with_sha256=True)
    if research_sha!='4856863f8fdc851a7a3dea437b5868badbfb208f1796f9f098f092fa38eaf947':
        raise ValueError('independent public-order reference identity differs')
    target=args.candidate or 'anchor-r01'
    day='2026-06-30'
    settings=anchor_configuration(args,target,day,engineering,research_sha)
    campaign=Calibration(settings)
    dates,members,catalog=campaign.references()
    campaign.publish('admission.json',campaign.capacity())
    codes=sorted(row['code'] for row in original['kernel_records'])
    if len(codes)!=2296 or not set(codes)<=set(members[day]):
        raise ValueError('P75 reference requires all 2296 registered stock keys')
    from snapshot.account_sql import configure_account_sql
    configure_account_sql(3)
    budget=Budget(settings.control/'query-budget')
    budget.install('sse-p75-correctness-anchor')
    settings.retain_day_memory=True
    try:
        receipt=None if args.mode=='profile' else campaign.accepted('kernel',day)
        if args.mode=='profile':
            campaign.prepare_day('kernel',day,codes,catalog,None)
        elif receipt is None:
            receipt=campaign.collect_day('kernel',day,codes,catalog,None)
        else:
            campaign.prepare_day('kernel',day,codes,catalog,None)
        if args.mode=='profile':
            import cProfile,pstats
            import algobench.formal_bbo_matching as matching
            matching._PRUNED_ACTION_BLOCK=args.response_block_size
            matching._PRUNED_TIME_BUCKET_NS=args.response_time_bucket_ns
            code=max(codes,key=lambda item:sum(len(job.STATE['raw'].table_frames[name].get(item,())) for name in job.FIELDS))
            job.STATE.update(phase='structural',scales=research['pilot_scales'],hot=settings.hot/'profile')
            job.STATE['hot'].mkdir(parents=True,exist_ok=True)
            profiler=cProfile.Profile()
            row=profiler.runcall(job.measured_stock_worker,code)
            job.validate_stock_rows([row],[code])
            prior=next(item for item in research['structural_records'] if item['code']==code)
            if (not same_bits(row['support_identity'],{key:prior['support_identity'][key] for key in row['support_identity']})
                    or not same_bits(row['variant_identity'],prior['variant_identity'])):
                raise ValueError('profile candidate changed signed P75 supports')
            accepted=publication.read_json(OUTPUT/'anchor-r01/ANCHOR.json')
            previous=next(item for item in accepted['heavy_checks'][0]['science'] if item['code']==code)
            if not same_bits(row['censoring'],previous['censoring']) or not same_bits(row['f40_source'],previous['f40_source']):
                raise ValueError('profile candidate changed P75 D9 or F40 facts')
            stats=pstats.Stats(profiler)
            functions=[dict(file=key[0],line=key[1],function=key[2],primitive_calls=value[0],calls=value[1],
                self_seconds=value[2],cumulative_seconds=value[3]) for key,value in stats.stats.items()]
            evidence=signed(dict(revision=args.expected_revision,code=code,passed=True,
                response_block_size=args.response_block_size,
                response_time_bucket_ns=args.response_time_bucket_ns,
                science={key:row[key] for key in ('input_identity','support_identity','variant_identity','censoring','f40_source')},
                component_seconds={key:row.get(key) for key in ('cpu_seconds','normalize_seconds','public_input_seconds','structural_collect_seconds','d9_seconds')},
                self_cost=sorted(functions,key=lambda value:-value['self_seconds'])[:40],
                cumulative_cost=sorted(functions,key=lambda value:-value['cumulative_seconds'])[:50],
                intended_use='single_heaviest_stock_component_diagnosis_only'))
            campaign.publish('PROFILE.json',evidence)
            print(json.dumps({key:value for key,value in evidence.items() if key not in
                ('science','cumulative_cost','self_cost')} | dict(self_cost=evidence['self_cost'][:10])),flush=True)
            return
        observed=publication.read_json(receipt['artifacts']['stocks']['path'])
        expected={row['code']:row for row in original['kernel_records']}
        for row in observed:
            prior=expected[row['code']]
            if row['status']!=prior['status'] or any(row[key]!=prior[key] for key in ('events','orders')):
                raise ValueError('P75 stock status or population differs: '+row['code'])
            if not same_bits({key:row['kernel'][key] for key in prior['kernel']},prior['kernel']):
                raise ValueError('P75 five-kernel stock statistics differ: '+row['code'])
        with tempfile.TemporaryDirectory(prefix='anchor-supports-',dir=HOT) as temporary:
            pack,archive=Path(temporary)/'day.arrow',Path(temporary)/'reference.npz'
            publication.stage_verified(receipt['artifacts']['supports']['path'],pack,
                expected_sha256=receipt['artifacts']['supports']['sha256'],maximum_bytes=2*1024**3)
            publication.stage_verified(engineering/'supports.npz',archive,
                expected_sha256=research['bundle_publication']['support_sha256'],maximum_bytes=4*1024**3)
            _,runs=_selected_runs(pack,'theta_marketability_ticks',kinds=('stock',))
            identities={row['code']:row['support_identity']['theta_marketability_ticks'] for row in research['structural_records']}
            with np.load(archive,allow_pickle=False) as prior:
                for _,code,run in runs:
                    if not same_bits(job.support_identity(run),identities[code]):
                        raise ValueError('P75 independent order support identity differs: '+code)
                    for name in ('values','weights'):
                        actual=getattr(run,name); reference_array=prior[code+'__theta_marketability_ticks__'+name]
                        if actual.dtype!=reference_array.dtype or actual.shape!=reference_array.shape or actual.tobytes()!=reference_array.tobytes():
                            raise ValueError('P75 independent order support bits differ: '+code+'/'+name)
            if len(runs)!=2296:
                raise ValueError('P75 independent order support coverage differs')
        weights={code:sum(len(job.STATE['raw'].table_frames[name].get(code,())) for name in job.FIELDS) for code in codes}
        heavy=sorted(codes,key=lambda code:(-weights[code],code))[:7]
        job.STATE.update(phase='structural',scales=research['pilot_scales'],hot=settings.hot/'heavy-baseline')
        job.STATE['hot'].mkdir(parents=True,exist_ok=True)
        ledger=getattr(settings,'resource_ledger',None)
        if ledger is None:
            rows,timing=job.adapter.pool_run(job.measured_stock_worker,heavy,budget=600,max_workers=16)
        else:
            with job.ProcessPoolExecutor(max_workers=16,mp_context=job.multiprocessing.get_context('fork')) as pool:
                rows,timing=job.adapter.pool_run(job.measured_stock_worker,heavy,budget=600,max_workers=16,
                    executor=job.StockExecutor(pool,ledger))
        job.validate_stock_rows(rows,heavy)
        fields=('code','status','rows','input_identity','events','orders','support_identity','variant_identity','censoring','special_positive_gap_edges','f40_source')
        science=[{key:row[key] for key in fields if key in row} for row in sorted(rows,key=lambda row:row['code'])]
        records=[dict(workers=16,order=heavy,science=science,timing=timing,
            worker_profile={name:sum(row.get(name,0) for row in rows) for name in
                ('cpu_seconds','normalize_seconds','public_input_seconds','structural_collect_seconds','d9_seconds')})]
        proof=job.check_day_determinism(heavy,rows,ledger)
        records.extend(proof['checks'])
        evidence=signed(dict(passed=True,date=day,revision=args.expected_revision,stocks=2296,
            five_kernel_reference_sha256=original_sha,independent_order_reference_sha256=research_sha,
            all_physical_order_supports_compared=True,heavy_codes=heavy,heavy_checks=records,
            pair_native_execution=campaign.native_identity(),pair_dispatch=campaign.dispatch_identity(),
            priority_native=campaign.priority_identity(),exact_object_native=campaign.exact_object_identity(),event_order_native=campaign.event_order_identity(),resource_ledger=None if ledger is None else ledger.snapshot(),
            raw_persistent_files=0,intended_use='correctness_and_component_timing_only'))
        campaign.publish('ANCHOR.json',evidence)
        print(json.dumps({key:value for key,value in evidence.items() if key!='heavy_checks'}),flush=True)
    finally:
        job.STATE={}
        gc.collect()


def project_followup(timings,sample_days,full_days=601):
    ratio=full_days/sample_days
    rows={}
    for name,timing in timings.items():
        starts=list(timing.get('stages',{}).values()) if name=='f40' else []
        fixed_wall=sum(item.get('startup_wall_seconds',0.) for item in starts)
        fixed_cpu=sum(item.get('startup_cpu_seconds',0.) or 0. for item in starts)
        rows[name]=dict(measured_wall_seconds=timing['seconds'],measured_cpu_seconds=timing['cpu_seconds'],
            fixed_startup_seconds=fixed_wall,fixed_startup_cpu_seconds=fixed_cpu,
            forecast_wall_seconds=max(0.,timing['seconds']-fixed_wall)*ratio+fixed_wall,
            forecast_cpu_seconds=max(0.,timing['cpu_seconds']-fixed_cpu)*ratio+fixed_cpu)
    return rows


def project_f40_cycles(probe,source_timing,*,full_days=601,dispatch_cycles=False):
    concurrency=probe['day_concurrency']
    repetitions=probe['repetitions']
    if (concurrency not in (3,6) or repetitions!=concurrency or len(probe['dates'])!=3 or len(set(probe['dates']))!=3
            or probe['input_cache_bytes']!=0 or probe['pair_native_enabled']
            or probe.get('component_only',False)
            or probe['component_workers']!=1
            or not probe['borrow_sides'] or not probe['passed']
            or len(probe['checks'])!=12*repetitions or not all(row['passed'] for row in probe['checks'])):
        raise ValueError('F40 projection requires complete cold-cache Python cycle evidence')
    expected_checks={(stage,str(cycle)+'/'+day) for stage in ('episode','anchor','cost','match_1')
        for cycle in range(repetitions) for day in probe['dates']}
    if {(row['stage'],row['job']) for row in probe['checks']}!=expected_checks:
        raise ValueError('F40 cycle scientific comparison coverage differs')
    stages={}
    for stage in ('episode','anchor','cost','match_1'):
        actual_concurrency=probe.get('stage_day_concurrency',{}).get(stage,concurrency)
        if (actual_concurrency not in (1,3,6) or actual_concurrency>concurrency
                or stage!='anchor' and actual_concurrency!=concurrency):
            raise ValueError('F40 stage concurrency differs from its measured schedule')
        measured=probe['stages'][stage]
        if measured.get('day_concurrency',actual_concurrency)!=actual_concurrency:
            raise ValueError('F40 stage measured concurrency differs')
        jobs=measured['jobs']
        if set(jobs)!={str(cycle)+'/'+day for cycle in range(repetitions) for day in probe['dates']}:
            raise ValueError('F40 cycle coverage differs')
        ordered=sorted(jobs.values(),key=lambda row:row['compute_started_active_seconds'])
        steady=(complete_dispatch_cycles(measured['samples'],ordered,inflight=actual_concurrency) if dispatch_cycles else
            steady_effective_cores(measured['samples'],ordered[actual_concurrency-1:2*actual_concurrency+1],inflight=actual_concurrency))
        times=np.array([row['active_seconds'] for row in measured['samples']],float)
        cpus=np.array([row['cpu_seconds'] for row in measured['samples']],float)
        start=min(row['compute_started_active_seconds'] for row in ordered)
        end=max(row['ended_active_seconds'] for row in ordered)
        if start<times[0] or end>times[-1]:raise ValueError('F40 jobs exceed sampled boundary')
        cpu=float(np.interp(end,times,cpus)-np.interp(start,times,cpus))
        startup=measured['startup'].get('startup_wall_seconds',0.)
        startup_cpu=measured['startup'].get('startup_cpu_seconds',0.) or 0.
        pool_tail=max(0.,measured['wall_seconds']-(end-start)-startup)
        pool_tail_cpu=max(0.,measured['cpu_seconds']-cpu-startup_cpu)
        original=source_timing['stages'][stage]
        original_jobs=original['days'].values()
        source_start=min(row['compute_started_active_seconds'] for row in original_jobs)
        source_end=max(row['ended_active_seconds'] for row in original['days'].values())
        source_startup=original.get('startup_wall_seconds',0.)
        source_startup_cpu=original.get('startup_cpu_seconds',0.) or 0.
        source_samples=source_timing['scope_samples']
        source_cpu=float(np.interp(source_end,[r['active_seconds'] for r in source_samples],[r['cpu_seconds'] for r in source_samples])
            -np.interp(source_start,[r['active_seconds'] for r in source_samples],[r['cpu_seconds'] for r in source_samples]))
        reduction_wall=max(0.,original['wall_seconds']-(source_end-source_start)-source_startup)
        reduction_cpu=max(0.,original['cpu_seconds']-source_cpu-source_startup_cpu)
        work_cpu=max(cpu*full_days/(3*repetitions),source_cpu*full_days/3)
        edge=max(0.,end-start-cpu/steady['effective_cores'])
        edge+=max(row['ended_active_seconds']-row['compute_started_active_seconds'] for row in ordered)
        stages[stage]=dict(steady=steady,cold_cycle_cpu_seconds=cpu,full_period_work_cpu_seconds=work_cpu,
            forecast_wall_seconds=work_cpu/steady['effective_cores']+edge+startup+pool_tail+reduction_wall*full_days/3,
            forecast_cpu_seconds=work_cpu+startup_cpu+pool_tail_cpu+reduction_cpu*full_days/3,
            fill_and_drain_once_seconds=edge,pool_startup_once_seconds=startup,pool_shutdown_once_seconds=pool_tail,
            reduction_and_shutdown_allowance_seconds=reduction_wall*full_days/3,
            reduction_and_shutdown_allowance_cpu_seconds=reduction_cpu*full_days/3)
    overhead_wall=max(0.,source_timing['seconds']-sum(row['wall_seconds'] for row in source_timing['stages'].values()))*full_days/3
    overhead_cpu=max(0.,source_timing['cpu_seconds']-sum(row['cpu_seconds'] for row in source_timing['stages'].values()))*full_days/3
    return dict(method=('complete_middle_dispatch_cycles_all_archive_misses' if dispatch_cycles else
        'complete_central_day_cycles_all_archive_misses'),stages=stages,
        metadata_allowance_seconds=overhead_wall,metadata_allowance_cpu_seconds=overhead_cpu,
        forecast_wall_seconds=sum(row['forecast_wall_seconds'] for row in stages.values())+overhead_wall,
        forecast_cpu_seconds=sum(row['forecast_cpu_seconds'] for row in stages.values())+overhead_cpu,
        measured_wall_seconds=source_timing['seconds'],measured_cpu_seconds=source_timing['cpu_seconds'])


def inventory_page_reserve(sample_objects,inventory_objects,inventory_seconds,inventory_cpu,sample_days,full_days=601):
    import math
    def checks(days):
        return len({*range(50,days+1,50),days,*([5] if days>=5 else [])})
    current_pages=max(1,math.ceil(inventory_objects/1000))
    full_pages=max(1,math.ceil(math.ceil(sample_objects*full_days/sample_days)/1000))
    required=(2*checks(full_days)+2)*full_pages
    included=(2*checks(sample_days)*full_days/sample_days+2)*current_pages
    extra=max(0.,required-included)
    return dict(projected_objects=math.ceil(sample_objects*full_days/sample_days),
        measured_inventory_pages=current_pages,projected_inventory_pages=full_pages,
        required_peak_page_units=required,included_conservative_page_units=included,
        extra_wall_seconds=extra*inventory_seconds/current_pages,
        extra_cpu_seconds=extra*inventory_cpu/current_pages)


def inventory_head_reserve(sample_objects,inventory_objects,inventory_seconds,inventory_cpu,sample_days,full_days=601):
    historical=max(0,inventory_objects-sample_objects)
    projected=historical+int(np.ceil(sample_objects*full_days/sample_days))
    checks=len({*range(50,full_days+1,50),full_days,*([5] if full_days>=5 else [])})
    sample_checks=len({*range(50,sample_days+1,50),sample_days,*([5] if sample_days>=5 else [])})
    required=(2*checks+2)*projected
    included=(2*sample_checks*full_days/sample_days+2)*inventory_objects
    extra=max(0.,required-included)
    return dict(method='registered-object-head-v1',historical_objects=historical,
        projected_objects=projected,required_peak_head_units=required,included_conservative_head_units=included,
        extra_wall_seconds=extra*inventory_seconds/max(1,inventory_objects),
        extra_cpu_seconds=extra*inventory_cpu/max(1,inventory_objects))


def f40_coordinator_run_identity(revision):
    import ast
    source=subprocess.check_output(['git','show',revision+':scripts/run_sse_public340_calibration.py'],cwd=REPO)
    tree=ast.parse(source)
    owner=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='Calibration')
    function=next(node for node in owner.body if isinstance(node,ast.FunctionDef) and node.name=='run')
    return content_hash(ast.dump(function,include_attributes=False))


def f40_cycle_reuse_proof(publication,root,result,probe):
    """沿用同一 F40 路径的完整周期，要求输入、参数和执行配置一致。"""
    from run_sse_public340_calibration import check_signed
    from calibrate_open5m_f40_stages import _load_sources
    old=Path(probe['source_root'])
    target_identity=check_signed(publication.read_json(root/'run_identity.json'))
    if probe.get('f40_assignment_native')!=target_identity.get('f40_assignment_native'):
        raise ValueError('F40 cycle assignment native identity differs')
    if old==root and probe['revision']==result['revision']:
        if probe['source_complete_sha256']!=result['content_sha256']:
            raise ValueError('F40 cycle source complete changed')
        return None
    if not old.is_relative_to(OUTPUT) or old==root:
        raise ValueError('F40 cycle reuse source must be a distinct registered timing root')
    previous=check_signed(publication.read_json(old/'COMPLETE.json'))
    if (previous['revision']!=probe['revision'] or previous['content_sha256']!=probe['source_complete_sha256']
            or previous['dates']!=result['dates'] or probe['dates']!=result['dates'] or not previous['timing_only'] or previous['formal_601_days_started']):
        raise ValueError('F40 cycle reuse complete identity differs')
    identities=[check_signed(publication.read_json(folder/'run_identity.json')) for folder in (old,root)]
    left,right=[identity['scientific_code'].get('source_identity',identity['scientific_code'])['files']
                for identity in identities]
    allowed={'lv2_snapshot_workspace/src/snapshot/day_pipeline.py',
        '因子/algobench/src/algobench/sse_public_adapter.py'}
    changed={name for name in left if left[name]!=right.get(name)}
    if (set(left)!=set(right) or changed-allowed or any(identity.get('pair_native_execution') is not None for identity in identities)
            or identities[0]['f40_date_schedule']!=identities[1]['f40_date_schedule']
            or identities[0].get('f40_assignment_native')!=identities[1].get('f40_assignment_native')
            or f40_coordinator_run_identity(previous['revision'])!=f40_coordinator_run_identity(result['revision'])):
        raise ValueError('F40 cycle reuse changed a consumer or execution path')
    for folder in (old,root):
        comparison=publication.read_json(folder.parent/(folder.name+'-comparison.json'))
        if not comparison['passed'] or len(comparison['checks'])!=18 or not all(row['passed'] for row in comparison['checks']):
            raise ValueError('F40 cycle reuse requires complete three-day scientific comparisons')
    sources=[_load_sources(folder,result['dates'],revision) for folder,revision in
        ((old,previous['revision']),(root,result['revision']))]
    manifests=[]
    for day in result['dates']:
        left,right=[rows[day][1] for rows in sources]
        if {k:v for k,v in left.items() if k!='business_revision'}!={k:v for k,v in right.items() if k!='business_revision'}:
            raise ValueError('F40 cycle reuse derived facts differ: '+day)
        manifests.append(dict(date=day,source_manifest_sha256=content_hash(left),target_manifest_sha256=content_hash(right)))
    stages=[check_signed(publication.read_json(folder/'f40/f40_stages.json')) for folder in (old,root)]
    def parameters(value):
        return dict(parameters=value['parameters'],theta40_L=value['theta40_L'],stages=[
            {k:v for k,v in row.items() if k!='daily_receipt_hashes'} for row in value['stages']])
    if parameters(stages[0])!=parameters(stages[1]):
        raise ValueError('F40 cycle reuse frozen stage parameters differ')
    return dict(source_root=str(old),source_revision=previous['revision'],target_revision=result['revision'],
        source_complete_sha256=previous['content_sha256'],target_complete_sha256=result['content_sha256'],
        changed_upstream_files=sorted(changed),identical_derived_manifests=manifests,
        stage_parameters_sha256=content_hash(parameters(stages[0])),
        coordinator_run_ast_sha256=f40_coordinator_run_identity(result['revision']))


def project_complete_boundary(args,publication,root,result,phases,workload,prior):
    from run_sse_public340_calibration import check_signed
    from cleanup_s3_retired_trials import client
    if args.guard_manifest is None:
        raise ValueError('complete-boundary projection requires its actual guard manifest')
    guard,guard_sha=publication.read_json(args.guard_manifest,with_sha256=True)
    command=guard['business_command_timing']['command']
    if (guard['exit_code']!=0 or guard['git_revision']!=result['revision']
            or str(root) not in command or guard['cpu_quota']!='1600%' or guard['memory_max']!='100G'):
        raise ValueError('projection guard identity or resource boundary differs')
    timings={name:publication.read_json(root/file) for name,file in (
        ('kernel_freeze','kernel_freeze_timing.json'),('structural_freeze','structural_freeze_timing.json'),
        ('f40','f40_timing.json'),('runtime_build_and_resolve','runtime_timing.json'))}
    followup=project_followup(timings,len(result['dates']))
    cycle_proof=None
    if getattr(args,'projection_version','v1') in {'v4','v5','v6'}:
        if args.f40_cycle_probe is None or args.f40_cycle_guard is None:
            raise ValueError('v4 requires an actual F40 cycle probe and its guard')
        probe=check_signed(publication.read_json(args.f40_cycle_probe))
        schedule=check_signed(publication.read_json(root/'run_identity.json'))['f40_date_schedule']
        cycle_guard,cycle_guard_sha=publication.read_json(args.f40_cycle_guard,with_sha256=True)
        command=cycle_guard['business_command_timing']['command']
        configured_cycles=int(command[command.index('--day-concurrency')+1]) if '--day-concurrency' in command else 3
        configured_anchor=int(command[command.index('--anchor-concurrency')+1]) if '--anchor-concurrency' in command else configured_cycles
        reuse=f40_cycle_reuse_proof(publication,root,result,probe)
        if (configured_cycles!=probe['day_concurrency']
                or probe.get('stage_day_concurrency',{}).get('anchor',configured_cycles)!=configured_anchor
                or schedule['days']!=probe['day_concurrency'] or schedule['anchor_days']!=configured_anchor
                or schedule.get('prepared_use_dictionary',True)!=probe.get('prepared_use_dictionary',True)
                or cycle_guard['exit_code']!=0 or cycle_guard['git_revision']!=probe['revision']
                or cycle_guard['cpu_quota']!='1600%' or cycle_guard['memory_max']!='100G'
                or not any(Path(part).name=='benchmark_sse_f40_cycles.py' for part in command)
                or '--label' not in command or command[command.index('--label')+1]!=args.f40_cycle_probe.parent.name
                or '--source' not in command or command[command.index('--source')+1]!=Path(probe['source_root']).name):
            raise ValueError('cycle projection requires matching run, code and resource evidence')
        followup['f40']=project_f40_cycles(probe,timings['f40'],
            dispatch_cycles=args.projection_version in {'v5','v6'})
        cycle_proof=dict(path=str(args.f40_cycle_probe),content_sha256=probe['content_sha256'],
            guard_path=str(args.f40_cycle_guard),guard_sha256=cycle_guard_sha,compatibility=reuse,
            cache_policy=probe['cache_policy'],distinct_dates=3,repetitions=probe['repetitions'],
            day_concurrency=probe['day_concurrency'])
    phase_timings=[publication.read_json(root/(phase+'_phase_timing.json')) for phase in phases]
    fixed_wall=max(0.,guard['business_command_timing']['active_wall_seconds']
        -sum(t['active_wall_seconds'] for t in phase_timings)-sum(t['seconds'] for t in timings.values()))
    fixed_cpu=max(0.,guard['resource_usage']['cpu_usage_seconds']
        -sum(t['cpu_seconds'] for t in phase_timings)-sum(t['cpu_seconds'] for t in timings.values()))
    extra_tail_wall=extra_tail_cpu=0.
    probe=None
    if args.capacity_probe is not None:
        probe=check_signed(json.loads(args.capacity_probe.read_text()))
        if (probe['output_root']!=str(root) or probe['run_revision']!=result['revision']
                or probe['complete_sha256']!=result['content_sha256']):
            raise ValueError('capacity-only check is bound to a different scientific run')
        extra_tail_wall,extra_tail_cpu=probe['seconds'],probe['cpu_seconds']
        capacity=probe['capacity']
    else:
        capacity=publication.read_json(root/'final_capacity.json')
    objects=client('wenjie')
    prefix=root.relative_to(Path('/home/wenjie/hdd-store')).as_posix()+'/'
    count,token=0,None
    for _ in range(100):
        page=objects.page(prefix,token=token)
        count+=len(page['rows'])
        if page['complete']:
            break
        token=page['next_token']
    else:
        raise ValueError('projection output inventory was incomplete')
    reserve=inventory_head_reserve if capacity.get('inventory_method')=='registered-object-head-v1' else inventory_page_reserve
    inventory=reserve(count,capacity['objects'],capacity['active_wall_seconds'],
        capacity.get('cpu_seconds',0.),len(result['dates']))
    anchor_name=getattr(args,'anchor_candidate',None)
    anchor=check_signed(publication.read_json(OUTPUT/(anchor_name or 'anchor-r01')/'ANCHOR.json'))
    anchor_identity=check_signed(publication.read_json(root/'run_identity.json')) if anchor_name else None
    if anchor_name and (not anchor['passed'] or anchor['revision']!=result['revision']
            or anchor['stocks']!=2296 or not anchor['all_physical_order_supports_compared']
            or anchor['pair_native_execution'] is not None
            or anchor.get('pair_dispatch')!=anchor_identity.get('pair_dispatch')
            or anchor.get('priority_native')!=anchor_identity.get('priority_native')
            or anchor.get('exact_object_native')!=anchor_identity.get('exact_object_native')
            or anchor.get('event_order_native')!=anchor_identity.get('event_order_native')):
        raise ValueError('final anchor must pass complete checks with the measured execution identity')
    d8_checks=[next(row for row in anchor['heavy_checks'] if row['workers']==1),anchor['heavy_checks'][-1]]
    d8_wall=sum(row['timing']['wall_seconds'] for row in d8_checks)
    d8_cpu=sum(row['timing']['cpu_seconds'] for row in d8_checks)
    fixed=fixed_wall+extra_tail_wall+d8_wall+inventory['extra_wall_seconds']
    post_wall=sum(row['forecast_wall_seconds'] for row in followup.values())
    estimate=sum(row['measured_wall_extrapolation_seconds'] for row in phases.values())+post_wall+fixed
    total_cpu=sum(row['cpu_seconds'] for row in phases.values())+sum(row['forecast_cpu_seconds'] for row in followup.values())
    total_cpu+=fixed_cpu+extra_tail_cpu+d8_cpu+inventory['extra_cpu_seconds']
    lower=total_cpu/16
    out={key:value for key,value in prior.items() if key!='content_sha256'}
    out.update(schema_version='sse-h2-h3-speed-projection-v2',method='complete_guard_boundary_with_all_post_CPU_and_runtime_date_scaling',
        run_revision=result['revision'],guard_manifest=dict(path=str(args.guard_manifest),sha256=guard_sha),
        guard_business_active_seconds=guard['business_command_timing']['active_wall_seconds'],
        global_steps=followup,followup_measured_seconds=sum(row['seconds'] for row in timings.values()),
        followup_extrapolated_seconds=post_wall,fixed_seconds=fixed,
        startup_and_shutdown_seconds=fixed_wall,startup_and_shutdown_cpu_seconds=fixed_cpu,
        capacity_only_tail=probe,inventory_projection=inventory,f40_cycle_proof=cycle_proof,
        d8_once=dict(wall_seconds=d8_wall,cpu_seconds=d8_cpu,reference_revision=anchor['revision'],
            reference_sha256=anchor['content_sha256'],status=('final_code_anchor_passed' if anchor_name else
                'historical_timing_allowance_final_code_anchor_pending')),
        full_period_wall_seconds=estimate,full_period_wall_hours=estimate/3600,
        lower_bound_seconds=lower,total_forecast_cpu_seconds=total_cpu,all_measured_stage_cpu_in_lower_bound=True,
        gap_to_compute_lower_bound_seconds=estimate-lower,passed=estimate<=43200)
    return signed(out)


def project_day_cycle_cpu(publication,root,phase,probe,identity_sha256,proxy_scale,*,full_days=601):
    repetitions=probe['repetitions']
    dates=probe['dates']
    if (type(repetitions) is not int or repetitions<1 or len(dates)!=3 or len(set(dates))!=3
            or isinstance(proxy_scale,bool) or not isinstance(proxy_scale,(int,float))
            or not np.isfinite(proxy_scale) or proxy_scale<=0 or type(full_days) is not int or full_days<1):
        raise ValueError('cycle CPU projection requires complete repeated proxy dates')
    receipts=[]
    for cycle in range(repetitions):
        cycle_root=Path(root)/('cycle-'+str(cycle))
        for day in dates:
            row=read_day_receipt(publication,cycle_root,phase,day)
            cpu=row['timing']['day_cpu_seconds']
            if (row['date']!=day or row['phase']!=phase or row['identity_sha256']!=identity_sha256
                    or isinstance(cpu,bool) or not isinstance(cpu,(int,float)) or not np.isfinite(cpu) or cpu<0):
                raise ValueError('cycle CPU receipt identity or process-tree timing differs')
            receipts.append(dict(cycle=cycle,date=day,root=str(cycle_root),
                canonical_receipt_sha256=content_hash(row),day_cpu_seconds=cpu))
    day_cpu=sum(row['day_cpu_seconds'] for row in receipts)
    scope_cpu=probe['stages'][phase]['cpu_seconds']
    if (isinstance(scope_cpu,bool) or not isinstance(scope_cpu,(int,float))
            or not np.isfinite(scope_cpu) or scope_cpu<0):
        raise ValueError('cycle scope CPU requires a finite nonnegative measurement')
    parent_cpu=max(0.,scope_cpu-day_cpu)
    parent_forecast=parent_cpu*full_days/len(receipts)
    return dict(method='proxy_scaled_day_process_trees_and_date_scaled_parent_CPU',
        repetitions=repetitions,dates=dates,receipts=receipts,proxy_scale=proxy_scale,
        measured_day_cpu_seconds=day_cpu,measured_scope_cpu_seconds=scope_cpu,
        measured_parent_cpu_seconds=parent_cpu,parent_forecast_cpu_seconds=parent_forecast,
        forecast_cpu_seconds=day_cpu/repetitions*proxy_scale+parent_forecast)


def verified_day_cycles(args,publication,root,result,*,proxy_scale=None):
    from run_sse_public340_calibration import check_signed
    if args.day_cycle_probe is None or args.day_cycle_guard is None:
        raise ValueError('v5 requires continuous day cycles and their actual guard')
    probe=check_signed(publication.read_json(args.day_cycle_probe))
    guard,guard_sha=publication.read_json(args.day_cycle_guard,with_sha256=True)
    command=guard['business_command_timing']['command']
    concurrency=probe['day_concurrency']
    repetitions=probe['repetitions']
    source_identity=check_signed(publication.read_json(root/'run_identity.json'))
    expected={(phase,cycle,day) for phase in ('kernel','structural') for cycle in range(repetitions) for day in result['dates']}
    checks=probe['checks']
    if (probe['revision']!=result['revision'] or probe['source_root']!=str(root)
            or probe['source_complete_sha256']!=result['content_sha256']
            or probe['dates']!=result['dates'] or concurrency not in (3,4,6) or repetitions!=concurrency
            or source_identity['daily_schedule']['overlap_days']!=concurrency
            or source_identity['daily_schedule'].get('completed_day_buffer',0)!=probe.get('completed_day_buffer',0)
            or source_identity['daily_schedule'].get('parser_threads',4)!=probe.get('parser_threads',4)
            or bool(probe['pair_native_enabled'])!=bool(source_identity.get('pair_dispatch'))
            or probe.get('pair_dispatch')!=source_identity.get('pair_dispatch')
            or probe.get('priority_native')!=source_identity.get('priority_native')
            or probe.get('exact_object_native')!=source_identity.get('exact_object_native')
            or probe.get('event_order_native')!=source_identity.get('event_order_native')
            or probe['raw_data_persisted'] or probe['formal_601_days_started']
            or not probe['passed'] or len(checks)!=len(expected) or not all(row['passed'] for row in checks)
            or {(row['phase'],row['cycle'],row['date']) for row in checks}!=expected
            or guard['exit_code']!=0 or guard['git_revision']!=result['revision']
            or guard['cpu_quota']!='1600%' or guard['memory_max']!='100G'
            or not any(Path(part).name=='benchmark_sse_day_cycles.py' for part in command)
            or '--source' not in command or command[command.index('--source')+1]!=root.name
            or '--label' not in command or command[command.index('--label')+1]!=args.day_cycle_probe.parent.name):
        raise ValueError('day cycles require complete matching code, resources and scientific evidence')
    steady={}
    keys={str(cycle)+'/'+day for cycle in range(repetitions) for day in result['dates']}
    for phase in ('kernel','structural'):
        measured=probe['stages'][phase]
        if set(measured['jobs'])!=keys:raise ValueError('day cycle job coverage differs')
        steady[phase]=complete_dispatch_cycles(measured['samples'],list(measured['jobs'].values()),inflight=concurrency)
    proof=dict(path=str(args.day_cycle_probe),content_sha256=probe['content_sha256'],
        guard_path=str(args.day_cycle_guard),guard_sha256=guard_sha,repetitions=repetitions,day_concurrency=concurrency,
        boundary='complete_middle_dispatch_to_next_dispatch_cycles')
    if getattr(args,'projection_version','v5')=='v6':
        proof['workload_cpu']={phase:project_day_cycle_cpu(publication,args.day_cycle_probe.parent,phase,
            probe,source_identity['content_sha256'],proxy_scale) for phase in steady}
    return steady,proof


def project(args):
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    workload=json.loads((CONTROL/'workload.json').read_text())
    result=publication.read_json(OUTPUT/args.candidate/'COMPLETE.json')
    proxies={row['date']:float(row['proxy']) for row in workload['days']}
    dates=result['dates']
    ratio=workload['full_proxy_total']/sum(proxies[day] for day in dates)
    root=OUTPUT/args.candidate
    sql_limit=publication.read_json(root/'account_sql.json')['limit']
    source_parser_threads=publication.read_json(root/'run_identity.json')['daily_schedule'].get('parser_threads',4)
    if sql_limit==2 and source_parser_threads==4 and getattr(args,'sql_series',None) is None:
        sql_rows=37_403_528
        sql_seconds=104.0188916158
    else:
        series=getattr(args,'sql_series',None)
        grade=publication.read_json(OUTPUT/('sql-grade-'+(series+'-' if series else '')+str(sql_limit)+'.json'))
        if grade.get('parser_threads',4)!=source_parser_threads:
            raise ValueError('cold SQL parser threads differ from the measured source')
        sql_rows=sum(row['rows'] for row in grade['records'])
        sql_seconds=sum(row['seconds'] for row in grade['records'])
    cold_throughput=sql_rows/sql_seconds
    version=getattr(args,'projection_version','v1')
    day_steady,day_proof=(verified_day_cycles(args,publication,root,result,proxy_scale=ratio) if version in {'v5','v6'} else ({},None))
    phases={}
    for phase in ('kernel','structural'):
        rows=[read_day_receipt(publication,root,phase,day) for day in dates]
        times=[row['timing'] for row in rows]
        cpu=sum(row['day_cpu_seconds'] for row in times)*ratio
        extract=sum(row['extraction']['elapsed_seconds'] for row in times)*ratio
        cold_extract=sum(row['raw_rows'] for row in times)*ratio/cold_throughput
        phase_timing=publication.read_json(root/(phase+'_phase_timing.json'))
        parent_cpu=max(0.,phase_timing['cpu_seconds']-sum(row['day_cpu_seconds'] for row in times))*601/len(dates)
        if version in {'v2','v3','v4','v5','v6'}:
            cpu+=parent_cpu
        source_cpu,source_parent_cpu=cpu,parent_cpu
        cycle_cpu=day_proof['workload_cpu'][phase] if version=='v6' else None
        if cycle_cpu is not None and cycle_cpu['forecast_cpu_seconds']>cpu:
            cpu=cycle_cpu['forecast_cpu_seconds']
            parent_cpu=cycle_cpu['parent_forecast_cpu_seconds']
        overlap=phase_timing['overlap_days']
        serial=sum(max(0,row['active_wall_seconds']-row['timing']['extraction']['elapsed_seconds']
            -row['timing']['clock']['wall_seconds']-row['timing']['compute']['wall_seconds']) for row in rows)*ratio
        control=sum(phase_timing.get('per_date_control_seconds',[]))*601/len(dates)
        longest=max(row['longest_stock_seconds'] for row in times)
        if overlap==1:
            steady=dict(effective_cores=cpu/(sum(row['active_wall_seconds'] for row in rows)*ratio))
            wall=sum(row['active_wall_seconds'] for row in rows)*ratio+max(0,cold_extract-extract)+control
            edge=0.
        else:
            pipeline=publication.read_json(root/'pipelines'/(phase+'.json'))
            steady=(day_steady[phase] if version in {'v5','v6'} else
                steady_effective_cores(pipeline['samples'],times,inflight=overlap))
            edge=max(row['extraction']['elapsed_seconds']+row['clock']['wall_seconds'] for row in times)+longest
            wall=max(cpu/steady['effective_cores'],cold_extract,serial)+(0. if version in {'v5','v6'} else control)+edge
        measured_cpu=[row['day_cpu_seconds'] for row in times]
        phases[phase]=dict(cpu_seconds=cpu,compute_lower_bound_seconds=cpu/16,
            parent_control_cpu_seconds=parent_cpu,
            **(dict(source_forecast_cpu_seconds=source_cpu,source_parent_control_cpu_seconds=source_parent_cpu,
                day_cycle_forecast_cpu_seconds=cycle_cpu['forecast_cpu_seconds'],
                cpu_workload_basis='max_source_and_same_configuration_cycles') if version=='v6' else {}),
            measured_extraction_wall_seconds=extract,cold_extraction_wall_seconds=cold_extract,
            measured_wall_extrapolation_seconds=wall,overlap_days=overlap,steady=steady,
            cpu_proxy_backtest=proportional_backtest([proxies[day] for day in dates],measured_cpu),
            serial_residual_seconds=serial,per_date_control_seconds=control,fill_and_drain_seconds=edge,
            per_date_control_in_steady_cycles=version in {'v5','v6'},
            longest_observed_stock_seconds=longest,dates=dates)
    followup=publication.read_json(root/'f40_timing.json')['seconds']
    followup+=publication.read_json(root/'structural_freeze_timing.json')['seconds']
    followup+=publication.read_json(root/'kernel_freeze_timing.json')['seconds']
    actual_phase_wall=sum(publication.read_json(root/(phase+'_phase_timing.json'))['active_wall_seconds'] for phase in phases)
    fixed=max(0,result['active_wall_seconds']-actual_phase_wall-followup)
    estimate=sum(phase['measured_wall_extrapolation_seconds'] for phase in phases.values())+followup*601/len(dates)+fixed
    f40_cpu=publication.read_json(root/'f40_timing.json').get('cpu_seconds')
    lower=sum(phase['compute_lower_bound_seconds'] for phase in phases.values())
    if f40_cpu is not None:
        lower+=f40_cpu*601/len(dates)/16
    out=signed(dict(schema_version='sse-h2-h3-speed-projection-v1',attempt=args.candidate,
        method='proxy_CPU_filled_pipeline_effective_cores_cold_SQL_date_count_followup',
        proxy_scale=ratio,phases=phases,followup_measured_seconds=followup,
        followup_extrapolated_seconds=followup*601/len(dates),fixed_seconds=fixed,
        full_period_wall_seconds=estimate,full_period_wall_hours=estimate/3600,
        lower_bound_seconds=lower,f40_cpu_in_lower_bound=f40_cpu is not None,
        gap_to_compute_lower_bound_seconds=estimate-lower,
        sql_limit=sql_limit,cold_rows_per_second=cold_throughput,
        passed=estimate<=43200,second_pass_extraction_cache='repeat_read_measured_cold_throughput_applied_to_both_passes'))
    if version in {'v2','v3','v4','v5','v6'}:
        out=project_complete_boundary(args,publication,root,result,phases,workload,out)
    if version in {'v3','v4','v5','v6'}:
        out=signed({**{key:value for key,value in out.items() if key!='content_sha256'},
            'schema_version':'sse-h2-h3-speed-projection-'+version,**(dict(day_cycle_proof=day_proof) if version in {'v5','v6'} else {})})
    persist(args.candidate+'-projection'+('-'+version if version!='v1' else '')+'.json',out)
    print(json.dumps(out),flush=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('inventory','sql-grade','paging-model','compare','project','anchor','profile','gateway-szse'))
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--grade',type=int,default=3)
    parser.add_argument('--sql-series')
    parser.add_argument('--projection-version',choices=('v1','v2','v3','v4','v5','v6'),default='v1')
    parser.add_argument('--f40-cycle-probe',type=Path)
    parser.add_argument('--f40-cycle-guard',type=Path)
    parser.add_argument('--day-cycle-probe',type=Path)
    parser.add_argument('--day-cycle-guard',type=Path)
    parser.add_argument('--guard-manifest',type=Path)
    parser.add_argument('--capacity-probe',type=Path)
    parser.add_argument('--anchor-candidate')
    parser.add_argument('--page-workload-model',type=Path)
    parser.add_argument('--page-workload-target',type=float,default=.8)
    parser.add_argument('--parser-threads',type=int,choices=(1,2,4),default=4)
    parser.add_argument('--dates',nargs='+')
    parser.add_argument('--baseline')
    parser.add_argument('--candidate')
    parser.add_argument('--pair-native-build',type=Path)
    parser.add_argument('--pair-dispatch-policy',type=Path)
    parser.add_argument('--pair-dispatch-build',type=Path)
    parser.add_argument('--priority-build',type=Path)
    parser.add_argument('--exact-object-build',type=Path)
    parser.add_argument('--event-order-build',type=Path)
    parser.add_argument('--f40-assignment-build',type=Path)
    parser.add_argument('--pair-native-threads',type=int,choices=(1,4,8,16),default=4)
    parser.add_argument('--response-block-size',type=int,choices=(1024,8192,65536),default=65536)
    parser.add_argument('--response-time-bucket-ns',type=int,choices=(250_000_000,1_000_000_000,3_110_000_000),default=250_000_000)
    args=parser.parse_args(argv)
    if args.pair_native_build is not None and args.mode!='anchor':
        parser.error('native build selection is restricted to the correctness anchor')
    if any(getattr(args,name) is not None for name in ('pair_dispatch_policy','pair_dispatch_build','priority_build','f40_assignment_build','exact_object_build','event_order_build')) and args.mode!='anchor':
        parser.error('native component selection is restricted to the correctness anchor')
    if args.sql_series is not None and (not args.sql_series or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in args.sql_series)):
        parser.error('SQL series must use lowercase letters, digits and hyphens')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.expected_revision:
        raise ValueError('speed gate requires the published revision')
    CONTROL.mkdir(parents=True,exist_ok=True)
    HOT.mkdir(parents=True,exist_ok=True)
    if args.mode=='inventory':
        inventory(args)
    elif args.mode=='sql-grade':
        sql_grade(args)
    elif args.mode=='paging-model':
        paging_model(args)
    elif args.mode=='compare':
        compare(args)
    elif args.mode=='gateway-szse':
        compare_gateway_szse(args)
    elif args.mode in ('anchor','profile'):
        anchor(args)
    else:
        project(args)


if __name__=='__main__':
    main()
