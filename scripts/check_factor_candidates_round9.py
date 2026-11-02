#!/usr/bin/env python3
"""Explain the signed 5% / risk-warning discrepancies without changing values."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import time
import run_factor_candidates_batch1a as base
from run_factor_candidates_round8 import source_manifest, read_part, native_readback
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.anchors.l1_io import read_l1_day_page
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from algobench.sse_original_order_rules import half_up_ratio
from sirui_trading_window import BEIJING, seconds_until_allowed

ST='VAR-REGIME-RULESET-001-03'
BAND='VAR-REGIME-RULESET-001-06'


def classification(name, reference, upper, lower):
    risk=bool(re.search(r'\*?ST',str(name).upper()))
    valid=all(pd.notna(x) and np.isfinite(x) and x>0 for x in (reference,upper,lower))
    matched=False
    if valid:
        p,u,l=(int(round(float(x)*100)) for x in (reference,upper,lower))
        matched=half_up_ratio(p,105)==u and half_up_ratio(p,95)==l
    return ('风险警示漏标' if risk else '涨跌停价数据问题' if not matched else '其他'),matched


def name_query(row):
    day,code,market=row
    telemetry=[]
    try:
        f=read_l1_day_page('instrument_daily',day=day,lower=code,upper=code,
            exchange=base.MARKETS[market][0],columns=('order_book_id','date','name','status','special_type'),
            telemetry=telemetry.append)
        if len(f)!=1:raise ValueError('expected exactly one historical instrument row')
        return dict(date=day,code=code,**f.iloc[0].drop(labels=['date','order_book_id']).to_dict(),telemetry=telemetry)
    except Exception as exc:
        return dict(date=day,code=code,name=None,query_error=type(exc).__name__+': '+str(exc),telemetry=telemetry)


def checked_manifest(path, expected):
    if _sha256_file(path)!=expected:raise ValueError('signed manifest differs: '+str(path))
    m=json.loads(path.read_text())
    if not m['complete']:raise ValueError('source incomplete')
    return m


def filtered_inputs(m, keys, fields):
    parts=[];months=set(keys.date.str[:7])
    for row in m['files']:
        if row['month'] not in months:continue
        if _sha256_file(row['path'])!=row['sha256']:raise ValueError('signed month differs')
        f=pd.read_parquet(row['path'],columns=['date','code',*fields])
        parts.append(keys.merge(f,on=['date','code'],how='inner',validate='one_to_one'))
    result=pd.concat(parts,ignore_index=True)
    if len(result)!=len(keys):raise ValueError('selected source keys incomplete')
    return result


def run(args):
    started=datetime.now(BEIJING).isoformat();wall=time.perf_counter();cpu=time.process_time()
    original=source_manifest(args.source)
    signed=json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1c-ruleset06-acceptance.json').read_text())
    bpath=args.ruleset/'values/manifest.json'
    expected=next(r['sha256'] for r in signed['acceptance']['native_manifest_readback'] if r['path']==str(bpath))
    bands=checked_manifest(bpath,expected);parts=[]
    for a,b in zip(original['files'],bands['files']):
        f=read_part(a,original['records'])[['date','code','market',ST]]
        g=read_part(b,bands['records'])[['date','code',BAND]]
        f=f.merge(g,on=['date','code'],validate='one_to_one')
        parts.append(f.loc[f.date.ge('2024-01-02') & f[BAND].eq('5%') & ~f[ST].eq('ST或风险警示')].copy())
    f=pd.concat(parts,ignore_index=True).sort_values(['market','date','code']).reset_index(drop=True)
    counts=f.groupby(['market',f.date.ge('2026-07-06').rename('after')],observed=True).size().to_dict()
    if counts!={('sse',False):617,('sse',True):79,('szse',False):11}:raise ValueError('707 signed discrepancy keys differ: '+str(counts))
    keys=f[['date','code']]
    raw=checked_manifest(args.raw/'inputs/manifest.json',original['source_manifest_sha256'])
    extra=checked_manifest(args.source/'inputs/manifest.json',original['input_manifest_sha256'])
    f=f.merge(filtered_inputs(raw,keys,['is_st','prev_close','limit_up','limit_down']),on=['date','code'],validate='one_to_one')
    f=f.merge(filtered_inputs(extra,keys,['special_type','status','instrument_present']),on=['date','code'],validate='one_to_one')
    with ProcessPoolExecutor(max_workers=2) as pool:
        names=list(pool.map(name_query,f[['date','code','market']].itertuples(index=False,name=None)))
    named=pd.DataFrame(names).rename(columns={'special_type':'queried_special_type','status':'queried_status'})
    f=f.merge(named,on=['date','code'],validate='one_to_one')
    f['name_source']='Doris l1.instrument_daily.name；date为该股票日'
    f['ruleset03_source']='Doris l1.st_status.is_st；0→普通，1→ST或风险警示；缺行→缺失'
    f['limit_up_ratio']=f.limit_up/f.prev_close-1
    f['limit_down_ratio']=1-f.limit_down/f.prev_close
    classes=[classification(n,p,u,l) for n,p,u,l in f[['name','prev_close','limit_up','limit_down']].itertuples(index=False,name=None)]
    f['classification']=[r[0] for r in classes];f['rounded_5pct_matches']=[r[1] for r in classes]
    if 'query_error' in f:
        f.loc[f.query_error.notna(),'classification']='其他'
    f['cause']=np.where(f.classification.eq('风险警示漏标'),
        '当日instrument_daily.name含ST，但同日st_status.is_st未标1；生产映射仅消费is_st，未以名称或special_type交叉核对',
        np.where(f.classification.eq('涨跌停价数据问题'),'前收与上下限制价不满足按5%四舍五入到分的成对关系','上下限制价按5%相符；现有证据不足以判定制度原因，交审核'))
    f.loc[f.name.isna(),'cause']='当日证券名称来源为空，无法核对ST名称；上下限制价按5%相符，风险警示身份待审核'
    rows=json.loads(f.to_json(orient='records',force_ascii=False))
    for row in rows:row.pop('telemetry',None)
    receipt=dict(status='verified',account='wangly',revision=args.revision,start=started,end=datetime.now(BEIJING).isoformat(),
        rows=rows,count=len(f),classifications=f.classification.value_counts().to_dict(),
        by_period=[dict(market=k[0],after_20260706=bool(k[1]),count=int(v)) for k,v in counts.items()],
        source_manifest_sha256=_sha256_file(args.source/'values/manifest.json'),ruleset_manifest_sha256=expected,
        raw_manifest_sha256=_sha256_file(args.raw/'inputs/manifest.json'),extra_manifest_sha256=_sha256_file(args.source/'inputs/manifest.json'),
        query_count=sum(len(r['telemetry']) for r in names),query_errors=[r for r in names if 'query_error' in r],
        source_field_counts={c:{str(k):int(v) for k,v in f[c].value_counts(dropna=False).items()} for c in ['is_st','special_type','status','queried_special_type','queried_status']},
        recommendation='按历史生效日核对st_status源的生产/同步；以同日instrument_daily.name/special_type交叉核对并记录冲突。风险警示状态修订另行审核、版本化重算RULESET-03；RULESET-06维持真实限制价分类，不覆盖现有RUN_ID。',
        rules='2023沪4.4.10、深4.5.5；涨跌幅限制价格及四舍五入见沪3.3.13/3.3.17、深3.3.14/3.3.19；2026正文无单独5%档，不自行补制度规则',
        original_outputs_unchanged=True,cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall)
    if source_manifest(args.source)!=original or _sha256_file(bpath)!=expected:raise ValueError('immutable source changed')
    args.root.mkdir(parents=True,exist_ok=False)
    path=args.root/'checks.json';durable_json(path,receipt)
    proof=native_readback(args.root,[dict(path=str(path),sha256=_sha256_file(path))])
    durable_json(args.root/'readback.json',proof)
    base.emit('checks_complete',count=len(f),classifications=receipt['classifications'],seconds=receipt['wall_seconds'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ['source','ruleset','raw','root']:p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--revision',required=True);args=p.parse_args()
    if os.environ.get('USER')!='wangly' or subprocess.check_output(['git','rev-parse','HEAD'],cwd=base.REPO,text=True).strip()!=args.revision:raise ValueError('execution identity differs')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('protected trading window')
    pa.set_cpu_count(1);pa.set_io_thread_count(1);run(args)
if __name__=='__main__':main()
