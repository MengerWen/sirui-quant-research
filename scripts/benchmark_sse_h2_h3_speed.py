"""Bounded workload selection, cold SQL grading and SSE calibration comparison."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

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


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('inventory','sql-grade'))
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--grade',type=int,default=3)
    parser.add_argument('--dates',nargs='+')
    args=parser.parse_args(argv)
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.expected_revision:
        raise ValueError('speed gate requires the published revision')
    CONTROL.mkdir(parents=True,exist_ok=True)
    HOT.mkdir(parents=True,exist_ok=True)
    if args.mode=='inventory':
        inventory(args)
    else:
        sql_grade(args)


if __name__=='__main__':
    main()
