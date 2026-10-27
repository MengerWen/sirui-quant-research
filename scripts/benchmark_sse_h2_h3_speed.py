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

REPO=Path(__file__).resolve().parents[1]
CONTROL=Path('/home/wenjie/.local/state/sirui/sse-h2-h3-speed-20261027')
OUTPUT=Path('/home/wenjie/hdd-store/outputs/sirui/sse-h2-h3-speed-20261027')
HOT=Path('/tmp/wenjie-sse-h2-h3-speed-20261027')


def persist(name, value):
    local=CONTROL/name
    durable_json(local,value)
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    publication.upload(local,OUTPUT/name)
    if publication.readback_sha256(OUTPUT/name)!=sha(local):
        raise ValueError('speed evidence readback differs')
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
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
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
    ledger=CONTROL/'cold-read-ledger.json'
    previous=json.loads(ledger.read_text()) if ledger.exists() else []
    if set(selected)&set(previous):
        raise ValueError('a SQL cold date may be read only once')
    capacity_args=calibration_args(['--output',str(OUTPUT/('sql-'+str(args.grade))),
        '--control',str(CONTROL/('sql-'+str(args.grade))), '--hot',str(HOT/('sql-'+str(args.grade))),
        '--expected-revision',args.expected_revision,'--dates',*selected,'--timing-only'])
    admission=Calibration(capacity_args).capacity()
    persist('sql-admission-'+str(args.grade)+'.json',admission)
    configured=configure_account_sql(args.grade)
    budget=Budget(CONTROL/('sql-'+str(args.grade)+'-query-budget'))
    budget.value['XSHG'].update(max_queries=500*len(selected),max_bytes=5_000_000_000*len(selected))
    budget.install('sse-h2-h3-cold-sql-grade')
    records=[]
    for day in selected:
        previous.append(day)
        durable_json(ledger,previous)
        before=scope_sample()
        raw,telemetry=load_memory_day(day,maximum_bytes=16*1024**3)
        after=scope_sample()
        rows=sum(item['retained_rows'] for item in telemetry['tables'])
        records.append(dict(date=day,rows=rows,seconds=telemetry['elapsed_seconds'],
            rows_per_second=rows/telemetry['elapsed_seconds'],cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
            telemetry=telemetry))
        del raw
        persist('sql-grade-'+str(args.grade)+'.json',dict(configuration=configured,records=records))
        print(json.dumps(records[-1]),flush=True)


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


def compare(args):
    from run_sse_public340_calibration import check_signed
    from build_open5m_selected_date_calibration_result import _selected_runs
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    roots=[OUTPUT/args.baseline,OUTPUT/args.candidate]
    completed=[check_signed(publication.read_json(root/'COMPLETE.json')) for root in roots]
    dates=completed[0]['dates']
    if completed[1]['dates']!=dates:
        raise ValueError('comparison dates differ')
    fields=('code','status','reason','rows','input_identity','phase_present','events','orders','kernel',
        'support_identity','variant_identity','censoring','special_positive_gap_edges')
    checks=[]
    for phase in ('kernel','structural'):
        for day in dates:
            receipts=[check_signed(publication.read_json(root/phase/day/'receipt.json')) for root in roots]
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
                if not same_bits(sources[0]['sources'],sources[1]['sources']):
                    raise ValueError('F40 fact identities differ: '+day)
                for row in receipts:
                    ref=row['artifacts']['f40_archive']
                    if publication.readback_sha256(ref['path'])!=ref['sha256']:
                        raise ValueError('F40 fact archive readback differs')
                if sources[0]['archive']['sha256']!=sources[1]['archive']['sha256']:
                    raise ValueError('F40 fact archive bytes differ')
            checks.append(dict(phase=phase,date=day,persisted_support_arrays=len(arrays[0]),passed=True))
    runtime=[publication.read_json(root/'runtime_parameters.json') for root in roots]
    for field in ('parameters',):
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
        if not same_bits(a['quantiles'],b['quantiles']):
            raise ValueError('F40 stage quantiles differ')
    result=signed(dict(passed=True,baseline=args.baseline,candidate=args.candidate,checks=checks,
        covered=['stock_values_weights','input_multiset','support_identity','f40_facts','date_and_period_reductions',
            'six_kernels','eight_groups','runtime_values','scientific_counts']))
    persist(args.candidate+'-comparison.json',result)
    print(json.dumps(result),flush=True)


def project(args):
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    workload=json.loads((CONTROL/'workload.json').read_text())
    result=publication.read_json(OUTPUT/args.candidate/'COMPLETE.json')
    proxies={row['date']:float(row['proxy']) for row in workload['days']}
    dates=result['dates']
    ratio=workload['full_proxy_total']/sum(proxies[day] for day in dates)
    phases={}
    cold_by_day={}
    for phase in ('kernel','structural'):
        rows=[publication.read_json(OUTPUT/args.candidate/phase/day/'receipt.json') for day in dates]
        times=[row['timing'] for row in rows]
        if phase=='kernel':
            cold_by_day={row['date']:row['timing']['extraction']['elapsed_seconds'] for row in rows}
        cold_adjustment=(sum(cold_by_day[row['date']]-row['extraction']['elapsed_seconds'] for row in times)*ratio
            if phase=='structural' else 0.)
        cpu=sum(row['day_cpu_seconds'] for row in times)*ratio
        extract=sum(row['extraction']['elapsed_seconds'] for row in times)*ratio
        wall=sum(row['active_wall_seconds'] for row in rows)*ratio+cold_adjustment
        measured_cpu=[row['day_cpu_seconds'] for row in times]
        phases[phase]=dict(cpu_seconds=cpu,compute_lower_bound_seconds=cpu/16,
            extraction_wall_seconds=extract,measured_wall_extrapolation_seconds=wall,
            second_pass_cold_adjustment_seconds=cold_adjustment,
            effective_cores=sum(measured_cpu)/sum(row['active_wall_seconds'] for row in rows),
            measured_cpu_proxy_pearson=float(np.corrcoef([proxies[day] for day in dates],measured_cpu)[0,1]),
            serial_residual_seconds=max(0,wall-extract-sum(row['compute']['wall_seconds'] for row in times)*ratio),
            longest_observed_stock_seconds=max(row['longest_stock_seconds'] for row in times),dates=dates)
    followup=publication.read_json(OUTPUT/args.candidate/'f40_timing.json')['seconds']
    followup+=publication.read_json(OUTPUT/args.candidate/'structural_freeze_timing.json')['seconds']
    followup+=publication.read_json(OUTPUT/args.candidate/'kernel_freeze_timing.json')['seconds']
    daily_wall=sum((phase['measured_wall_extrapolation_seconds']-phase['second_pass_cold_adjustment_seconds'])/ratio for phase in phases.values())
    fixed=max(0,result['active_wall_seconds']-daily_wall-followup)
    estimate=sum(phase['measured_wall_extrapolation_seconds'] for phase in phases.values())+followup*601/len(dates)+fixed
    out=signed(dict(schema_version='sse-h2-h3-speed-projection-v1',attempt=args.candidate,
        method='full_L1_num_trades_ratio_for_passes_date_count_for_reductions_and_F40',
        proxy_scale=ratio,phases=phases,followup_measured_seconds=followup,
        followup_extrapolated_seconds=followup*601/len(dates),fixed_seconds=fixed,
        full_period_wall_seconds=estimate,full_period_wall_hours=estimate/3600,
        lower_bound_seconds=sum(phase['compute_lower_bound_seconds'] for phase in phases.values()),
        passed=estimate<=43200,second_pass_extraction_cache='repeat_date_read_requires_cold_adjustment'))
    persist(args.candidate+'-projection.json',out)
    print(json.dumps(out),flush=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('inventory','sql-grade','compare','project'))
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--grade',type=int,default=3)
    parser.add_argument('--dates',nargs='+')
    parser.add_argument('--baseline')
    parser.add_argument('--candidate')
    args=parser.parse_args(argv)
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.expected_revision:
        raise ValueError('speed gate requires the published revision')
    CONTROL.mkdir(parents=True,exist_ok=True)
    HOT.mkdir(parents=True,exist_ok=True)
    if args.mode=='inventory':
        inventory(args)
    elif args.mode=='sql-grade':
        sql_grade(args)
    elif args.mode=='compare':
        compare(args)
    else:
        project(args)


if __name__=='__main__':
    main()
