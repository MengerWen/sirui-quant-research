#!/usr/bin/env python3
"""Offline acceptance of the frozen daily candidate panel and scalar audit samples."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from itertools import combinations
import json
import math
import multiprocessing as mp
import subprocess
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parent))
import run_factor_candidates_batch1a as runner
from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1a import stock_features,cross_stock_features
from algobench.artifact_io import ObjectPublication

PREFIX='VAR-'
RTOL,ATOL=1e-6,1e-8
_AUDIT_RAW=None
_AUDIT_CALENDAR=None
_AUDIT_INDICES=None
_AUDIT_INDUSTRIES=None
PEERS={
    'ACTIVITY-CAPACITY-001-03':('ACTIVITY-CAPACITY-001-01',True),
    'ACTIVITY-ATTENTION-001-03':('ACTIVITY-ATTENTION-001-01',True),
    'ACTIVITY-GRAIN-001-03':('ACTIVITY-GRAIN-001-01',True),
    'PREV-PATH-001-04':('PREV-PATH-001-01',False),
    'GAP-STATE-001-02':('GAP-STATE-001-01',False),
    'VOL-STATE-001-02':('VOL-STATE-001-01',True)}


def finite_stat(values,minimum,standard=False):
    a=np.asarray(values,dtype=float);a=a[np.isfinite(a)]
    if len(a)<minimum:return np.nan
    mean=math.fsum(a)/len(a)
    if not standard:return mean
    if np.ptp(a)==0:return 0.
    return math.sqrt(math.fsum((x-mean)**2 for x in a)/(len(a)-1))


def scalar_oracle(frame):
    """Literal date windows and numpy reductions, independent of production rolling code."""
    a={c:frame[c].to_numpy(dtype=float,na_value=np.nan) for c in
       ['volume','total_turnover','num_trades','circulation_a','close','prev_close','open','high','low','limit_up','limit_down']}
    shares=a['circulation_a'].copy();last=np.nan
    for i,x in enumerate(shares):
        if np.isfinite(x):last=x
        shares[i]=last
    def pos(x):return float(x) if np.isfinite(x) and x>0 else np.nan
    def at(c,i):return a[c][i] if 0<=i<len(frame) else np.nan
    def amount(i):return pos(at('total_turnover',i)) if at('volume',i)>0 else np.nan
    def count(i):return pos(at('num_trades',i)) if at('volume',i)>0 else np.nan
    def turn(i):return pos(at('volume',i))/pos(shares[i]) if 0<=i<len(frame) else np.nan
    def ret(i):return pos(at('close',i))/pos(at('prev_close',i))-1 if at('volume',i)>0 else np.nan
    def grain(i):return amount(i)/count(i)
    def log(x):return float(np.log(x)) if np.isfinite(x) and x>0 else np.nan
    def window(fun,start,stop,minimum,standard=False):
        return finite_stat([fun(j) for j in range(max(start,0),max(stop,0))],minimum,standard)
    def state(i,streak=False):
        if streak and at('volume',i)==0:return 0.
        lo,hi,cl=(pos(at(c,i)) for c in ['limit_down','limit_up','close'])
        if not (hi>lo and at('volume',i)>0 and np.isfinite(cl)):return np.nan
        return 1. if round(cl*100)==round(hi*100) else -1. if round(cl*100)==round(lo*100) else 0.
    @lru_cache(None)
    def value(key,i):
        if i<0:return np.nan
        family,number=key.rsplit('-',1)
        if family=='ACTIVITY-CAPACITY-001':
            if number=='01':return window(amount,i-20,i,15)
            if number=='02':return value(family+'-01',i)/(pos(at('close',i-1))*pos(shares[i-1]))
            if number=='07':return window(count,i-20,i,15)
        if family=='ACTIVITY-ATTENTION-001':
            if number=='01':return turn(i-1)/window(turn,i-21,i-1,15)
            if number=='02':return turn(i-1)
        if family=='ACTIVITY-GRAIN-001':
            if number=='01':return grain(i-1)
            if number=='04':return log(grain(i-1))-log(grain(i-2))
            if number=='05':return pos(at('volume',i-1))/count(i-1)
            if number=='06':return window(grain,i-20,i,15)
        if family=='PREV-PATH-001':
            if number=='01':return ret(i-1)
            if number in ('02','03'):
                n=3 if number=='02' else 5
                r=[ret(j) for j in range(i-n,i)]
                return float(np.prod(np.array(r)+1)-1) if all(np.isfinite(r)) else np.nan
            if number=='06':
                hi,lo=at('high',i-1),at('low',i-1)
                return (at('close',i-1)-lo)/(hi-lo) if hi>lo and at('volume',i-1)>0 else np.nan
        if family=='PREV-LIMIT-001':
            if number=='01':return state(i-1)
            if number=='02':
                s=state(i-1,True)
                if not np.isfinite(s) or s==0:return s
                n=1
                for j in range(i-2,max(i-11,-1),-1):
                    previous=state(j,True)
                    if not np.isfinite(previous):return np.nan
                    if previous!=s:return s*n
                    n+=1
                return s*n if n==10 else np.nan
        if family=='GAP-STATE-001' and number=='01':return (pos(at('open',i))/pos(at('prev_close',i))-1)*10000
        if family=='VOL-STATE-001':
            if number=='01':return window(ret,i-20,i,15,True)
            if number=='05':
                return window(lambda j:(at('high',j)-at('low',j))/pos(at('prev_close',j)) if at('volume',j)>0 else np.nan,i-20,i,15)*10000
        zspec={'ACTIVITY-CAPACITY-001-04':('ACTIVITY-CAPACITY-001-01',60,40,True),
               'ACTIVITY-ATTENTION-001-04':('ACTIVITY-ATTENTION-001-01',60,40,True),
               'ACTIVITY-GRAIN-001-02':('ACTIVITY-GRAIN-001-01',20,15,True),
               'PREV-PATH-001-05':('PREV-PATH-001-01',60,40,False),
               'GAP-STATE-001-03':('GAP-STATE-001-01',60,40,False),
               'VOL-STATE-001-03':('VOL-STATE-001-01',60,40,True)}
        if key not in zspec:raise ValueError(key)
        source,n,minimum,logged=zspec[key]
        transform=log if logged else float
        x=transform(value(source,i));h=[transform(value(source,j)) for j in range(max(0,i-n),i)]
        sd=finite_stat(h,minimum,True)
        return (x-finite_stat(h,minimum))/sd if sd>0 else np.nan
    return value


def load_panel(root):
    m=json.loads((root/'manifest.json').read_text());parts=[];market=None
    assert m['complete'] and len(m['records'])==33
    for row in m['files']:
        f=runner.read_checked(row)
        if Path(row['path']).name=='market.parquet':market=f
        else:
            exchange=Path(row['path']).name.split('-')[0]
            mapping={r['market_columns'][exchange]:r['variant_id'] for r in m['records'] if r['scope']!='market'}
            assert list(f)==['date','code',*mapping]
            f=f.rename(columns=mapping);f['market']=exchange;parts.append(f)
    stock=pd.concat(parts,ignore_index=True)
    mapping={r['shared_market_column']:r['variant_id'] for r in m['records'] if r['scope']=='market'}
    assert list(market)==['date',*mapping]
    market=market.rename(columns=mapping)
    assert not stock.duplicated(['date','code']).any() and not market.date.duplicated().any()
    assert sorted(stock.date.unique())==sorted(market.date)
    assert not np.isinf(stock.filter(like='VAR-').to_numpy()).any()
    return m,stock,market


def inspect_panel(root):
    m,f,market=load_panel(root)
    missing=[];broadcast=[];corr=[]
    for (exchange,year),g in f.groupby(['market',f.date.str[:4]],sort=True):
        for r in m['records']:
            values=market.loc[market.date.str.startswith(year),r['variant_id']] if r['scope']=='market' else g[r['variant_id']]
            missing.append(dict(market=exchange,year=year,variant=r['variant_id'],missing=int(values.isna().sum()),rows=len(values),rate=float(values.isna().mean())))
    for r in m['records']:
        if r['scope']=='market':
            c=r['variant_id'];b=f[['date','code']].merge(market[['date',c]],on='date',how='left',validate='many_to_one')
            assert b.groupby('date')[c].nunique(dropna=False).eq(1).all()
            broadcast.append(dict(variant=c,dates=len(market),stock_days=len(b),constant=True))
    for family in sorted({r['family_id'] for r in m['records']}):
        records=[r for r in m['records'] if r['family_id']==family]
        g=market if records[0]['scope']=='market' else f
        columns=[r['variant_id'] for r in records]
        matrix=g[columns].corr()
        for a,b in combinations(columns,2):
            n=int((g[a].notna() & g[b].notna()).sum());v=float(matrix.loc[a,b])
            corr.append(dict(family=family,a=a,b=b,n=n,r=v,above_095=bool(abs(v)>.95) if np.isfinite(v) else False,
                suggested_keep=a if int(g[a].notna().sum())>=int(g[b].notna().sum()) else b))
    return m,f,market,dict(rows=len(f),market_days=len(market),missing=missing,market_broadcast=broadcast,correlations=corr)


def verify_formal_pool(manifest,panel):
    path=Path('/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json')
    collection=json.loads(path.read_text());body={k:v for k,v in collection.items() if k!='content_sha256'}
    assert runner.content_hash(body)==collection['content_sha256']
    checked=[]
    for bank in collection['banks']:
        identity=ObjectPublication(**bank['object_publication']).read_json(Path(bank['root'])/'run_identity.json')
        assert runner.content_hash(identity)==bank['identity_sha256']
        for day in bank['dates']:
            if day not in manifest['stock_keys_sha256_by_market']['szse']:continue
            actual=manifest['stock_keys_sha256_by_market']['szse'][day]
            assert actual==identity['stock_keys_sha256'][day],('formal SZSE pool',day,actual,identity['stock_keys_sha256'][day])
            checked.append(day)
    counts={name:int((panel.market.eq(name)&panel.date.between('2024-01-02','2026-06-30')).sum()) for name in ['szse','sse']}
    source='research/factor-candidates/reviews/2026-11-02-batch1a-sse-pool.json'
    frozen=json.loads(subprocess.check_output(['git','show','HEAD:'+source],cwd=runner.REPO,text=True))
    sse_checked=0
    for day,row in frozen['days'].items():
        if day not in manifest['stock_keys_sha256_by_market']['sse']:continue
        assert manifest['stock_keys_sha256_by_market']['sse'][day]==row['sha256'],('formal SSE pool',day)
        sse_checked+=1
    if not manifest['pilot_month']:assert counts==dict(szse=1719612,sse=1370521),counts
    return dict(szse_formal_dates=len(checked),szse_formal_collection_sha256=collection['content_sha256'],
                base_601_day_counts=counts,sse_formal_dates=sse_checked,sse_source_manifest_sha256=frozen['source_manifest_sha256'])


def peer_audit_worker(codes):
    started=time.process_time();rows=[]
    for code in codes:
        f=_AUDIT_RAW.loc[code:code].set_index('date').reindex(_AUDIT_CALENDAR)
        oracle=scalar_oracle(f)
        for day,i in _AUDIT_INDICES.items():
            if (day,code) not in _AUDIT_INDUSTRIES:continue
            row=dict(date=day,code=code,industry=_AUDIT_INDUSTRIES[(day,code)])
            for source,logged in set(PEERS.values()):
                x=oracle(source,i);row[source]=float(np.log(x)) if logged and x>0 else np.nan if logged else x
            rows.append(row)
    return rows,time.process_time()-started


def audit_samples(args,manifest,panel,market):
    global _AUDIT_RAW,_AUDIT_CALENDAR,_AUDIT_INDICES,_AUDIT_INDUSTRIES
    raw,calendar=runner.load_inputs(args)
    raw=raw.sort_values(['code','date']);raw['previous_volume']=raw.groupby('code').volume.shift(1)
    raw['previous_close']=raw.groupby('code').close.shift(1)
    raw['previous_upper']=raw.groupby('code').limit_up.shift(1)
    raw['previous_lower']=raw.groupby('code').limit_down.shift(1)
    eligible=raw.loc[raw.date.ge('2024-01-02') & raw.listed_date.le(raw.date)].copy()
    available=pd.MultiIndex.from_frame(panel[['date','code']])
    eligible=eligible.loc[pd.MultiIndex.from_frame(eligible[['date','code']]).isin(available)]
    chosen=[]
    flags={
        'suspension':eligible.volume.eq(0),
        'previous_suspension':eligible.previous_volume.eq(0),
        'new_listing':(pd.to_datetime(eligible.date)-pd.to_datetime(eligible.listed_date)).dt.days.between(0,30),
        'upper_limit':(eligible.previous_close*100).round().eq((eligible.previous_upper*100).round()) & eligible.previous_volume.gt(0),
        'lower_limit':(eligible.previous_close*100).round().eq((eligible.previous_lower*100).round()) & eligible.previous_volume.gt(0)}
    for category,mask in flags.items():
        candidates=eligible.loc[mask].sort_values(['date','code'])
        used={(d,c) for d,c,_ in chosen}
        candidates=candidates.loc[[(d,c) not in used for d,c in candidates[['date','code']].itertuples(index=False,name=None)]]
        assert len(candidates),category
        row=candidates.iloc[0];chosen.append((row.date,row.code,category))
    for day,code in eligible[['date','code']].sample(30,random_state=20261102).itertuples(index=False,name=None):
        if (day,code) not in [(d,c) for d,c,_ in chosen]:chosen.append((day,code,'ordinary'))
        if len(chosen)==10:break
    dates=sorted({d for d,_,_ in chosen});indices={d:calendar.index(d) for d in dates}
    minimal=runner.attach_industry(eligible.loc[eligible.date.isin(dates),['date','code']],args.reference)
    industries=minimal.set_index(['date','code']).industry.to_dict()
    peers=[];oracles={};frames={};cpu_started=time.process_time()
    _AUDIT_RAW=raw.set_index('code',drop=False);_AUDIT_CALENDAR=calendar;_AUDIT_INDICES=indices;_AUDIT_INDUSTRIES=industries
    for code in {c for _,c,_ in chosen}:
        frames[code]=_AUDIT_RAW.loc[code:code].set_index('date').reindex(calendar)
        oracles[code]=scalar_oracle(frames[code])
    chunks=[list(c) for c in np.array_split(sorted(raw.code.unique()),64) if len(c)]
    peer_started=time.perf_counter();peer_cpu=0.
    with ProcessPoolExecutor(max_workers=16,mp_context=mp.get_context('fork')) as pool:
        for rows,seconds in pool.map(peer_audit_worker,chunks):peers.extend(rows);peer_cpu+=seconds
    peer_wall=time.perf_counter()-peer_started
    peers=pd.DataFrame(peers);observed=panel.set_index(['date','code']);samples=[];perturb=[]
    for day,code,category in chosen:
        oracle=oracles[code];i=indices[day];industry=industries.get((day,code))
        for r in manifest['records']:
            if r['scope']=='market':continue
            key=r['variant_id'][4:]
            if key in PEERS:
                source,logged=PEERS[key];target=oracle(source,i)
                target=float(np.log(target)) if logged and target>0 else np.nan if logged else target
                p=peers.loc[peers.date.eq(day) & peers.industry.eq(industry) & peers.code.ne(code),source].dropna()
                expected=target-float(np.median(p)) if len(p) and pd.notna(industry) else np.nan
                peer_count=len(p)
            else:expected=oracle(key,i);peer_count=None
            actual=float(observed.loc[(day,code),r['variant_id']])
            assert np.isclose(actual,expected,rtol=RTOL,atol=ATOL,equal_nan=True),(day,code,key,expected,actual)
            samples.append(dict(family=r['family_id'],variant=r['variant_id'],date=day,code=code,category=category,
                expected=expected,actual=actual,peer_count=peer_count,industry=None if pd.isna(industry) else industry))
        original=frames[code];altered=original.copy();rng=np.random.default_rng(i+int(code))
        cols=['close','high','low','volume','total_turnover','num_trades']
        altered.loc[day,cols]=rng.uniform(1,1e9,len(cols))
        pd.testing.assert_series_equal(stock_features(original).loc[day],stock_features(altered).loc[day],check_exact=True)
        perturb.append(dict(date=day,code=code,post_decision_columns=cols,base_columns=24,exact=True))
    # Market audit uses the full frozen two-market pool, not sampled stocks.
    gap=(raw.open/raw.prev_close-1)*10000
    gap=gap.where(raw.open.gt(0)&raw.prev_close.gt(0))
    pool=raw.listed_date.le(raw.date) & (raw.de_listed_date.fillna('').eq('') | raw.de_listed_date.ge(raw.date))
    medians=raw.loc[pool,['date']].assign(gap=gap.loc[pool]).groupby('date').gap.median().reindex(calendar)
    index=pd.read_parquet(args.reference/'index-000300.parquet').set_index('date').reindex(calendar)
    market_days=list(dates)
    for day in pd.Series([d for d in calendar if d>='2024-01-02']).sample(20,random_state=20261103):
        if day not in market_days:market_days.append(day)
        if len(market_days)==10:break
    assert len(market_days)==len(set(market_days))==10
    for day in sorted(market_days):
        i=calendar.index(day);history=medians.iloc[max(0,i-60):i].to_numpy();sd=finite_stat(history,40,True)
        expected=[medians.loc[day],(medians.loc[day]-finite_stat(history,40))/sd if sd>0 else np.nan,
                  (index.loc[day,'open']/index.iloc[i-1]['close']-1)*10000 if i else np.nan]
        for suffix,x in zip(['01','02','04'],expected):
            c='VAR-MARKET-GAP-001-'+suffix;y=float(market.set_index('date').loc[day,c])
            assert np.isclose(x,y,rtol=RTOL,atol=ATOL,equal_nan=True),(c,day,x,y)
            samples.append(dict(family='FAM-MARKET-GAP-001',variant=c,date=day,unit='market_date',expected=x,actual=y,pool_size=int((pool&raw.date.eq(day)).sum())))
    causal=runner.attach_industry(panel.loc[panel.date.isin(dates)].copy(),args.reference)
    changed=causal.copy()
    for day,code,_ in chosen:
        altered=frames[code].copy();cols=['close','high','low','volume','total_turnover','num_trades']
        altered.loc[day,cols]=np.random.default_rng(indices[day]+int(code)).uniform(1,1e9,len(cols))
        base=stock_features(altered).loc[day];mask=changed.date.eq(day)&changed.code.eq(code)
        changed.loc[mask,list(base.index)]=base.to_numpy()
    left,lmarket=cross_stock_features(causal,index.reset_index())
    right,rmarket=cross_stock_features(changed,index.reset_index())
    pd.testing.assert_frame_equal(left,right,check_exact=True);pd.testing.assert_frame_equal(lmarket,rmarket,check_exact=True)
    input_samples=[]
    for day,code,category in chosen:
        i=indices[day];cols=['open','prev_close','close','high','low','volume','total_turnover','num_trades','circulation_a','limit_up','limit_down']
        bars=frames[code].iloc[max(0,i-2):i+1][cols].reset_index().to_dict('records')
        input_samples.append(dict(date=day,code=code,category=category,last_three_bars=bars))
    positive_open_without_trades=raw.loc[raw.volume.eq(0)&raw.open.gt(0)]
    availability=dict(status='unverified',reason='Positive L1 daily open exists on zero-volume days. Without a first-opening-event timestamp or pre-decision suspension state, this source cannot distinguish carried prices and openings after 09:35 from genuine openings before the decision. Network receipt and live computation latency are outside this research check.',
        zero_volume_positive_open_stock_days=len(positive_open_without_trades),
        cutoff_examples=positive_open_without_trades.loc[positive_open_without_trades.date.eq('2026-10-30'),['date','code','open','prev_close','volume']].to_dict('records'),
        blocked_variants=['VAR-GAP-STATE-001-01','VAR-GAP-STATE-001-02','VAR-GAP-STATE-001-03','VAR-MARKET-GAP-001-01','VAR-MARKET-GAP-001-02'])
    return dict(samples=samples,selection=chosen,input_samples=input_samples,scalar_tolerance=dict(rtol=RTOL,atol=ATOL),future_perturbations=perturb,
        stock_open_availability=availability,
        future_cross_section=dict(stock_days=len(causal),dates=len(dates),stock_columns=30,market_columns=3,exact=True),
        audit_cpu_seconds=time.process_time()-cpu_started+peer_cpu,peer_cpu_seconds=peer_cpu,peer_wall_seconds=peer_wall,peer_workers=16)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);p.add_argument('--reference',type=Path,required=True)
    p.add_argument('--pilot',action='store_true');args=p.parse_args();started=time.perf_counter()
    runner.pa.set_cpu_count(1);runner.pa.set_io_thread_count(1)
    root=args.root/('pilot' if args.pilot else 'values')
    m,f,market,result=inspect_panel(root)
    result.update(stage='pilot' if args.pilot else 'full',code_sha=m['code_sha'],output_manifest_sha256=runner._sha256_file(root/'manifest.json'),
        preregister_sha256=m['preregister_sha256'],cutoff=m['cutoff'],at=datetime.now(timezone.utc).isoformat())
    result['formal_pool']=verify_formal_pool(m,f)
    if not args.pilot:
        result['audit']=audit_samples(args,m,f,market)
        availability=result['audit']['stock_open_availability']
        blocked=availability['blocked_variants']
        m['acceptance']=dict(status='partial',blocked_variants=blocked,
            accepted_variants=[r['variant_id'] for r in m['records'] if r['variant_id'] not in blocked],
            receipt=str(args.root/'acceptance.json'))
        durable_json(root/'manifest.json',m)
        result['output_manifest_sha256']=runner._sha256_file(root/'manifest.json')
        result['blocked_variants']=blocked
    result['verification_code_sha']=subprocess.check_output(['git','rev-parse','HEAD'],cwd=runner.REPO,text=True).strip()
    result['wall_seconds']=time.perf_counter()-started
    result['numerical_checks_passed']=True
    result['passed']=not result.get('blocked_variants')
    # JSON null denotes unavailable values; numeric payloads remain in Parquet.
    cleaned=json.loads(json.dumps(result,default=str).replace('NaN','null'))
    durable_json(args.root/('pilot-acceptance.json' if args.pilot else 'acceptance.json'),cleaned)
    runner.emit('verified',stage_name=result['stage'],passed=result['passed'],blocked_variants=result.get('blocked_variants',[]),rows=len(f),market_days=len(market),high_corr=[r for r in result['correlations'] if r['above_095']],wall_seconds=result['wall_seconds'])


if __name__=='__main__':main()
