"""回读当前两日输入，仅对旧有序身份不匹配的股票重新生成准入描述。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import hashlib
import json
import multiprocessing
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

# 操作入口可从已发布Git对象单独签出，评分依赖始终取当前明确检出。
sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
import run_sse_public340_factor_production as production
from inspect_sse_factor_admission import describe_stock,restore_clock,write_descriptor,checked_descriptor,day_identity
from build_sse_admission_inventory import validate_inventory,validate_stock
from algobench.durable_control import durable_json
from algobench.artifact_io import publish_file
from algobench.formal_exactness import frame_input_identities
from algobench.formal_factor_day_overlap import CanonicalFactorPipeline
from snapshot.day_pipeline import SharedCompute
from snapshot.resource_ledger import ResourceLedger

_STOCKS={}
CONTRACT=('code','status','reason','input_rows','candidate_edges','f40_maximum_side_edges',
    'f40_retained_candidates','f40_sides','events','orders')


def raw_multiset_identity(item,phase):
    return production.content_hash(dict(date=item.date,code=item.code,
        phase=asdict(phase),frames={name:frame_input_identities(getattr(item,name))['multiset']
            for name in production.FIELDS}))


def readmit_stock(item,phase,old,*,describe=describe_stock,on_phase=None):
    multiset=None;reused_multiset=False
    try:
        validate_stock(item,phase,old)
        row=dict(old);refreshed=False
    except ValueError as mismatch:
        unique_order=all('seq' in getattr(item,name)
            and getattr(item,name)['seq'].is_unique and getattr(item,name)['seq'].notna().all()
            for name in production.FIELDS)
        if (old.get('current_raw_multiset_sha256') and old['code']==item.code
                and old['input_rows']==item.input_rows and unique_order):
            multiset=raw_multiset_identity(item,phase)
            reused_multiset=multiset==old['current_raw_multiset_sha256']
        if reused_multiset:
            row=dict(old,input_sha256=production.stock_input_identity(item,phase));refreshed=False
            row['input_readmission']=dict(prior_input_sha256=old['input_sha256'],
                current_input_sha256=row['input_sha256'],candidate_contract_reused=True,
                historical_raw_multiset_equivalence_verified=True,unique_sequence_order_verified=True)
        else:
            multiset=None
            for name in production.FIELDS:
                getattr(item,name).sort_values('seq',kind='stable',inplace=True,ignore_index=True)
            row=describe(item,phase,**({'on_phase':on_phase} if on_phase else {}))
            if any(row.get(key)!=old.get(key) for key in CONTRACT):
                raise ValueError('当前输入的完整候选契约改变，停止重新准入：'+item.date+'/'+item.code) from mismatch
            row={key:row[key] for key in (*CONTRACT,'input_sha256') if key in row}
            row['input_readmission']=dict(prior_input_sha256=old['input_sha256'],
                current_input_sha256=row['input_sha256'],candidate_contract_verified=True,
                historical_raw_multiset_equivalence_verified=False)
            refreshed=True
    verified_sha=row['input_sha256']
    for name in production.FIELDS:
        getattr(item,name).sort_values('seq',kind='stable',inplace=True,ignore_index=True)
    canonical_sha=production.stock_input_identity(item,phase)
    if canonical_sha!=verified_sha:
        row['input_order_normalization']=dict(verified_input_sha256=verified_sha,
            canonical_input_sha256=canonical_sha,raw_values_dtypes_nulls_and_multiplicity_preserved=True)
        row['input_sha256']=canonical_sha
    row['current_raw_multiset_sha256']=multiset or raw_multiset_identity(item,phase)
    row['input_revalidation_raw_multiset_reused']=reused_multiset
    row['input_revalidation_refreshed']=refreshed
    row['input_revalidation_normalized']=canonical_sha!=verified_sha
    return row


def worker(item,phase,*,on_phase=None,**unused):
    return readmit_stock(item,phase,_STOCKS[item.date][item.code],on_phase=on_phase)


def initialize(stocks,trace,*arguments):
    global _STOCKS
    _STOCKS=stocks
    production.initialize_observed_worker(trace,True,*arguments)
    from algobench import formal_sse_production
    formal_sse_production._score_stock=worker


def seal_descriptor(value,identity,codes):
    value['content_sha256']=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    return checked_descriptor(value,identity,codes)


def revalidate(args):
    production.revision(args.expected_revision)
    raw=subprocess.check_output(['git','show',args.helper_revision+':scripts/revalidate_sse_admission_inputs.py'],
        cwd=production.ROOT)
    if hashlib.sha256(raw).digest()!=hashlib.sha256(Path(__file__).read_bytes()).digest():
        raise ValueError('准入操作入口与已发布Git对象不一致')
    scope=production.observe_scope_resources()
    if scope['cpu_cores']!=16 or scope['memory_max_bytes']!=100*1024**3:
        raise ValueError('输入重新准入需要16核100GiB正式guard')
    pub=production.publication();pre=json.loads(args.preflight.read_bytes())
    if pre['revision']!=args.expected_revision or pre['content_sha256']!=production.content_hash(
            {k:v for k,v in pre.items() if k!='content_sha256'}):
        raise ValueError('重新准入须绑定当前完整预检')
    inventory,source_sha=pub.read_json(args.inventory,with_sha256=True)
    days=inventory['dates']
    if not 1<=len(days)<=2 or not set(days)<=set(pre['dates']):
        raise ValueError('重新准入限当前完整预检内的一至两日')
    selected=dict(pre,dates=days,members={day:pre['members'][day] for day in days})
    validate_inventory(inventory,selected)
    original={};stocks={}
    clock_args=SimpleNamespace(output=args.bank_output,hot=args.hot)
    for day,ref in inventory['day_references'].items():
        value,digest=pub.read_json(Path(ref['path']),with_sha256=True)
        if digest!=ref['sha256']:raise ValueError('旧准入描述符原字节改变')
        checked_descriptor(value,day_identity(args,pre,day),pre['members'][day])
        restore_clock(clock_args,day,value['clock'])
        original[day]=value;stocks[day]={row['code']:row for row in value['stocks']}
    trace=args.control/'workers';trace.mkdir(parents=True,exist_ok=True)
    profile=pre['resources'];ledger=ResourceLedger(str(args.hot/'readmission-ledger'/args.attempt),16,80*1024**3)
    first=production.counter();references={};refreshed=[]
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('forkserver'),
            initializer=initialize,initargs=(stocks,trace,pre['runtime_path'],pre['sources'],args.hot/'clocks',
                ledger,profile['production_pair_sharding'],64*1024**2,(),
                profile.get('worker_reclaim_threshold_mib',1536)*1024**2,
                pre.get('additional_stock_metadata'))) as executor:
        shared=SharedCompute(executor,workers=16,memory_bytes=80*1024**3,resource_ledger=ledger)
        pipeline=CanonicalFactorPipeline(max_days=2,unsigned_backlog=2);pipeline.admission=shared
        def collect(day,tail):
            codes=pre['members'][day]
            opts=dict(root=Path(pre['phase_root'])) if pre.get('phase_root') else {}
            phases=production.phase_statuses(production.read_day(pub,pre['phases'][day],scratch=args.hot,**opts),codes)
            clock=pub.read_json(Path(original[day]['clock']['path']));queries=[]
            rows,dispatch=production.collect_stock_rows(dict(pre,admission_inventory=None,stock_results={},
                tail_inventory=None),
                shared,day,codes,phases,clock,queries,tail)
            records=[]
            for row in sorted(rows,key=lambda r:r['code']):
                if not row['input_rows']:row=dict(stocks[day][row['code']])
                records.append({k:v for k,v in row.items() if k not in ('worker_lifecycle','wall_seconds','cpu_seconds')})
            return dict(original[day],identity=day_identity(args,pre,day),stocks=records,
                input_revalidation=dict(prior_descriptor=inventory['day_references'][day],
                    helper_revision=args.helper_revision,production_revision=args.expected_revision,
                    current_input_readback_complete=True,historical_raw_multiset_equivalence_verified=False,
                    queries=queries,dispatch=dispatch),factor_production_accepted=False)
        for result in pipeline.map(days,collect):
            if result.error is not None:raise result.error
            value=result.value;day=value['date']
            seal_descriptor(value,day_identity(args,pre,day),pre['members'][day])
            refs_args=SimpleNamespace(output=args.bank_output/'admission-revisions'/args.attempt,
                control=args.control,hot=args.hot)
            references[day]=write_descriptor(refs_args,day,value)
            refreshed.extend(day+'/'+row['code'] for row in value['stocks'] if row.get('input_revalidation_refreshed'))
            print(json.dumps(dict(event='sse_admission_input_revalidated',date=day,
                stocks=len(value['stocks']),refreshed=[row['code'] for row in value['stocks']
                    if row.get('input_revalidation_refreshed')])),flush=True)
    value=dict(inventory,day_references=references,input_revalidation=dict(
        prior_inventory=dict(path=str(args.inventory),sha256=source_sha),refreshed_stocks=refreshed,
        helper_revision=args.helper_revision,production_revision=args.expected_revision,
        historical_raw_multiset_equivalence_verified=False,measurement=production.delta(first)))
    value['content_sha256']=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    validate_inventory(value,selected)
    durable_json(args.output,value)
    publish_file(args.output,args.publish,object_publication=pub,prepare_parent=False)
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('expected-revision','helper-revision','attempt'):parser.add_argument('--'+name,required=True)
    for name in ('preflight','inventory','bank-output','output','publish','control','hot'):
        parser.add_argument('--'+name,type=Path,required=True)
    revalidate(parser.parse_args())


if __name__=='__main__':main()
