"""Run the signed six-input candidates on wenjie with a quarter speed gate."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time

for _name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):
    os.environ[_name]='1'
REPO=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(REPO/'因子/algobench/src'),str(REPO/'lv2_snapshot_workspace/src')]

import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.artifact_io import ObjectPublication,publish_file
from algobench.durable_control import durable_json
from algobench.formal.preregister import load_yaml_document
from algobench.formal_model328_sources import source_panel_frame
from algobench.formal_model328_manifest import content_hash
from algobench.factor_candidates_batch1a import lifecycle_grid
from build_factor_result_collection import load_collection
from run_factor_candidates_batch1a import attach_industry,write_frame,MARKETS
from fetch_factor_candidates_round8_suspensions import validate_states
from sirui_trading_window import BEIJING,seconds_until_allowed
from run_guarded import _read_cgroup_resource_snapshot,_resource_usage_delta
import factor_candidates_batch1b as functions

PRE=REPO/'PLAN/factor_preregister_candidates_batch1_v1.yaml'
SUPPLEMENT=REPO/'PLAN/factor_preregister_candidates_batch1b_round18_v1.yaml'
SSE_COLLECTION=Path('/home/wenjie/hdd-store/outputs/sirui/sse-latest-20261103-01a19eb6/collections/2026-10-30/collection.json')
SSE_SHA='cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158'
SUSPENSIONS=Path('/home/wenjie/hdd-store/outputs/sirui/published/factor-candidates-reference/fc-round8-suspensions-20261102-r01')
SUSPENSION_SHA='7e9e0a60a8643ac8d84010d18ae5154446edaf732d1dfc7b0ffec8bfa8a738c4'
_GROUPS=None
_DAYS=None


def scope_snapshot():
    if os.name!='posix':return None
    scope=Path('/sys/fs/cgroup')/Path('/proc/self/cgroup').read_text().strip().split(':')[-1].lstrip('/')
    result=_read_cgroup_resource_snapshot(scope)
    if result['cpu'] is None or result['memory_current_bytes'] is None:
        raise ValueError('cgroup resource evidence unavailable')
    result['at']=datetime.now(BEIJING).isoformat()
    return result


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for b in iter(lambda:stream.read(1<<20),b''):h.update(b)
    return h.hexdigest()


def attach_market(frame):
    """Use the signed 1a code ranges without importing model-training entry points."""
    result=frame.copy();labels=pd.Series(pd.NA,index=result.index,dtype='string')
    for name,(_,_,pattern) in MARKETS.items():labels.loc[result.code.str.fullmatch(pattern)]=name
    if labels.isna().any() or (result.market.notna() & result.market.ne(labels).fillna(False)).any():
        raise ValueError('pool code and declared market differ')
    result['market']=labels
    return result


def registrations():
    base=load_yaml_document(PRE);overlay=load_yaml_document(SUPPLEMENT)
    if (overlay['replaces_registry']!='PLAN/'+PRE.name or overlay['replaces_registry_sha256']!=
            hashlib.sha256(PRE.read_bytes().replace(b'\r\n',b'\n')).hexdigest() or len(overlay['records'])!=1):
        raise ValueError('supplement does not bind the original frozen registry')
    replacement=overlay['records'][0]
    original=next(r for r in base['records'] if r['variant_id']==replacement['variant_id'])
    if (replacement['variant_id']!='VAR-INDUSTRY-ALGOFLOW-001-01' or
            {k:v for k,v in original.items() if k!='definition'}!={k:v for k,v in replacement.items() if k!='definition'}):
        raise ValueError('only the approved definition can be replaced')
    records=[replacement if r['variant_id']==replacement['variant_id'] else r for r in base['records'] if r['batch']=='1b']
    if len(records)!=16 or sum(r['scope']=='market' for r in records)!=10:
        raise ValueError('six stock and ten shared-market columns required')
    return records,dict(original_sha256=digest(PRE),supplement_sha256=digest(SUPPLEMENT))


def native_json(path, expected=None):
    publication=ObjectPublication.for_path(path)
    obj,actual=publication.read_json(path,with_sha256=True)
    if expected is not None and actual!=expected:
        raise ValueError('signed JSON checksum differs: '+str(path))
    return obj,actual


def add_accepted_4a_comparisons(request,files,repo=REPO):
    """绑定已在 wenjie 签收的 4a 对照，不修改原 C 传输合同。"""
    relative='research/factor-candidates/reviews/2026-11-06-batch4a-acceptance.json'
    raw=(Path(repo)/relative).read_bytes().replace(b'\r\n',b'\n')
    report_sha=hashlib.sha256(raw).hexdigest()
    if report_sha!='1671d17ef1f32b3d9d94514c7e4bb65c6b953db38c7869254071be3dd21afebd':
        raise ValueError('accepted 4a report binding differs')
    report=json.loads(raw);accepted=report['acceptance'];root=Path(accepted['root'])
    if not report['formal_acceptance_executed'] or accepted['status']!='verified' or accepted['failed']:
        raise ValueError('4a comparison is not accepted')
    registry=accepted['identity']['registries']
    if len(registry)!=1 or registry[0]['path']!='PLAN/factor_preregister_candidates_batch4a_v1.yaml':
        raise ValueError('4a registry identity differs')
    source=Path(repo)/registry[0]['path'];canonical=source.read_bytes().replace(b'\r\n',b'\n')
    if hashlib.sha256(canonical).hexdigest()!=registry[0]['sha256']:
        raise ValueError('accepted 4a registry checksum differs')
    records=load_yaml_document(source)['records']
    if set(accepted['accepted'])!={r['variant_id'] for r in records} or len(records)!=9:
        raise ValueError('accepted 4a records differ')
    native,native_sha=native_json(root/'acceptance.json',report['evidence']['acceptance_sha256'])
    complete,complete_sha=native_json(root/'COMPLETE.json',report['evidence']['complete_sha256'])
    for document in (native,complete):
        if any(document[k]!=accepted[k] for k in ('status','accepted','failed','identity','files')):
            raise ValueError('native accepted 4a identity differs')
    request['source_bindings'].append(dict(path=relative,sha256=report_sha))
    for row in accepted['files']:
        request['copy_files'].append(dict(row,kind='signed_comparison',review=Path(relative).name))
        files[row['path']]=dict(row,target=row['path'],source_path=row['path'],kind='signed_comparison')
    return dict(report=relative,report_sha256=report_sha,registry=registry,
        native_acceptance_sha256=native_sha,native_complete_sha256=complete_sha,
        files=accepted['files'],accepted=accepted['accepted'])


class Inputs:
    def __init__(self, transfer, hot):
        self.hot=Path(hot);self.hot.mkdir(parents=True,exist_ok=True)
        self.transfer,self.transfer_sha=native_json(transfer)
        t=self.transfer
        if not t.get('complete') or not t.get('native_sha_verified') or not t['projection']['complete']:
            raise ValueError('C inputs have not completed native transfer verification')
        self.request=json.loads(json.dumps(t['request']))
        if t['projection']['request_sha256']!=t['request_sha256']:
            raise ValueError('transfer request and source projection differ')
        source={r['id']:r for r in t['projection']['records']}
        self.rows={r['id']:r for r in t['files']}
        if len(self.rows)!=683+len(self.request['copy_files']) or set(self.rows)!=set(source):
            raise ValueError('projected and unprojected file coverage differs')
        for key,row in self.rows.items():
            origin=source[key]
            if any(row[k]!=origin[k] for k in ['sha256','bytes','source_sha256']):
                raise ValueError('transferred component differs from projection receipt')
        self.files={r['source_path']:r for r in self.rows.values() if r['kind']!='factor_projection'}
        for r in t.get('existing_files',[]):self.files[r['source_path']]=r
        self.reference=self.hot/'reference'
        self.scientific_bindings={'accepted_4a_comparisons':add_accepted_4a_comparisons(self.request,self.files)}

    def stage(self,row):
        target=row.get('target',row.get('path'))
        local=self.hot/(row['sha256']+'-'+Path(target).name)
        if local.exists():
            if digest(local)!=row['sha256']:raise ValueError('task input cache changed')
        else:
            ObjectPublication.for_path(target).stage_verified(target,local,
                expected_sha256=row['sha256'],maximum_bytes=row['bytes'])
        return local

    def frame(self,row,columns=None):
        return pd.read_parquet(self.stage(row),columns=columns)

    def reference_inputs(self):
        root=Path(self.request['references']['source'])
        m,sha=native_json(root/'manifest.json',self.request['references']['manifest_sha256'])
        self.reference.mkdir(exist_ok=True)
        for row in m['files']:
            relative=Path(row['path'])
            if relative.is_absolute() or '..' in relative.parts:raise ValueError('reference path escaped root')
            target=self.reference/relative;target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():
                if digest(target)!=row['sha256']:raise ValueError('reference cache changed')
            else:
                ObjectPublication.for_path(root/relative).stage_verified(root/relative,target,
                    expected_sha256=row['sha256'],maximum_bytes=row['bytes'])
        # The existing PIT attachment function verifies this complete local reference.
        durable_json(self.reference/'manifest.json',m)
        self.scientific_bindings['reference_manifest_sha256']=sha

    def pool(self, days):
        raw=pd.concat([self.frame(self.files[x['path']]) for x in self.request['copy_files']
                       if x['kind']=='signed_pool_input'],ignore_index=True)
        all_days=sorted(raw.date.unique())
        grid=lifecycle_grid(raw,all_days)
        pool=attach_market(grid.loc[grid.pool & grid.date.isin(days)].copy())
        m,sha=native_json(SUSPENSIONS/'manifest.json',SUSPENSION_SHA)
        pieces=[]
        for row in m['files']:
            target=SUSPENSIONS/row['path']
            f=self.frame(dict(target=str(target),sha256=row['sha256'],bytes=row['bytes']),
                         columns=['rq_code','date','is_suspended'])
            f['code']=f.rq_code.str[:6];pieces.append(f[['code','date','is_suspended']])
        states=validate_states(pd.concat(pieces,ignore_index=True),
            dict(calendar=m['calendar'],instruments=m['instruments']),m['codes'])
        pool=pool.merge(states,on=['date','code'],how='left',validate='one_to_one')
        if pool.is_suspended.isna().any():raise ValueError('signed suspension state missing')
        self.reference_inputs()
        pool=attach_industry(pool,self.reference)
        self.scientific_bindings['suspension_manifest_sha256']=sha
        return pool

    def factors(self):
        sz=[]
        for day,row in sorted(self.rows.items()):
            if row['kind']=='factor_projection':sz.append(self.frame(row))
        collection_doc,sha=native_json(SSE_COLLECTION,SSE_SHA)
        path=self.hot/'sse-collection.json';durable_json(path,collection_doc)
        collection=load_collection(path,hot_root=self.hot/'sse-receipts')
        if len(collection.dates)!=683 or collection.dates!=sorted(r['id'] for r in self.rows.values() if r['kind']=='factor_projection'):
            raise ValueError('two exchange calendars differ')
        def one_day(day):
            store=collection.store_for(day);source='model328'
            marker=store.read_json(store._base(day,source)/'COMMIT.json')
            receipt,receipt_sha=store.publisher.read_json(store.root/store._base(day,source)/'receipt.json',with_sha256=True)
            if (marker['receipt_sha256']!=receipt_sha or marker['run_identity_sha256']!=store.identity_hash
                    or receipt['status']!='accepted' or receipt['business_correctness_passed'] is not True
                    or receipt['resource_passed'] is not True or receipt['date']!=day or receipt['source']!=source
                    or receipt['stock_keys_sha256']!=store.identity['stock_keys_sha256'][day]):
                raise ValueError('SSE source receipt is not accepted')
            historical=collection.campaign_days.get(day)
            panels=[r for r in receipt['artifacts'] if r['role']=='panel']
            if len(panels)!=1:raise ValueError('one SSE signed panel required')
            artifact=panels[0]
            if historical and (historical['receipt_sha256']!=receipt_sha or historical['panel_sha256']!=artifact['sha256']):
                raise ValueError('SSE historical campaign binding changed')
            store.hot_root.mkdir(parents=True,exist_ok=True)
            f=source_panel_frame(store,artifact,columns=['date','code',*functions.FACTORS])
            if content_hash(sorted(f.code.astype(str)))!=store.identity['stock_keys_sha256'][day]:
                raise ValueError('SSE source stock keys differ')
            return f
        with ThreadPoolExecutor(max_workers=4) as executor:sse=list(executor.map(one_day,collection.dates))
        factors=pd.concat(sz+sse,ignore_index=True)
        if factors.duplicated(['date','code']).any():raise ValueError('factor stock-day keys repeat')
        values=factors[list(functions.FACTORS)].to_numpy(float)
        if np.isinf(values).any() or (np.abs(values[np.isfinite(values)])>1+1e-12).any():
            raise ValueError('signed six-input factor bounds differ')
        self.scientific_bindings['sse_collection_sha256']=sha
        return factors,collection.dates


def temporal_chunk(codes):
    started=time.process_time();pieces=[]
    for code in codes:
        original=_GROUPS[code]
        f=functions.stock_history(original,_DAYS)
        f=f.loc[f.date.isin(original.date)]
        pieces.append(f.merge(original[['date','code','market','industry','pool','is_suspended']],
                             on=['date','code'],validate='one_to_one'))
    return pd.concat(pieces,ignore_index=True),time.process_time()-started


def cross_day(day):
    started=time.process_time();f=_GROUPS[day]
    return functions.stock_cross(f),functions.market_day(f),time.process_time()-started


def industry_chunk(codes):
    started=time.process_time();pieces=[];name=functions.vid('INDUSTRY-ALGOFLOW-001',2)
    for code in codes:
        f=_GROUPS[code].copy();v=functions.industry_history(f,_DAYS)
        f[name]=f.date.map(v);pieces.append(f)
    return pd.concat(pieces,ignore_index=True),time.process_time()-started


def compute(frame, days, workers=15):
    global _GROUPS,_DAYS
    compute_start=time.perf_counter();overall_before=scope_snapshot()
    _DAYS=days;_GROUPS={code:g for code,g in frame.groupby('code',sort=True)}
    if not 1<=workers<=15:raise ValueError('workers must leave one core for the parent')
    def execute(fn,jobs):
        wall=time.perf_counter();before=scope_snapshot()
        if workers==1:results=[fn(x) for x in jobs]
        else:
            with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:
                results=list(executor.map(fn,jobs,chunksize=1))
        after=scope_snapshot()
        evidence=None if before is None else dict(start=before,end=after,usage=_resource_usage_delta(before,after))
        return results,time.perf_counter()-wall,evidence
    def chunks():return [list(x) for x in np.array_split(sorted(_GROUPS),min(len(_GROUPS),workers*4)) if len(x)]
    first,temporal_wall,temporal_resources=execute(temporal_chunk,chunks());stock=pd.concat([r[0] for r in first],ignore_index=True)
    _GROUPS={day:g for day,g in stock.groupby('date',sort=True)}
    cross,cross_wall,cross_resources=execute(cross_day,days);stock=pd.concat([r[0] for r in cross],ignore_index=True)
    market=functions.market_history(pd.DataFrame([r[1] for r in cross]),days)
    _GROUPS={code:g for code,g in stock.groupby('code',sort=True)}
    final,industry_wall,industry_resources=execute(industry_chunk,chunks());stock=pd.concat([r[0] for r in final],ignore_index=True)
    _GROUPS=None
    timing=dict(workers=workers,temporal_wall_seconds=temporal_wall,cross_wall_seconds=cross_wall,
                industry_history_wall_seconds=industry_wall,
                worker_cpu_seconds=sum(r[1] for r in first)+sum(r[2] for r in cross)+sum(r[1] for r in final),
                phase_resources=dict(temporal=temporal_resources,cross=cross_resources,industry=industry_resources),
                compute_wall_seconds=time.perf_counter()-compute_start)
    if overall_before is not None:
        timing['compute_scope_resources']=_resource_usage_delta(overall_before,scope_snapshot())
    return stock.sort_values(['date','code']).reset_index(drop=True),market,timing


def publish_json(value,target,hot):
    local=Path(hot)/('publish-'+hashlib.sha256(str(target).encode()).hexdigest()+'.json')
    durable_json(local,value)
    publication=ObjectPublication.for_path(target)
    actual=publish_file(local,Path(target),object_publication=publication,prepare_parent=False)
    return dict(path=str(target),sha256=actual,bytes=local.stat().st_size)


def preflight(args):
    from factor_candidates_round10_support import scopes
    from cleanup_s3_retired_trials import client
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    if os.getuid()!=1005 or Path.home()!=Path('/home/wenjie'):
        raise ValueError('wenjie account required')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.revision:
        raise ValueError('executing checkout differs from pushed revision')
    if seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError('protected trading window')
    peers=scopes();own=Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if sum(r['cpu'] for r in peers)>16 or not any(r['group']==own and r['cpu']==16 for r in peers):
        raise ValueError('admitted sixteen-core guard scope required')
    scope=Path('/sys/fs/cgroup')/own.lstrip('/')
    if int((scope/'memory.max').read_text())!=48<<30 or (scope/'memory.swap.max').read_text().strip()!='0':
        raise ValueError('actual scope memory or swap differs from the launch contract')
    memory_current=int(Path('/sys/fs/cgroup/user.slice/user-1005.slice/memory.current').read_text())
    if memory_current+(32<<30)>(128<<30):raise ValueError('account memory headroom insufficient')
    account=client('wenjie').account();quota=int(account['details']['quota']['quota'])
    if int(account['size'])+(1<<30)+(4<<30)>quota:raise ValueError('S3 result and uncertainty reserve exceed quota')
    result=subprocess.run(['quota','-w'],capture_output=True,text=True,check=True)
    row=next(line.split() for line in result.stdout.splitlines() if '/dev/' in line)
    used,limit=int(row[1])*1024,int(row[3])*1024
    if limit-used<SYSTEM_FREE_RESERVE_BYTES+(64<<20):raise ValueError('system disk reserve unavailable')
    environment_path=Path(sys.prefix).parent/'COMPLETE.json';environment=json.loads(environment_path.read_text())
    if not environment['complete'] or environment['lock_sha256']!=digest(REPO/'requirements/server-py314.lock'):
        raise ValueError('locked server environment differs')
    records,registry=registrations()
    return dict(status='passed',at=datetime.now(BEIJING).isoformat(),revision=args.revision,python=sys.executable,
        environment_receipt=str(environment_path),lock_sha256=environment['lock_sha256'],native_threads=1,
        argv=list(sys.argv),execution_environment={k:os.environ.get(k) for k in
            ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS',
             'LD_PRELOAD','MALLOC_CONF','MALLOC_ARENA_MAX','PYTHONMALLOC')},
        scopes=peers,cpu_cores=16,workers=15,guard_memory_bytes=48<<30,expected_scope_bytes=32<<30,
        account_memory_current_bytes=memory_current,system_used_bytes=used,system_quota_bytes=limit,
        s3_account=account,result_budget_bytes=1<<30,summary_uncertainty_and_failure_reserve_bytes=4<<30,
        hot_budget_bytes=3<<30,registry=registry,columns=len(records),formal_days=683,
        scientific='signed six columns; original frozen registry plus single approved definition overlay',
        stability='synthetic complete pipeline, independent prefixes and perturbations passed; quarter precedes full history',
        recovery='full component SHA and immutable manifests; missing components rejected; deterministic equal outputs reusable',
        duration='quarter end-to-end boundary measured; full projected wall over six hours stops before full computation')


def write_values(stock,market,records,target,hot,identity):
    files=[];Path(hot).mkdir(parents=True,exist_ok=True)
    def persist(frame,name):
        local=Path(hot)/name;row=write_frame(frame,local);destination=Path(target)/name
        publication=ObjectPublication.for_path(destination)
        try:existing=publication.object_size(destination)
        except Exception as error:
            if getattr(error,'status',None)!=404:raise
            existing=None
        if existing is not None:
            if existing!=row['bytes'] or publication.readback_sha256(destination)!=row['sha256']:
                raise ValueError('existing output differs; preserve the attempt')
        else:
            publish_file(local,destination,expected_sha256=row['sha256'],object_publication=publication,prepare_parent=False)
        row['path']=str(destination);return row
    stock_records=[r for r in records if r['scope']=='stock'];market_records=[r for r in records if r['scope']=='market']
    for (name,year),part in stock.groupby(['market',stock.date.str[:4]],sort=True):
        columns={r['variant_id']:r['market_columns'][name] for r in stock_records}
        f=part[['date','code',*columns]].rename(columns=columns).reset_index(drop=True)
        files.append(persist(f,name+'-'+year+'.parquet'))
    for year,part in market.groupby(market.date.str[:4],sort=True):
        columns={r['variant_id']:r['shared_market_column'] for r in market_records}
        files.append(persist(part[['date',*columns]].rename(columns=columns).reset_index(drop=True),'market-'+year+'.parquet'))
    if sum(r['bytes'] for r in files)>1<<30:raise ValueError('1b result budget exceeded')
    manifest=dict(complete=True,records=records,files=files,calendar=market.date.tolist(),rows=len(stock),
                  scientific_identity=identity,pool_keys={name:{day:content_hash(sorted(g.code)) for day,g in p.groupby('date')}
                  for name,p in stock.groupby('market')})
    coverage_files=[]
    market_coverage=market[['date','eligible_rows','flow54_valid','flow133_valid','withdrawal_threshold_valid','withdrawal_z_valid']]
    industry_coverage=functions.industry_coverage(stock)
    for name,f in [('market-coverage.parquet',market_coverage),('industry-coverage.parquet',industry_coverage)]:
        coverage_files.append(persist(f,name))
    if sum(r['bytes'] for r in [*files,*coverage_files])>1<<30:raise ValueError('1b result and coverage budget exceeded')
    manifest['coverage_files']=coverage_files
    manifest['industry_peer_coverage_contract']='(industry_valid_f54 - own_valid_f54)/(industry_members - 1); unknown industry is missing; no added percentage gate'
    receipt=publish_json(manifest,Path(target)/'manifest.json',hot)
    return manifest,receipt


def acceptance(inputs,frame,days,records,stock,market,workers=15):
    import verify_factor_candidates_batch1b as verify
    start=time.perf_counter()
    prefix=verify.prefix_checks(frame,days,records,stock,market,functions.FACTORS)
    prefix_seconds=time.perf_counter()-start
    print(json.dumps(dict(stage='prefix_verified',days=len(days),checks=len(prefix['checks']),failed=prefix['failed'],seconds=prefix_seconds)),flush=True)
    start=time.perf_counter();future=verify.future_checks(frame,days,records,stock,market,compute,functions.FACTORS,workers=workers)
    future_seconds=time.perf_counter()-start
    print(json.dumps(dict(stage='future_verified',days=len(days),failed=future['failed'],seconds=future_seconds)),flush=True)
    start=time.perf_counter();corr=verify.correlations(inputs,REPO,stock,market,workers=workers)
    correlation_seconds=time.perf_counter()-start
    print(json.dumps(dict(stage='correlations_verified',days=len(days),pairs=len(corr['pairs']),seconds=correlation_seconds)),flush=True)
    failed=set(prefix['failed'])|set(future['failed'])
    if not corr['market_shared']:failed.update(r['variant_id'] for r in records if r['scope']=='market')
    return verify.clean(dict(status='verified' if not failed else 'column_failures',records=records,
        accepted=[r['variant_id'] for r in records if r['variant_id'] not in failed],failed=sorted(failed),
        prefixes=prefix,future=future,correlations=corr,missing=verify.missing_report(stock,market,records,days),
        prefix_seconds=prefix_seconds,future_seconds=future_seconds,correlation_seconds=correlation_seconds,
        market_same_day=bool(corr['market_shared'])))


def reuse_complete(args,registry):
    publication=ObjectPublication.for_path(args.root)
    marker=publication.read_json(args.root/'COMPLETE.json',optional=True)
    if marker is None:return None
    if not marker.get('complete'):raise ValueError('completion marker is not committed')
    manifest,_=native_json(marker['values']['path'],marker['values']['sha256'])
    result,_=native_json(marker['acceptance']['path'],marker['acceptance']['sha256'])
    identity=manifest['scientific_identity'];body={k:v for k,v in identity.items() if k!='sha256'}
    _,transfer_sha=native_json(args.transfer)
    if (identity['registry']!=registry or identity['transfer_sha256']!=transfer_sha
            or content_hash(body)!=identity['sha256'] or identity['sha256']!=marker['scientific_identity_sha256']
            or result['scientific_identity']!=identity or result['accepted']!=marker['accepted']):
        raise ValueError('complete output scientific identity differs')
    for row in [*manifest['files'],*manifest.get('coverage_files',[])]:
        if ObjectPublication.for_path(row['path']).readback_sha256(row['path'])!=row['sha256']:
            raise ValueError('committed output bytes changed')
    return dict(status=result['status'],reused_complete=True,acceptance=marker['acceptance'],accepted=marker['accepted'])


def run(args):
    from verify_factor_candidates_batch1b import clean
    start=time.perf_counter();proof=preflight(args);records,registry=registrations()
    existing=reuse_complete(args,registry)
    if existing is not None:
        print(json.dumps(existing),flush=True);return existing
    args.hot.mkdir(parents=True,exist_ok=True)
    preflight_path=args.root/'runs'/args.attempt/'preflight.json'
    if ObjectPublication.for_path(preflight_path).read_json(preflight_path,optional=True) is not None:
        raise ValueError('attempt already has a preflight; preserve it and use a new attempt name')
    publish_json(proof,preflight_path,args.hot)
    inputs=Inputs(args.transfer,args.hot/'inputs')
    print(json.dumps(dict(stage='reading_signed_six_inputs')),flush=True)
    factors,days=inputs.factors()
    print(json.dumps(dict(stage='six_inputs_ready',days=len(days),rows=len(factors))),flush=True)
    if days[0]!='2024-01-02' or days[-1]!='2026-10-30':raise ValueError('formal date endpoints differ')
    pool=inputs.pool(days)
    print(json.dumps(dict(stage='pit_pool_ready',rows=len(pool))),flush=True)
    left=pd.MultiIndex.from_frame(pool[['date','code']]);right=pd.MultiIndex.from_frame(factors[['date','code']])
    if len(pool)!=3517578 or len(left.difference(right)) or len(right.difference(left)):
        raise ValueError('factor and signed 1a PIT stock pools differ')
    pool_keys={name:{day:content_hash(sorted(g.code)) for day,g in p.groupby('date')} for name,p in pool.groupby('market')}
    metadata=['date','code','industry','market','pool','is_suspended']
    frame=pool[metadata].merge(factors,on=['date','code'],validate='one_to_one')
    del pool,factors
    identity=dict(registry=registry,transfer_sha256=inputs.transfer_sha,
                  source_bindings=inputs.scientific_bindings,formal_start=days[0],formal_end=days[-1],pool_keys=pool_keys)
    identity['sha256']=content_hash(identity)
    setup_seconds=time.perf_counter()-start
    quarter=[d for d in days if d<='2024-03-31'];small=frame.loc[frame.date.isin(quarter)].copy()
    trials=[];reference=None;best=None
    for workers in (1,4,8,15):
        print(json.dumps(dict(stage='quarter_compute',workers=workers,rows=len(small))),flush=True)
        t=time.perf_counter();stock,market,timing=compute(small,quarter,workers)
        elapsed=time.perf_counter()-t;trials.append(dict(wall_seconds=elapsed,**timing))
        if reference is None:reference=(stock,market)
        else:
            pd.testing.assert_frame_equal(stock,reference[0],check_exact=True)
            pd.testing.assert_frame_equal(market,reference[1],check_exact=True)
        if best is None or elapsed<best[0]:best=(elapsed,stock,market)
    t=time.perf_counter();pilot_manifest,pilot_receipt=write_values(best[1],best[2],records,
        args.root/'runs'/args.attempt/'pilot/values',args.hot/'pilot-output',identity)
    pilot_publication=time.perf_counter()-t
    t=time.perf_counter();pilot_acceptance=acceptance(inputs,small,quarter,records,best[1],best[2])
    pilot_validation=time.perf_counter()-t
    publish_json(pilot_acceptance,args.root/'runs'/args.attempt/'pilot/acceptance.json',args.hot)
    scale=len(frame)/len(small)
    elapsed_before_gate=time.perf_counter()-start
    projected=elapsed_before_gate+best[0]*scale+pilot_publication*scale+pilot_validation*scale
    gate=dict(passed=projected<=6*3600,projected_full_seconds=projected,limit_seconds=6*3600,
        setup_seconds=setup_seconds,quarter_days=len(quarter),quarter_rows=len(small),formal_days=len(days),formal_rows=len(frame),
        scale_by_stock_days=scale,trials=trials,elapsed_before_gate_seconds=elapsed_before_gate,
        pilot_compute_seconds=best[0],pilot_publication_and_native_readback_seconds=pilot_publication,
        pilot_validation_seconds=pilot_validation,measured_boundary='all elapsed setup, worker trials and pilot acceptance once; full compute, publication/native readback and scientific acceptance scaled from the best quarter by stock-days',
        cost_includes_four_bounded_worker_trials=True,pilot_manifest=pilot_receipt)
    publish_json(gate,args.root/'runs'/args.attempt/'speed-gate.json',args.hot)
    print(json.dumps(dict(stage='quarter_gate',**gate)),flush=True)
    if not gate['passed']:return dict(status='stopped_at_speed_gate',gate=gate)
    print(json.dumps(dict(stage='full_compute',workers=15,rows=len(frame))),flush=True)
    t=time.perf_counter();stock,market,timing=compute(frame,days)
    pd.testing.assert_frame_equal(stock.loc[stock.date.isin(quarter)].reset_index(drop=True),best[1],check_exact=True)
    pd.testing.assert_frame_equal(market.loc[market.date.isin(quarter)].reset_index(drop=True),best[2],check_exact=True)
    full_compute_seconds=time.perf_counter()-t
    manifest,manifest_receipt=write_values(stock,market,records,args.root/'runs'/args.attempt/'full/values',args.hot/'full-output',identity)
    result=acceptance(inputs,frame,days,records,stock,market)
    held=set(result['failed'])|set(pilot_acceptance['failed'])
    result['failed']=sorted(held);result['accepted']=[r['variant_id'] for r in records if r['variant_id'] not in held]
    result['status']='column_failures' if held else 'verified'
    result.update(account='wenjie',revision=args.revision,started_at=proof['at'],ended_at=datetime.now(BEIJING).isoformat(),
        wall_seconds=time.perf_counter()-start,full_compute_seconds=full_compute_seconds,timing=timing,
        scientific_identity=identity,manifest=manifest,manifest_receipt=manifest_receipt,quarter_gate=gate,
        pilot_overlap_exact=True,preflight=proof,source_transfer=dict(path=str(args.transfer),sha256=inputs.transfer_sha))
    receipt=publish_json(clean(result),args.root/'runs'/args.attempt/'full/acceptance.json',args.hot)
    publish_json(dict(complete=True,status=result['status'],accepted=result['accepted'],failed=result['failed'],
        scientific_identity_sha256=identity['sha256'],acceptance=receipt,values=manifest_receipt),args.root/'COMPLETE.json',args.hot)
    print(json.dumps(dict(stage='complete',status=result['status'],accepted=len(result['accepted']),failed=result['failed'],wall_seconds=result['wall_seconds'])),flush=True)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--transfer',type=Path,required=True);parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True);parser.add_argument('--revision',required=True)
    parser.add_argument('--attempt',default='r01');args=parser.parse_args()
    if not str(args.root).startswith('/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch1b/'):
        raise ValueError('output must use the approved hdd-store prefix')
    if args.hot.parent!=Path('/tmp') or not args.hot.name.startswith('wenjie-fc-round18-a-hot-') or args.hot.is_symlink():
        raise ValueError('hot cache outside the task namespace')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    result=run(args)
    return 0 if result.get('status') in ('verified','column_failures') else 3


if __name__=='__main__':raise SystemExit(main())
