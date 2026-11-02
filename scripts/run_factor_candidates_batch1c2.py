#!/usr/bin/env python3
"""Compute and verify the thirteen approved daily market controls on wangly."""
from __future__ import annotations
import argparse
from datetime import date,datetime,timedelta
import itertools
import json
import math
import os
from pathlib import Path
import subprocess
import time
import run_factor_candidates_batch1a as base
from run_factor_candidates_round8 import source_manifest,read_part,native_readback
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.anchors.rqdata_futures_contracts import immutable_json
from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1c2 import features,COLUMNS,EXPIRY,OI,CURVE
from algobench.formal.preregister import load_preregister_document
from result_transfer_contract import _manifest_inventory
from sirui_trading_window import BEIJING,seconds_until_allowed,is_trading_day,CALENDAR_PATH,calendar as holiday_calendar
from verify_factor_candidates_batch1c import equal,json_value

PRE=base.REPO/'PLAN/factor_preregister_candidates_batch1c_v1.yaml'


def read_source(root):
    marker=json.loads((root/'_IMPORT_VERIFIED').read_text())
    transfer=json.loads((root/'TRANSFER_MANIFEST.json').read_text());success=json.loads((root/'_SUCCESS').read_text())
    sha=_sha256_file(root/'TRANSFER_MANIFEST.json')
    if marker['manifest_sha256']!=sha or success['manifest_sha256']!=sha or transfer['producer']!='wenjie':raise ValueError('futures import signature differs')
    _,inventory=_manifest_inventory(transfer);checked=[]
    for name in ['manifest.json','daily.parquet','contract_information.json']:
        digest=_sha256_file(root/name)
        if digest!=inventory[name]['sha256']:raise ValueError('signed futures dependency differs: '+name)
        checked.append(dict(path=str(root/name),sha256=digest,bytes=(root/name).stat().st_size))
    m=json.loads((root/'manifest.json').read_text())
    if not m['complete']:raise ValueError('futures source incomplete')
    info=immutable_json(root/'contract_information.json')
    return pd.read_parquet(root/'daily.parquet'),info,dict(import_marker=marker,transfer_sha256=sha,dependencies=checked,manifest=m)


def expiry_days(days,information):
    full=list(days);needed=[]
    for symbol in ('IC','IM'):
        live=sorted(v['last_trading_date'] for k,v in information.items() if k.startswith(symbol) and v['listed_date']<=days[-1]<=v['last_trading_date'])
        if len(live)<2:raise ValueError('last factor day lacks two live contracts')
        needed.append(live[0])
    last=max(needed)
    cursor=date.fromisoformat(full[-1])+timedelta(days=1)
    while cursor.isoformat()<=last:
        if str(cursor.year) not in holiday_calendar():raise ValueError('official holiday calendar does not cover expiry')
        if is_trading_day(cursor):full.append(cursor.isoformat())
        cursor+=timedelta(days=1)
    # The existing official 2026 calendar must agree with every signed 1c day.
    lo=max('2026-01-01',days[0]);hi=days[-1]
    observed=[x.date().isoformat() for x in pd.date_range(lo,hi) if is_trading_day(x.date())]
    if observed!=[x for x in days if lo<=x<=hi]:raise ValueError('signed and official trading calendars conflict')
    return full


def oracle(day,daily,info,days,full):
    """Literal scalar calculation, including each historical day's own pair."""
    records={(r.rq_code,r.date):(r.close,r.volume,r.open_interest) for r in daily.itertuples()}
    positions={d:i for i,d in enumerate(days)};start=daily.date.min()
    def pair(t,s):
        candidates=[(v['last_trading_date'],k) for k,v in info.items() if k.startswith(s) and v['listed_date']<=t<=v['last_trading_date']]
        return [k for _,k in sorted(candidates)[:2]]
    def bar(code,t):return records.get((code,t),(math.nan,math.nan,math.nan))
    def spread(t,s,offset=1,fixed=None):
        j=positions[t]-offset
        if t<start or j<0:return math.nan
        n,f=fixed or pair(t,s);a,b=bar(n,days[j]),bar(f,days[j])
        return math.log(a[0]/b[0])*10000 if all(math.isfinite(v) and v>0 for v in (a[0],b[0],a[1],b[1])) else math.nan
    i=positions[day];out={c:math.nan for c in COLUMNS}
    if day<start:return out
    clocks=[]
    for s in ('IC','IM'):
        n,f=pair(day,s);clocks.append(sum(day<d<=info[n]['last_trading_date'] for d in full))
        def oi_change(offset):
            if i-offset-1<0:return math.nan
            before=days[i-offset-1];after=days[i-offset]
            na,nb,fa,fb=bar(n,before)[2],bar(n,after)[2],bar(f,before)[2],bar(f,after)[2]
            if any(not math.isfinite(v) or v<0 for v in (na,nb,fa,fb)) or na+fa<=0:return math.nan
            return min(max(na-nb,0),max(fb-fa,0))/(na+fa)
        o=oi_change(1);out[OI[s][0]]=o;out[OI[s][2]]=o-oi_change(2)
        if i>=2:
            a=[bar(k,days[i-1])[2] for k in (n,f)];b=[bar(k,days[i-2])[2] for k in (n,f)]
            if all(math.isfinite(v) and v>=0 for v in a+b):out[OI[s][1]]=sum(a)-sum(b)
        current=spread(day,s);out[CURVE[s][0]]=current;out[CURVE[s][1]]=current-spread(day,s,2,(n,f))
        history=[spread(t,s) for t in days[max(0,i-60):i]];history=[v for v in history if math.isfinite(v)]
        if len(history)>=40:
            mean=sum(history)/len(history);std=math.sqrt(sum((x-mean)**2 for x in history)/(len(history)-1))
            if std>0:out[CURVE[s][2]]=(current-mean)/std
    if clocks[0]!=clocks[1]:raise ValueError('oracle expiry conflict')
    out[EXPIRY]=clocks[0];return out


def audit(market,selection,daily,info,days,full):
    eligible=[d for d in days if d>='2024-01-02'];picked=[];coverage={};boundary=[]
    ic=selection.loc[selection.symbol.eq('IC')].set_index('date')
    expiries=sorted(set(ic.near_expiry)&set(eligible))
    for expiry in expiries:
        i=days.index(expiry)
        for offset in range(-3,4):
            if 0<=i+offset<len(days) and days[i+offset] in ic.index:
                d=days[i+offset]
                for symbol in ('IC','IM'):
                    row=selection.loc[selection.date.eq(d)&selection.symbol.eq(symbol)].iloc[0]
                    expected=sorted((v['last_trading_date'],k) for k,v in info.items() if k.startswith(symbol) and v['listed_date']<=d<=v['last_trading_date'])[:2]
                    if [row.near,row.far]!=[x[1] for x in expected]:raise ValueError('selection mismatch: '+d)
                    boundary.append(dict(date=d,symbol=symbol,near=row.near,far=row.far,expiry=expiry,offset=offset,passed=True))
    expiry=expiries[len(expiries)//2];i=days.index(expiry)
    for label,d in [('到期当天',expiry),('到期前一日',days[i-1]),('换到新合约首日',days[i+1])]:coverage[label]=d;picked.append(d)
    for d in eligible[::max(1,len(eligible)//9)]:
        if d not in picked:picked.append(d)
        if len(picked)==10:break
    if len(picked)!=10:raise ValueError('ten manual dates required')
    comparisons=[];future=[];lookup=market.set_index('date')
    for d in picked:
        expected=oracle(d,daily,info,days,full)
        for c in COLUMNS:
            if not equal(expected[c],lookup.loc[d,c]):raise ValueError('manual scalar mismatch: '+str((d,c,expected[c],lookup.loc[d,c])))
            comparisons.append(dict(date=d,variant=c,expected=json_value(expected[c]),actual=json_value(lookup.loc[d,c]),passed=True))
        changed=daily.copy();mask=changed.date.ge(d)
        for c in ['open','high','low','close','volume','total_turnover','open_interest','settlement']:changed.loc[mask,c]=1234567.
        altered,_=features(changed,info,days[:days.index(d)+1],full)
        if not all(equal(lookup.loc[d,c],altered.iloc[-1][c]) for c in COLUMNS):raise ValueError('future data changed a feature: '+d)
        future.append(dict(date=d,mutated='T及之后所有日线价格、成交量额、持仓量及结算价',columns=13,passed=True))
    return dict(samples=picked,coverage=coverage,comparisons=comparisons,selection_boundary=boundary,future_information=future)


def check_lag_coverage(selection,daily,information,days):
    lookup=daily.set_index(['rq_code','date']);first=daily.date.min();positions={d:i for i,d in enumerate(days)}
    expected=[]
    for row in selection.itertuples():
        for lag in (1,2,3):
            i=positions[row.date]-lag
            previous=days[i] if i>=0 else None
            for code in (row.near,row.far):
                if previous is None or previous<first or previous<information[code]['listed_date']:
                    expected.append(dict(date=row.date,symbol=row.symbol,contract=code,lag=lag,input_date=previous,
                        reason='签收数据起点之前' if previous is None or previous<first else '该实际合约尚未挂牌'))
                    continue
                if (code,previous) not in lookup.index:raise ValueError('active contract lag row missing: '+str((row.date,code,previous)))
                source=lookup.loc[(code,previous)]
                if not np.isfinite(source.open_interest) or source.open_interest<0 or not np.isfinite(source.volume) or source.volume<0:
                    raise ValueError('active contract lag field missing: '+str((row.date,code,previous)))
                if source.volume>0 and (not np.isfinite(source.close) or source.close<=0):
                    raise ValueError('traded contract close invalid: '+str((row.date,code,previous)))
    return expected


def run(args):
    wall=time.perf_counter();cpu=time.process_time();start=datetime.now(BEIJING).isoformat();pa.set_cpu_count(1);pa.set_io_thread_count(1)
    old=source_manifest(args.pool);days=old['calendar'];daily,info,source=read_source(args.futures)
    pre=load_preregister_document(PRE);records=[r for r in pre['records'] if r['batch']=='1c-2']
    if set(r['variant_id'] for r in records)!=set(COLUMNS):raise ValueError('13-column frozen inventory differs')
    full=expiry_days(days,info);calc_start=time.perf_counter();market,selection=features(daily,info,days,full)
    calc_wall=time.perf_counter()-calc_start;expected_lag_gaps=check_lag_coverage(selection,daily,info,days)
    manual=audit(market,selection,daily,info,days,full)
    broadcast=[]
    for row in old['files']:
        pool=read_part(row,old['records'])[['date','code','market']]
        expanded=pool.merge(market,on='date',how='left',validate='many_to_one')
        unique=expanded.groupby('date',observed=True)[COLUMNS].nunique(dropna=False)
        if not unique.eq(1).all().all():raise ValueError('market broadcast varies within date')
        broadcast.append(dict(partition=Path(row['path']).name,rows=len(pool),dates=len(unique),columns=13,passed=True))
    descriptions=[]
    for year,g in market.groupby(market.date.str[:4]):
        for c in COLUMNS:
            descriptions.append(dict(year=year,variant=c,rows=len(g),missing=int(g[c].isna().sum()),missing_rate=float(g[c].isna().mean()),quantiles={str(k):json_value(v) for k,v in g[c].quantile([0,.25,.5,.75,1]).items()}))
    high=[]
    for family,columns in [('FUT-OIMIGRATION',OI['IC']+OI['IM']),('FUT-CURVESTATE',CURVE['IC']+CURVE['IM'])]:
        for a,b in itertools.combinations(columns,2):
            both=market.loc[market.date.ge('2024-01-02'),[a,b]].dropna();correlation=both[a].corr(both[b])
            if abs(correlation)>.95:high.append(dict(family=family,left=a,right=b,correlation=float(correlation),rows=len(both)))
    formal=market.loc[market.date.ge('2024-01-02')]
    if formal[EXPIRY].isna().any():raise ValueError('unexpected formal expiry missing')
    for s in ('IC','IM'):
        expected=market[CURVE[s][0]].shift(1).rolling(60,min_periods=1).count().lt(40)
        if not market[CURVE[s][2]].isna().equals(market[CURVE[s][0]].isna()|expected):raise ValueError('unexpected standardized missingness')
    root=args.root/'values'
    root.mkdir(parents=True,exist_ok=False)
    output=market.rename(columns={r['variant_id']:r['shared_market_column'] for r in records})
    files=[base.write_frame(output,root/'market.parquet'),base.write_frame(selection,args.root/'selection.parquet')]
    if sum(r['bytes'] for r in files)>16<<20:raise ValueError('market output budget exceeded')
    manifest=dict(complete=True,code_sha=args.revision,records=records,files=files,calendar=days,rows=len(market),preregister_sha256=_sha256_file(PRE),
        source=source,source_pool_manifest_sha256=_sha256_file(args.pool/'values/manifest.json'),expiry_calendar=full,
        official_calendar_sha256=_sha256_file(CALENDAR_PATH),scope='one shared market table; 13 variants; no model',
        missing_contract='pre-2023-12-01 warmup has no signed futures data; null; initial lags and 60/40 history requirements propagate null')
    durable_json(root/'manifest.json',manifest);readback=native_readback(args.root,files+[dict(path=str(root/'manifest.json'),sha256=_sha256_file(root/'manifest.json'))])
    receipt=dict(status='verified',account='wangly',revision=args.revision,start=start,end=datetime.now(BEIJING).isoformat(),manifest=manifest,
        manual=manual,broadcast=broadcast,distributions=descriptions,high_correlation=high,expected_lag_gaps=expected_lag_gaps,
        aggregate_missing={c:dict(all=int(market[c].isna().sum()),formal=int(formal[c].isna().sum()),formal_rate=float(formal[c].isna().mean())) for c in COLUMNS},
        native_readback=readback,workers=1,native_threads=1,compute_wall_seconds=calc_wall,cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall)
    durable_json(args.root/'acceptance.json',receipt)
    native_readback(args.root,[dict(path=str(args.root/'acceptance.json'),sha256=_sha256_file(args.root/'acceptance.json'))])
    base.emit('batch1c2_verified',rows=len(market),columns=13,high_correlation=high,seconds=receipt['wall_seconds'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ['pool','futures','root']:p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--revision',required=True);a=p.parse_args()
    if os.environ.get('USER')!='wangly' or subprocess.check_output(['git','rev-parse','HEAD'],cwd=base.REPO,text=True).strip()!=a.revision:raise ValueError('execution identity differs')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('protected trading window')
    run(a)
if __name__=='__main__':main()
