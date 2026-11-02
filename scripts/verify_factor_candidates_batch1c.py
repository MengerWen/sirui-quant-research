#!/usr/bin/env python3
"""Verify persisted 1c-1 outputs and independently recompute structural controls."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
import multiprocessing as mp
import os
import subprocess
from datetime import datetime
from bisect import bisect_left,bisect_right
from decimal import Decimal,ROUND_HALF_UP
from itertools import combinations
import json
import math
from pathlib import Path
import statistics
from types import SimpleNamespace
import numpy as np
import pandas as pd
import run_factor_candidates_batch1c as runner
from algobench.factor_candidates_batch1c import stock_features,vid
from algobench.durable_control import durable_json
from algobench.artifact_io import ObjectPublication
from verify_factor_candidates_batch1a import verify_formal_pool
from sirui_trading_window import BEIJING,seconds_until_allowed
_ORACLE_GROUPS=None
_ORACLE_ACTIVE=None
_ORACLE_DAYS=None
_ORACLE_FULL=None


def finite_positive(x):
    return float(x) if pd.notna(x) and np.isfinite(float(x)) and float(x)>0 else math.nan


def scalar_oracle(f,i,full_calendar):
    """Literal historical rows, decimal rounding and scalar arithmetic."""
    day=f.index[i];listed=str(f.listed_date.iloc[i]);previous=f.iloc[i-1] if i else None
    present=pd.notna(f.instrument_present.iloc[i]) and bool(f.instrument_present.iloc[i])
    def pos(c,j):return finite_positive(f[c].iloc[j]) if j>=0 else math.nan
    close=pos('close',i-1)
    known=f.circulation_a.iloc[:i].dropna()
    shares=finite_positive(known.iloc[-1]) if len(known) else math.nan
    scale=math.log(close*shares) if math.isfinite(close*shares) else math.nan
    reference=pos('prev_close',i)
    if not math.isfinite(reference):reference=close
    if not present:reference=math.nan
    ratio=math.nan
    if 'share_present' in f:
        versions=f.iloc[:i].loc[f.share_present.iloc[:i].astype('boolean').fillna(False).astype(bool)]
        if len(versions):
            row=versions.iloc[-1];ratio=finite_positive(row.ratio_circulation_a)/finite_positive(row.total_a)
    age=float(bisect_right(full_calendar,day)-bisect_left(full_calendar,listed)) if full_calendar[0]<=listed<=day else math.nan
    stage='第1–5交易日' if 1<=age<=5 else '第6–20交易日' if 6<=age<=20 else '第21交易日及以后' if age>=21 else '未知'
    history=math.nan
    if listed>=f.index[0]:
        history=0.
        for j in range(i):
            if f.index[j]<listed:continue
            volume=f.volume.iloc[j]
            if pd.isna(volume) or (volume>0 and not math.isfinite(pos('close',j))):history=math.nan;break
            if volume>0:history+=1
    def state(value,mapping):
        if not present or pd.isna(value):return '缺失'
        return mapping.get(value,'未知')
    band='缺失' if not present else '未知'
    upper,lower=pos('limit_up',i),pos('limit_down',i)
    if present and all(math.isfinite(x) for x in [reference,upper,lower]) and upper>lower:
        d=Decimal(str(reference));matches=[]
        for rate in [5,10,20]:
            hi=(d*(Decimal(100+rate)/100)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
            lo=(d*(Decimal(100-rate)/100)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
            if hi==Decimal(str(upper)) and lo==Decimal(str(lower)):matches.append(rate)
        band=str(matches[0])+'%' if len(matches)==1 else '其他有限制' if not matches else '未知'
    return {vid('FLOAT-SUPPLY','01'):scale,vid('FLOAT-SUPPLY','04'):ratio,
            vid('TICK-DISCRETENESS','01'):100/reference,vid('REGIME-LISTINGAGE','01'):age,
            vid('REGIME-LISTINGAGE','02'):history,vid('REGIME-LISTINGAGE','04'):stage,
            vid('REGIME-RULESET','02'):state(f.board_type.iloc[i],{'MainBoard':'主板','GEM':'创业板','KSH':'科创板'}),
            vid('REGIME-RULESET','03'):state(f.is_st.iloc[i],{0.:'普通',1.:'ST或风险警示'}),
            vid('REGIME-RULESET','06'):band}


def equal(a,b):
    if pd.isna(a) or pd.isna(b):return bool(pd.isna(a) and pd.isna(b))
    if isinstance(a,str) or isinstance(b,str):return a==b
    return bool(np.isclose(a,b,rtol=1e-6,atol=1e-8))


def assert_future_equal(original, perturbed):
    assert list(original.index)==list(perturbed.index)
    assert all(equal(original[c],perturbed[c]) for c in original.index), 'future information changed'


def json_value(x):
    return None if pd.isna(x) else x.item() if isinstance(x,np.generic) else x


def load_panel(root):
    m=json.loads((root/'manifest.json').read_text());parts=[]
    assert m['complete']
    for row in m['files']:
        f=runner.base.read_checked(row);market=Path(row['path']).name.split('-')[0]
        mapping={r['market_columns'][market]:r['variant_id'] for r in m['records']}
        assert list(f)==['date','code',*mapping]
        f=f.rename(columns=mapping);f['market']=market;parts.append(f)
    f=pd.concat(parts,ignore_index=True)
    assert not f.duplicated(['date','code']).any() and len(f)==m['rows']
    numeric=[r['variant_id'] for r in m['records'] if 'categorical' not in r]
    assert not np.isinf(f[numeric].to_numpy()).any()
    for r in m['records']:
        if 'categorical' in r:assert set(f[r['variant_id']].dropna()).issubset(r['categorical']['values'])
    return m,f


def describe(m,f):
    missing=[];distributions=[];correlations=[]
    for (market,year),g in f.groupby(['market',f.date.str[:4]],observed=True):
        for r in m['records']:
            c=r['variant_id'];v=g[c]
            count=int((v.isna()|v.eq('缺失')|v.eq('未知')).sum()) if 'categorical' in r else int(v.isna().sum())
            missing.append(dict(market=market,year=year,variant=c,missing_or_unknown=count,rows=len(v),rate=count/len(v)))
            if 'categorical' in r:
                distributions.append(dict(market=market,year=year,variant=c,
                    counts={str(k):int(n) for k,n in v.value_counts(dropna=False).items()}))
    for family in sorted({r['family_id'] for r in m['records']}):
        rs=[r for r in m['records'] if r['family_id']==family]
        for a,b in combinations(rs,2):
            x,y=a['variant_id'],b['variant_id']
            if 'categorical' in a or 'categorical' in b:
                correlations.append(dict(a=x,b=y,applicable=False,reason='名义类别不作任意整数Pearson'));continue
            g=f[[x,y]].dropna();value=g[x].corr(g[y])
            correlations.append(dict(a=x,b=y,n=len(g),r=json_value(value),applicable=True,
                above_095=bool(abs(value)>.95) if pd.notna(value) else False))
    return dict(missing=missing,categorical_distributions=distributions,correlations=correlations,
                market_broadcast='not applicable: 1c-2 not run')


def peer_values(day):
    i=_ORACLE_DAYS.index(day);out={}
    for row in _ORACLE_ACTIVE.loc[_ORACLE_ACTIVE.date.eq(day),['code','industry']].itertuples():
        value=scalar_oracle(_ORACLE_GROUPS[row.code],i,_ORACLE_FULL)
        for source,logged in [(vid('FLOAT-SUPPLY','01'),False),(vid('TICK-DISCRETENESS','01'),True)]:
            x=value[source]
            if logged:x=math.log(x) if x>0 else math.nan
            if math.isfinite(x) and pd.notna(row.industry):
                out.setdefault((source,row.industry),{})[row.code]=x
    return day,out


def audit(args,m,panel):
    global _ORACLE_GROUPS,_ORACLE_ACTIVE,_ORACLE_DAYS,_ORACLE_FULL
    raw,days,full=runner.load_inputs(args)
    grid=runner.base.lifecycle_grid(raw,days)
    active=grid.loc[grid.pool].copy()
    active=runner.base.attach_industry(active,args.reference)
    keys=set(zip(panel.date,panel.code))
    proof=json.loads(args.suspension_proof.read_text()) if args.suspension_proof else None
    selected=[];coverage={'suspension':None,'new_listing':None,'limit':None}
    if proof:
        for row in proof['rows']:
            key=(row['date'],row['rq_code'][:6])
            if row['is_suspended'] and key in keys:
                selected.append(key);coverage['suspension']={'date':key[0],'code':key[1],'proof':proof};break
    new=active.loc[active.date.eq(active.listed_date)&active.date.ge('2024-01-02')]
    for row in new.itertuples():
        key=(row.date,row.code)
        if key in keys and key not in selected:
            selected.append(key);coverage['new_listing']={'date':row.date,'code':row.code};break
    lim=active.loc[(active.close.eq(active.limit_up)|active.close.eq(active.limit_down))&active.volume.gt(0)&active.date.ge('2024-01-02')]
    for row in lim.itertuples():
        key=(row.date,row.code)
        if key in keys and key not in selected:
            selected.append(key);coverage['limit']={'date':row.date,'code':row.code};break
    candidates=panel.loc[panel.date.ge('2024-01-02'),['date','code']].sort_values(['date','code'])
    for i in np.linspace(0,len(candidates)-1,20,dtype=int):
        row=candidates.iloc[i];key=(row.date,row.code)
        if key not in selected:selected.append(key)
        if len(selected)==10:break
    assert len(selected)==10
    index=panel.set_index(['date','code']);groups={c:g.set_index('date').reindex(days) for c,g in grid.groupby('code',sort=False)}
    _ORACLE_GROUPS=groups;_ORACLE_ACTIVE=active;_ORACLE_DAYS=days;_ORACLE_FULL=full
    audit_days=sorted({day for day,code in selected})
    with ProcessPoolExecutor(max_workers=min(args.workers,len(audit_days)),mp_context=mp.get_context('fork')) as pool:
        peers=dict(pool.map(peer_values,audit_days))
    rows=[];future=[]
    for day,code in selected:
        i=days.index(day)
        g=groups[code];expected=scalar_oracle(g,i,full)
        industry=active.loc[active.date.eq(day)&active.code.eq(code),'industry'].iloc[0]
        for family,target,logged in [('FLOAT-SUPPLY','08',False),('TICK-DISCRETENESS','03',True)]:
            source=vid(family,'01');x=expected[source]
            if logged:x=math.log(x) if x>0 else math.nan
            other=[v for c,v in peers[day].get((source,industry),{}).items() if c!=code]
            expected[vid(family,target)]=x-statistics.median(other) if len(other)>=5 else math.nan
        for r in m['records']:
            c=r['variant_id'];actual=index.loc[(day,code),c];wanted=expected[c]
            if not equal(actual,wanted):raise ValueError('manual oracle mismatch: '+str((day,code,c,actual,wanted)))
            rows.append(dict(date=day,code=code,family=r['family_id'],variant=c,actual=json_value(actual),expected=json_value(wanted),passed=True))
        original=stock_features(g,full).iloc[i]
        changed=g.copy()
        changed.loc[day,['close','volume','high','low','total_turnover','num_trades']]=[99999,1e12,1e9,.01,1e16,1e8]
        perturbed=stock_features(changed,full).iloc[i]
        assert_future_equal(original,perturbed)
        future.append(dict(date=day,code=code,stock_columns=len(original),passed=True,industry_peers='unchanged same-day base values'))
    return dict(samples=selected,coverage=coverage,comparisons=rows,future_information=future,
        manual_contract_complete=all(coverage.values()),family_sample_counts={family:10 for family in sorted({r['family_id'] for r in m['records']})})


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ['root','source','reference']:p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--pilot',action='store_true');p.add_argument('--suspension-proof',type=Path)
    p.add_argument('--revision',required=True);p.add_argument('--producer-revision');p.add_argument('--workers',type=int,default=16)
    p.add_argument('--describe-only',action='store_true');a=p.parse_args()
    if os.environ.get('USER')!='wangly' or subprocess.check_output(['git','rev-parse','HEAD'],cwd=runner.REPO,text=True).strip()!=a.revision:raise ValueError('verification execution identity')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('trading window closed')
    m,f=load_panel(a.root/('pilot' if a.pilot else 'values'))
    producer=a.producer_revision or a.revision
    assert m['code_sha']==producer and m['preregister_sha256']==runner._sha256_file(runner.PRE)
    if producer!=a.revision:
        for relative in ['scripts/run_factor_candidates_batch1c.py','因子/algobench/src/algobench/factor_candidates_batch1c.py',
                         'scripts/run_factor_candidates_batch1a.py','因子/algobench/src/algobench/factor_candidates_batch1a.py']:
            expected=subprocess.check_output(['git','show',producer+':'+relative],cwd=runner.REPO)
            assert expected==(runner.REPO/relative).read_bytes(),('production source differs',relative)
    result=dict(status='described' if a.describe_only else 'verified',manifest=m,verification_sha=a.revision,statistics=describe(m,f))
    if not a.describe_only:
        result['pool']=verify_formal_pool(m,f)
        result['audit']=audit(a,m,f)
        if not result['audit']['manual_contract_complete']:result['status']='partial_acceptance'
        if m['blocked']:result['status']='partial_acceptance'
        pilot_m,pilot=load_panel(a.root/'pilot')
        subset=f.loc[f.date.str.startswith(pilot_m['pilot_month'])].reset_index(drop=True)
        pd.testing.assert_frame_equal(pilot.reset_index(drop=True),subset)
        result['pilot_full_equal']=True
    publication=ObjectPublication.for_path(a.root)
    if publication:
        verified=[]
        for row in m['files']:
            actual=publication.readback_sha256(row['path'])
            assert actual==row['sha256'],('native output readback',row['path'])
            verified.append(dict(path=row['path'],bytes=row['bytes'],sha256=actual))
        result['native_readback']=verified
    durable_json(a.root/('pilot-checks.json' if a.pilot else 'acceptance.json'),result)
    print(json.dumps({'status':result['status'],'rows':len(f),'columns':len(m['records']),'blocked':m['blocked']}))
if __name__=='__main__':main()
