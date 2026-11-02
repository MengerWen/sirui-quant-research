#!/usr/bin/env python3
"""Export the frozen pool scope or fetch its bounded whole-day suspension history."""
from __future__ import annotations
import argparse
from contextlib import redirect_stdout,redirect_stderr
from dataclasses import asdict
from datetime import datetime
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import run_factor_candidates_batch1a as base
from run_factor_candidates_round8 import source_manifest,CHECKS,native_readback
import pandas as pd
import pyarrow as pa
from algobench.anchors.rqdata_fetch import BatchManifest,normalize_suspension_status,_sha256_file
from algobench.anchors.rqdata_minute_dataset import minute_stock_code
from algobench.anchors.rqdata_network import SocketBudget,assert_download_window,session_rate_applies,load_paced_client
from algobench.durable_control import durable_json
from fetch_factor_candidates_references import active_rqdata_peers,moment
from sirui_trading_window import is_trading_day
from result_transfer_contract import publish,verify


def expected_grid(scope,codes):
    parts=[];calendar=pd.Index(scope['calendar'])
    for code in codes:
        m=scope['instruments'][code]
        days=calendar[(calendar>=m['listed_date']) & ((calendar<=m['de_listed_date']) if m['de_listed_date'] else True)]
        parts.append(pd.DataFrame(dict(code=code,date=days)))
    return pd.concat(parts,ignore_index=True)


def validate_states(frame,scope,codes):
    if frame.duplicated(['code','date']).any():raise ValueError('duplicate daily suspension key')
    expected=expected_grid(scope,codes)
    f=expected.merge(frame,on=['code','date'],how='left',validate='one_to_one')
    if f.is_suspended.isna().any():
        raise ValueError('missing active suspension cells: '+str(f.loc[f.is_suspended.isna(),['code','date']].head().to_dict('records')))
    return f.sort_values(['code','date']).reset_index(drop=True)


def scope(args):
    if os.environ.get('USER')!='wangly':raise ValueError('scope producer must be wangly')
    m=source_manifest(args.source)
    raw,days=base.load_inputs(argparse.Namespace(root=args.input_source))
    codes=set()
    for row in m['files']:codes.update(base.read_checked(row).code)
    metadata=raw[['code','listed_date','de_listed_date']].drop_duplicates()
    if metadata.groupby('code').listed_date.nunique().gt(1).any():raise ValueError('listing origin changed')
    metadata=metadata.sort_values('de_listed_date').drop_duplicates('code',keep='last').set_index('code')
    calendar=json.loads(CHECKS.read_text())['B3']['calendar']
    calendar=[d for d in calendar if '2023-07-01'<=d<='2026-10-30']
    instruments={c:{'listed_date':str(metadata.loc[c,'listed_date']),
        'de_listed_date':str(metadata.loc[c,'de_listed_date']) if str(metadata.loc[c,'de_listed_date']) not in ['','nan','<NA>','NaT'] else ''} for c in sorted(codes)}
    body=dict(schema='factor-candidates-suspension-scope-v1',revision=args.revision,calendar=calendar,
        start='2023-07-01',end='2026-10-30',instruments=instruments,codes=sorted(codes),
        source_manifest_sha256=_sha256_file(args.source/'values/manifest.json'),
        input_manifest_sha256=_sha256_file(args.input_source/'inputs/manifest.json'),
        pool_rows=m['rows'],pool_rule='union of exact frozen 1c r01 pool; states cover inclusive listing intervals')
    durable_json(args.root/'scope.json',body)
    native_readback(args.root,[dict(path=str(args.root/'scope.json'),sha256=_sha256_file(args.root/'scope.json'))])
    result=publish(args.root,producer='wangly',producer_host=socket.gethostname(),git_revision=args.revision)
    base.emit('scope_sealed',codes=len(codes),days=len(calendar),transfer=result)


def fetch(args):
    if os.environ.get('USER')!='wenjie':raise ValueError('suspension producer must be wenjie')
    if active_rqdata_peers():
        base.emit('deferred',peers=active_rqdata_peers(),opened_connection=False);return 75
    verify(args.scope,expected_producer='wangly',write_marker=False)
    if not (args.scope/'_IMPORT_VERIFIED').exists():raise ValueError('scope import marker missing')
    s=json.loads((args.scope/'scope.json').read_text());pa.set_cpu_count(1);pa.set_io_thread_count(1)
    identity=base.content_hash(s);manifest_path=args.root/'manifest.json'
    previous=json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    if previous and previous['scope_sha256']!=identity:raise ValueError('scope identity differs on recovery')
    if (args.root/'_SUCCESS').exists():raise ValueError('sealed source must not be changed')
    last=[0.]
    def window():
        assert_download_window(moment(),is_trading_day=is_trading_day)
        if time.monotonic()-last[0]>=1:
            peers=active_rqdata_peers();last[0]=time.monotonic()
            if peers:raise RuntimeError('another RQData connection appeared; stop before next request')
    window()
    if active_rqdata_peers():base.emit('deferred',opened_connection=False);return 75
    network=SocketBudget(window=window,throttle=lambda:session_rate_applies(moment(),is_trading_day=is_trading_day))
    with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):rq=load_paced_client(network)
    quota_before=dict(rq.user.get_quota());start=moment().isoformat();wall=time.perf_counter()
    m=previous or dict(schema='factor-candidates-suspensions-v1',complete=False,scope_sha256=identity,
        scope_source_sha256=_sha256_file(args.scope/'scope.json'),revision=args.revision,start=start,
        source='RQData is_suspended; whole-day only',files=[],batches=[],quota_before=quota_before,
        calendar=s['calendar'],codes=s['codes'],instruments=s['instruments'])
    revisions=m.setdefault('execution_revisions',[m['revision']])
    if args.revision not in revisions:revisions.append(args.revision)
    durable_json(manifest_path,m)
    batches=BatchManifest(args.root/'batches.jsonl')
    for offset in range(0,len(s['codes']),256):
        codes=s['codes'][offset:offset+256];key=f'{offset:05d}';path=args.root/'states'/f'{key}.parquet'
        window();quota=dict(rq.user.get_quota())
        estimate=max(16<<20,int(max([r['quota_bytes'] for r in m['batches']]+[0])*1.25))
        cached=any(r.batch_key==key and r.content_sha256 for r in batches.records)
        if not cached and int(quota['bytes_limit'])-int(quota['bytes_used'])<estimate:
            base.emit('quota_wait',quota=quota,estimate=estimate,opened_connection=True);return 75
        def get():
            window();raw=rq.is_suspended([minute_stock_code(c) for c in codes],start_date=s['start'],end_date=s['end'])
            frame=normalize_suspension_status(raw)
            frame=validate_states(frame,s,codes).rename(columns={'code':'rq_code'})
            frame.rq_code=frame.rq_code.map(minute_stock_code)
            return frame
        r=batches.run(dataset='suspension_reference',batch_key=key,path=path,fetcher=get,force=False,
            strict_cache=True,compression='zstd',propagate_errors=(Exception,))
        if r.status not in ['fetched','cached']:raise ValueError('suspension batch failed')
        f=pd.read_parquet(path);f['code']=f.rq_code.str[:6];validate_states(f[['code','date','is_suspended']],s,codes)
        after=dict(rq.user.get_quota());record=dict(path=str(path.relative_to(args.root)),sha256=r.content_sha256,
            bytes=path.stat().st_size,rows=r.rows,batch_key=key)
        m['files']=[x for x in m['files'] if x['batch_key']!=key]+[record]
        m['batches'].append(dict(batch_key=key,status=r.status,quota_before=quota,quota_after=after,
            quota_bytes=int(after['bytes_used'])-int(quota['bytes_used'])))
        if sum(r['bytes'] for r in m['files'])>64<<20:raise ValueError('suspension storage budget exceeded')
        durable_json(manifest_path,m);base.emit('suspension_batch',batch=key,rows=r.rows,quota_bytes=m['batches'][-1]['quota_bytes'])
    frames=[]
    for r in m['files']:
        path=args.root/r['path']
        if _sha256_file(path)!=r['sha256']:raise ValueError('signed suspension shard changed')
        f=pd.read_parquet(path);f['code']=f.rq_code.str[:6];frames.append(f[['code','date','is_suspended']])
    f=validate_states(pd.concat(frames,ignore_index=True),s,s['codes'])
    sample=f.loc[f.code.eq('000711')&f.date.eq('2025-09-05')]
    if len(sample)!=1 or not sample.is_suspended.iloc[0]:raise ValueError('known actual suspension sample differs')
    m.update(complete=True,rows=len(f),suspended_rows=int(f.is_suspended.sum()),end=moment().isoformat(),
        wall_seconds=time.perf_counter()-wall,quota_after=dict(rq.user.get_quota()),network=network.snapshot(),
        coverage='every active listing-interval stock-day; no missing boolean and no duplicate key',
        known_sample=sample.to_dict('records'))
    durable_json(manifest_path,m)
    from algobench.artifact_io import ObjectPublication
    publication=ObjectPublication.for_path(args.root)
    for r in m['files']:
        if publication.readback_sha256(args.root/r['path'])!=r['sha256']:raise ValueError('native suspension shard differs')
    if publication.readback_sha256(manifest_path)!=_sha256_file(manifest_path):raise ValueError('native manifest differs')
    result=publish(args.root,producer='wenjie',producer_host=socket.gethostname(),git_revision=args.revision)
    base.emit('suspensions_sealed',rows=len(f),codes=len(s['codes']),transfer=result)
    return 0


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('stage',choices=['scope','fetch'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--revision',required=True)
    for name in ['source','input-source','scope']:p.add_argument('--'+name,type=Path)
    a=p.parse_args()
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=base.REPO,text=True).strip()!=a.revision:raise ValueError('execution SHA differs')
    assert_download_window(moment(),is_trading_day=is_trading_day)
    a.root.mkdir(parents=True,exist_ok=True)
    return {'scope':scope,'fetch':fetch}[a.stage](a)
if __name__=='__main__':raise SystemExit(main())
