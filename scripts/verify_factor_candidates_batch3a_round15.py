"""Scalar prefixes, future checks and scope-aware correlations for batch 3a."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
import json
import math
import multiprocessing as mp
from pathlib import Path
import statistics
import time

import numpy as np
import pandas as pd

import run_factor_candidates_batch1a as base
import run_factor_candidates_batch2 as batch2
import verify_factor_candidates_batch2 as common
import factor_candidates_batch3a_round15 as production

_STOCK = _MARKET = _INDUSTRY = None
_SCOPES = None
_HISTORY = _DAY_FRAMES = _HISTORY_CALENDAR = _PREFIX_GROUPS = None


def valid(value):
    return common.finite(value)


def ratio(a,b):
    return float(a/b) if valid(a) and valid(b) and b>0 else math.nan


def median(values,minimum):
    values=[float(v) for v in values if valid(v)]
    return statistics.median(values) if len(values)>=minimum else math.nan


def linear_quantile(previous,q):
    position=(len(previous)-1)*q
    a=int(math.floor(position));b=int(math.ceil(position))
    return previous[a]+(previous[b]-previous[a])*(position-a)


def stock_scalar(frame,day,column,calendar):
    f=frame.set_index('date').reindex(calendar)
    i=calendar.index(day)
    family=column.rsplit('-',1)[0].removeprefix('VAR-')
    n=int(column[-2:])
    def at(name,j):
        return float(f[name].iloc[j]) if 0<=j<len(f) and valid(f[name].iloc[j]) else math.nan
    def main(j):
        if family=='AUCTION-IMBALANCE-001':
            u,m=at('U',j),at('M',j)
            return ratio(u,m+abs(u))
        if family=='AUCTION-INSTABILITY-001':
            history=[at('variation',k) for k in range(j)]
            history=[v for v in history if valid(v)][-20:]
            return ratio(at('wiggle',j),median(history,20))
        if family=='AUCTION-REVISION-001':return at('revision',j)
        if family=='CLOSEAUC-RESID-002':return ratio(at('close_U',j-1),at('close_auction_volume',j-1))
        raise ValueError('unknown stock family '+family)
    if n==1:return main(i)
    if (family,n) in {('AUCTION-IMBALANCE-001',6),('AUCTION-INSTABILITY-001',3),
                      ('AUCTION-REVISION-001',3),('CLOSEAUC-RESID-002',5)}:
        return common.scalar_z(main(i),[main(j) for j in range(max(0,i-60),i)])
    if family=='AUCTION-IMBALANCE-001':
        if n==2:
            amounts=[at('total_turnover',j) for j in range(max(0,i-20),i) if at('volume',j)>0]
            amounts=[v for v in amounts if valid(v)]
            adv=math.fsum(amounts)/len(amounts) if len(amounts)>=15 else math.nan
            return ratio(at('U',i)*at('reference',i),adv)
        if n==3:
            shares=[at('circulation_a',j) for j in range(i) if at('circulation_a',j)>0]
            return ratio(at('U',i),shares[-1] if shares else math.nan)
        if n==4:return ratio(at('U',i),at('depth_qty',i))
        if n==7:return ratio(at('U',i),at('auction_volume',i))
    if family=='AUCTION-INSTABILITY-001':return at({4:'flips',5:'tail_std'}[n],i)
    if family=='AUCTION-REVISION-001':return at({4:'efficiency',5:'tail_revision'}[n],i)
    if family=='CLOSEAUC-RESID-002':
        if n==2:
            values=[at('total_turnover',j) for j in range(max(0,i-20),i) if at('volume',j)>0]
            values=[v for v in values if valid(v)]
            adv=math.fsum(values)/len(values) if len(values)>=15 else math.nan
            return ratio(at('close_U',i-1)*at('close',i-1),adv)
        if n==3:
            shares=[at('circulation_a',j) for j in range(i) if at('circulation_a',j)>0]
            return ratio(at('close_U',i-1),shares[-1] if shares else math.nan)
        if n==6:
            price=at('close',i-1)
            limits=[at('limit_up',i-1),at('limit_down',i-1)]
            hit=valid(price) and any(valid(v) and round(price*100)==round(v*100) for v in limits)
            return main(i) if hit else math.nan
    raise ValueError('relative column requires its peer prefix: '+column)


def stock_prefix(column,sample,groups,joined,calendar):
    family=column.rsplit('-',1)[0].removeprefix('VAR-')
    n=int(column[-2:])
    relative=n==({'AUCTION-IMBALANCE-001':5,'AUCTION-INSTABILITY-001':2,
                 'AUCTION-REVISION-001':2,'CLOSEAUC-RESID-002':4}[family])
    code,day=sample['code'],sample['date']
    if not relative:return stock_scalar(groups[code],day,column,calendar)
    parent=production.vid(family,1)
    current=stock_scalar(groups[code],day,parent,calendar)
    industry=joined.loc[joined.date.eq(day)&joined.code.eq(code),'industry'].iloc[0]
    if pd.isna(industry) or not valid(current):return math.nan
    peers=joined.loc[joined.date.eq(day)&joined.industry.eq(industry)&joined.code.ne(code),'code']
    values=[stock_scalar(groups[c],day,parent,calendar) for c in peers]
    return current-median(values,5)


def scalar_aggregate(frame,bounds):
    active=frame.loc[frame.is_suspended.notna()&~frame.is_suspended.fillna(True).astype(bool)]
    out={}
    for side,n in [('lower',1),('upper',7)]:
        field='limit_down' if side=='lower' else 'limit_up'
        count=sum(valid(v) and v>0 for v in active[field])
        pairs=list(zip(bounds[side]['blocked'],bounds[side]['valid']))
        out[production.vid('BREADTH-CONSTRAINT-001',n)]=(
            math.fsum(a/b for a,b in pairs)/20 if count and len(pairs)==20 and all(b/count>=.9 for _,b in pairs) else math.nan)
    def aggregate(field,population,kind='mean'):
        values=[float(v) for v in population[field] if valid(v)]
        if not len(population) or len(values)/len(population)<.9:return math.nan
        return statistics.median(values) if kind=='median' else math.fsum(values)/len(values)
    for n,field,limit in [(3,'upper_touch','limit_up'),(4,'lower_touch','limit_down'),
                           (8,'upper_unlocked','limit_up'),(9,'lower_unlocked','limit_down')]:
        population=active.loc[active[limit].gt(0)&np.isfinite(active[limit])]
        out[production.vid('BREADTH-CONSTRAINT-001',n)]=aggregate(field,population)
    a,b=(out[production.vid('BREADTH-CONSTRAINT-001',n)] for n in [3,4])
    out[production.vid('BREADTH-CONSTRAINT-001',5)]=a-b
    out[production.vid('BREADTH-CONSTRAINT-001',6)]=a+b
    locked=(active.upper_touch.eq(1)&active.upper_unlocked.eq(0))|(active.lower_touch.eq(1)&active.lower_unlocked.eq(0))
    active=active.loc[~locked].copy()
    for n,field,direction in [(1,'depth','low'),(3,'spread','high')]:
        population=active.loc[active[field+'_threshold'].notna()].copy()
        values=[]
        for r in population.to_dict('records'):
            v,t=r[field],r[field+'_threshold']
            values.append(float(v<t if direction=='low' else v>t) if valid(v) and v>0 else math.nan)
        population['scalar']=values
        out[production.vid('LIQUIDITY-COMMON-001',n)]=aggregate('scalar',population)
    for n,field in [(4,'spread'),(5,'depth')]:
        population=active.loc[active[field+'_median'].gt(0)].copy()
        population['scalar']=[math.log(v/b) if valid(v) and v>0 else math.nan for v,b in
                              zip(population[field],population[field+'_median'])]
        out[production.vid('LIQUIDITY-COMMON-001',n)]=aggregate('scalar',population,'median')
    active['composite']=[(a-b)/2 if valid(a) and valid(b) else math.nan for a,b in zip(active.spread_z,active.depth_z)]
    market=aggregate('composite',active,'median')
    industry={name:aggregate('composite',group,'median')-market for name,group in active.loc[active.industry.notna()].groupby('industry')}
    return out,industry


def scalar_market_prefix(job):
    day,bounds=job
    cpu,wall=time.process_time(),time.perf_counter()
    f=_DAY_FRAMES[day].copy()
    i=_HISTORY_CALENDAR.index(day)
    derived={name:[] for name in ['spread_median','depth_median','spread_threshold','depth_threshold','spread_z','depth_z']}
    for code in f.code:
        for name,q in [('spread',.9),('depth',.1)]:
            array=_HISTORY[code][name]
            previous=sorted(float(v) for v in array[max(0,i-20):i] if valid(v) and v>0)
            derived[name+'_median'].append(statistics.median(previous) if len(previous)>=15 else math.nan)
            if len(previous)>=15:
                quantile=linear_quantile(previous,q)
            else:quantile=math.nan
            derived[name+'_threshold'].append(quantile)
            current=math.log(array[i]) if valid(array[i]) and array[i]>0 else math.nan
            history=[math.log(v) if valid(v) and v>0 else math.nan for v in array[max(0,i-60):i]]
            derived[name+'_z'].append(common.scalar_z(current,history))
    for name,values in derived.items():f[name]=values
    independent=scalar_aggregate(f,bounds)
    perturbed=_DAY_FRAMES[day].copy()
    changed_values={name:[] for name in derived}
    for code in perturbed.code:
        h=_PREFIX_GROUPS[code].copy()
        h.loc[h.date.gt(day),h.select_dtypes('number').columns]=987654321.
        h.loc[h.date.ge(day),['close','volume','total_turnover','circulation_a']]=987654321.
        row=production.stock_history(h,_HISTORY_CALENDAR).set_index('date').loc[day]
        for name in changed_values:changed_values[name].append(row[name])
    for name,values in changed_values.items():perturbed[name]=values
    future_market,future_industry=production.market_day(perturbed,bounds)
    future_industry={r['industry']:r[production.vid('LIQCOMMON-INDUSTRY-002',1)] for r in future_industry}
    return day,dict(independent=independent,future_market=future_market,future_industry=future_industry,
                    rows=len(f),cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall)


def industry_samples(table,column):
    ordered=table.sort_values(['date','industry'],kind='stable')
    finite=ordered.loc[ordered[column].notna()]
    first=(finite if not finite.empty else ordered).iloc[[0]]
    dates=sorted(ordered.date.unique())
    holiday=next(d for a,d in zip(dates,dates[1:]) if (pd.Timestamp(d)-pd.Timestamp(a)).days>3)
    after=ordered.loc[ordered.date.eq(holiday)]
    known=after.loc[after[column].notna()]
    after=(known if not known.empty else after).iloc[[0]]
    spread=ordered.iloc[np.linspace(0,len(ordered)-1,12,dtype=int)]
    return pd.concat([first,after,spread,ordered]).drop_duplicates(['date','industry']).iloc[:10]


def pair_job(pair):
    a,b=pair
    scope='market' if _SCOPES[a]==_SCOPES[b]=='market' else 'industry' if _SCOPES[a]==_SCOPES[b]=='industry' else 'stock'
    table={'stock':_STOCK,'market':_MARKET,'industry':_INDUSTRY}[scope]
    values=table[[a,b]].dropna()
    with np.errstate(invalid='ignore',divide='ignore'):
        r=values[a].corr(values[b])
    return dict(left=a,right=b,n=len(values),r=float(r) if np.isfinite(r) else None,
                above_095=bool(abs(r)>.95) if np.isfinite(r) else False,denominator=scope)


def gap_reference():
    signed=json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1a-gap-acceptance.json').read_text())
    stock,market=[],[]
    for name,root in [('r02',Path(signed['server_root'])),('r01',Path(signed['server_root']).with_name('fc-batch1a-20261102-r01'))]:
        path=root/'values/manifest.json'
        if base._sha256_file(path)!=signed['identities'][name+'_manifest_sha256']:
            raise ValueError('signed GAP reference manifest differs')
        manifest=json.loads(path.read_text())
        wanted=[r for r in manifest['records'] if 'GAP-STATE' in r['variant_id'] or 'MARKET-GAP' in r['variant_id']]
        for row in manifest['files']:
            f=base.read_checked(row)
            shared=Path(row['path']).name.startswith('market')
            m=Path(row['path']).name.split('-')[0]
            mapping={r['shared_market_column'] if shared else r['market_columns'][m]:r['variant_id']
                     for r in wanted if (r['scope']=='market')==shared}
            mapping={a:b for a,b in mapping.items() if a in f and (name=='r02' or b=='VAR-MARKET-GAP-001-04')}
            if mapping:
                (market if shared else stock).append(f[['date']+([] if shared else ['code'])+list(mapping)].rename(columns=mapping))
    s=pd.concat(stock,ignore_index=True)
    first=[f for f in market if 'VAR-MARKET-GAP-001-04' not in f]
    last=[f for f in market if 'VAR-MARKET-GAP-001-04' in f]
    m=pd.concat(first,ignore_index=True).merge(pd.concat(last,ignore_index=True),on='date',validate='one_to_one')
    return s,m


def correlations(pre,stock,market,industry):
    global _STOCK,_MARKET,_INDUSTRY,_SCOPES
    records=pre['records']
    columns=[r['variant_id'] for r in records]
    sc=[r['variant_id'] for r in records if r['scope']=='stock']
    mc=[r['variant_id'] for r in records if r['scope']=='market']
    ic=[r['variant_id'] for r in records if r['scope']=='industry']
    _SCOPES={r['variant_id']:r['scope'] for r in records}
    _MARKET=market[['date',*mc]].copy()
    _INDUSTRY=industry[['date','industry',*ic]].copy()
    _STOCK=stock[['date','code','industry',*sc]].merge(_MARKET,on='date',validate='many_to_one').merge(_INDUSTRY,on=['date','industry'],how='left',validate='many_to_one')
    s,m=gap_reference()
    gapstock=[c for c in s if c.startswith('VAR-')]
    gapmarket=[c for c in m if c.startswith('VAR-')]
    _STOCK=_STOCK.merge(s,on=['date','code'],how='left',validate='one_to_one').merge(m,on='date',how='left',validate='many_to_one')
    _MARKET=_MARKET.merge(m,on='date',how='left',validate='one_to_one')
    _SCOPES.update({c:'stock' for c in gapstock})
    _SCOPES.update({c:'market' for c in gapmarket})
    auctions=[c for c in sc if c.startswith('VAR-AUCTION-')]
    pairs=list(combinations(columns,2))+[(a,b) for a in auctions for b in gapstock+gapmarket]
    with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
        result=list(executor.map(pair_job,pairs,chunksize=1,buffersize=30))
    _STOCK=_MARKET=_INDUSTRY=None
    return result


def verify(args,pre,stock,market,industry,joined,calendar,pool,receipts,*,gate=False):
    global _HISTORY,_DAY_FRAMES,_HISTORY_CALENDAR,_PREFIX_GROUPS
    full_market,full_industry=market,industry
    formal=stock.loc[stock.date.ge('2024-01-02')].copy()
    market=market.loc[market.date.ge('2024-01-02')].copy()
    industry=industry.loc[industry.date.ge('2024-01-02')].copy()
    formal_pool=pool.loc[pool.date.ge('2024-01-02')]
    expected_rows=pre['research_scope']['expected_rows']
    expected_days=pre['research_scope']['expected_days']
    if len(formal)!=expected_rows or formal.date.nunique()!=expected_days:
        raise ValueError('formal 39-column panel pool differs')
    groups={c:g for c,g in joined.groupby('code',sort=False)}
    actual=formal.set_index(['date','code'])
    samples=common.stock_samples(formal_pool)
    checks,future,failed=[],[],set()
    future_stock={}
    for record in pre['records']:
        if record['scope']!='stock':continue
        c=record['variant_id']
        for sample in samples:
            expected=stock_prefix(c,sample,groups,joined,calendar)
            value=actual.loc[(sample['date'],sample['code']),c]
            passed=common.equal(value,expected)
            checks.append(dict(variant=c,**sample,actual=value,expected=expected,passed=passed))
            if not passed:failed.add(c)
            frame=groups[sample['code']].copy()
            later=frame.date.gt(sample['date'])
            names=frame.select_dtypes('number').columns
            frame.loc[later,names]=987654321.
            outcome=frame.date.ge(sample['date'])
            frame.loc[outcome,['close','volume','total_turnover','circulation_a']]=987654321.
            n=int(c[-2:])
            relative=n=={'AUCTION-IMBALANCE-001':5,'AUCTION-INSTABILITY-001':2,'AUCTION-REVISION-001':2,'CLOSEAUC-RESID-002':4}[c.rsplit('-',1)[0].removeprefix('VAR-')]
            key=sample['date'],sample['code']
            if key not in future_stock:
                future_stock[key]=production.stock_history(frame,calendar).set_index('date').loc[sample['date']]
            if relative:
                family=c.rsplit('-',1)[0].removeprefix('VAR-')
                parent=production.vid(family,1)
                peers=formal.loc[formal.date.eq(sample['date'])].copy()
                peers.loc[peers.code.eq(sample['code']),parent]=future_stock[key][parent]
                changed=production.cross_stock(peers).loc[lambda x:x.code.eq(sample['code']),c].iloc[0]
            else:changed=future_stock[key][c]
            unchanged=common.equal(value,changed)
            future.append(dict(variant=c,**sample,passed=unchanged,raw_page_suffix_check=True))
            if not unchanged:failed.add(c)
    bounds={day:value for r in receipts for day,value in r['bounds'].items()}
    zero=dict(lower=dict(valid=[0]*20,blocked=[0]*20),upper=dict(valid=[0]*20,blocked=[0]*20))
    current=full_market.set_index('date').reindex(calendar)
    _HISTORY={c:{name:g.set_index('date')[name].reindex(calendar).to_numpy(float) for name in ['spread','depth']}
              for c,g in groups.items()}
    _DAY_FRAMES={day:g for day,g in joined.groupby('date',sort=False)}
    _HISTORY_CALENDAR=calendar
    _PREFIX_GROUPS=groups
    requested=set()
    for record in pre['records']:
        c=record['variant_id']
        if record['scope']=='market':
            dates=market.date.tolist()
            requested.update(common.choose_dates(market[c].tolist(),dates))
        elif record['scope']=='industry':
            requested.update(industry_samples(industry,c).date)
    shared_wave_started=time.perf_counter()
    with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
        shared_cache=dict(executor.map(scalar_market_prefix,[(d,bounds.get(d,zero)) for d in sorted(requested)],chunksize=1,buffersize=30))
    shared_wave_seconds=time.perf_counter()-shared_wave_started
    _HISTORY=_DAY_FRAMES=_PREFIX_GROUPS=None
    def shared(day):
        if day not in shared_cache:
            raise ValueError('shared prefix date was not independently evaluated')
        return shared_cache[day]['independent']
    for record in pre['records']:
        c=record['variant_id']
        if record['scope']=='stock':continue
        if record['scope']=='market':
            days=common.choose_dates(market[c].tolist(),market.date.tolist())
            for day in days:
                family=c.rsplit('-',1)[0].removeprefix('VAR-')
                if int(c[-2:])==2:
                    parent=production.vid(family,1)
                    index=list(current.index).index(day)
                    value0=shared(day)[0][parent]
                    expected=common.scalar_z(value0,current[parent].iloc[max(0,index-60):index].tolist())
                else:expected=shared(day)[0][c]
                value=current.loc[day,c]
                passed=common.equal(value,expected)
                checks.append(dict(variant=c,date=day,actual=value,expected=expected,passed=passed))
                if not passed:failed.add(c)
                parent=production.vid(family,1)
                changed=full_market.copy()
                changed.loc[changed.date.gt(day),changed.select_dtypes('number').columns]=987654321.
                changed.loc[changed.date.eq(day),parent]=shared_cache[day]['future_market'][parent]
                altered=(production.shared_history(changed,full_industry,calendar)[0].set_index('date').loc[day,c]
                         if int(c[-2:])==2 else shared_cache[day]['future_market'][c])
                unchanged=common.equal(value,altered)
                future.append(dict(variant=c,date=day,passed=unchanged,raw_page_suffix_check=True))
                if not unchanged:failed.add(c)
        else:
            picks=industry_samples(industry,c)
            for row in picks.itertuples():
                day,name=row.date,row.industry
                base_value=shared(day)[1].get(name,math.nan)
                parent=production.vid('LIQCOMMON-INDUSTRY-002',1)
                if c.endswith('-02'):
                    h=full_industry.loc[full_industry.industry.eq(name)].set_index('date').reindex(calendar)
                    i=calendar.index(day)
                    expected=common.scalar_z(base_value,h[parent].iloc[max(0,i-60):i].tolist())
                else:expected=base_value
                value=industry.loc[industry.date.eq(day)&industry.industry.eq(name),c].iloc[0]
                passed=common.equal(value,expected)
                checks.append(dict(variant=c,date=day,industry=name,actual=value,expected=expected,passed=passed))
                if not passed:failed.add(c)
                changed=full_industry.copy()
                changed.loc[changed.date.gt(day),changed.select_dtypes('number').columns]=987654321.
                changed.loc[changed.date.eq(day)&changed.industry.eq(name),parent]=shared_cache[day]['future_industry'].get(name,math.nan)
                altered=production.shared_history(full_market,changed,calendar)[1]
                result=altered.loc[altered.date.eq(day)&altered.industry.eq(name),c].iloc[0]
                unchanged=common.equal(value,result)
                future.append(dict(variant=c,date=day,industry=name,passed=unchanged,raw_page_suffix_check=True))
                if not unchanged:failed.add(c)
    missing=[]
    for record in pre['records']:
        c,scope=record['variant_id'],record['scope']
        table={'stock':formal,'market':market,'industry':industry}[scope]
        for year,g in table.groupby(table.date.str[:4],sort=True):
            for name in ['sse','szse']:
                part=g.loc[g.market.eq(name)] if scope=='stock' else g
                missing.append(dict(variant=c,market=name,year=year,rows=len(part),missing=int(part[c].isna().sum()),
                                    rate=float(part[c].isna().mean()),denominator=scope))
        if not gate and not table[c].notna().any():failed.add(c)
    corr_started=time.perf_counter()
    pairs=correlations(pre,formal,market,industry)
    correlation_seconds=time.perf_counter()-corr_started
    records={r['variant_id']:r for r in pre['records']}
    counts={c:sum(r['variant']==c for r in checks) for c in records}
    if any(n!=10 for n in counts.values()):raise ValueError('each column requires ten independent prefixes')
    close=joined.loc[joined.date.ge('2024-01-02')&joined.date.lt(calendar[-1])]
    reasons=close.close_reason.fillna('no_qualified_source').value_counts(dropna=False).to_dict()
    qualified=int(close.close_reason.eq('qualified').sum())
    return common.clean(dict(status='gate_preview_checked' if gate and not failed else 'verified' if not failed else 'column_failures',
        accepted=[] if gate else [c for c in records if c not in failed],failed=sorted(failed),manual=checks,future=future,
        prefix_counts=counts,missing=missing,correlations=pairs,high_correlation=[r for r in pairs if r['above_095']],
        shared_prefix_telemetry=[dict(date=d,rows=r['rows'],cpu_seconds=r['cpu_seconds'],wall_seconds=r['wall_seconds']) for d,r in shared_cache.items()],
        shared_prefix_wave_seconds=shared_wave_seconds,correlation_wall_seconds=correlation_seconds,
        opening_comparisons=sum(r['opening_comparisons'] for r in receipts),opening_mismatches=0,
        close_last_frame=dict(rows=len(close),qualified=qualified,qualified_fraction=qualified/len(close) if len(close) else None,reasons=reasons),
        market_same_value=not market.date.duplicated().any(),industry_same_value=not industry.duplicated(['date','industry']).any(),
        oracle='scalar arithmetic, sums, medians, independent sample stdev and scope counts on accepted daily primitives; source-page reductions separately compare raw suffixes',
        scope=dict(formal_rows=len(formal),formal_days=expected_days,columns=39),gate_preview=gate))
