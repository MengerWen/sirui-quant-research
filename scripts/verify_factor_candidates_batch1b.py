"""Independent literal prefixes and accepted-panel comparisons for batch 1b."""
from __future__ import annotations

from functools import lru_cache
from itertools import combinations
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
import statistics
import multiprocessing as mp

import numpy as np
import pandas as pd
_CORR_CONTEXT=None


def clean(value):
    if isinstance(value,dict):return {str(k):clean(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [clean(v) for v in value]
    if isinstance(value,(np.integer,np.bool_)):return value.item()
    if isinstance(value,(float,np.floating)):return float(value) if finite(value) else None
    return value


def equal(a,b):
    if pd.isna(a) or pd.isna(b):return bool(pd.isna(a) and pd.isna(b))
    return bool(np.isclose(a,b,rtol=1e-6,atol=1e-8))


def scalar_z(current,history,minimum=40):
    values=[float(v) for v in history if finite(v)]
    if not finite(current) or len(values)<minimum or len(values)<2:return math.nan
    average=math.fsum(values)/len(values)
    deviation=math.sqrt(math.fsum((v-average)**2 for v in values)/(len(values)-1))
    return (current-average)/deviation if deviation>0 else math.nan


def linear_quantile(values,q):
    position=(len(values)-1)*q;lower=math.floor(position);upper=math.ceil(position)
    return values[lower]+(values[upper]-values[lower])*(position-lower)


class Oracle:
    def __init__(self, frame, days, columns):
        self.days=days;self.index={d:i for i,d in enumerate(days)};self.raw={};self.members={d:[] for d in days}
        for code,g in frame.groupby('code',sort=True):
            pairs=np.full((len(days),3),np.nan);industries={};present=set()
            for row in g[['date','industry','pool','is_suspended',*columns]].itertuples(index=False,name=None):
                day,industry,pool,suspended,*values=row;i=self.index[day]
                present.add(i);industries[i]=industry;self.members[day].append(code)
                if pool and not suspended:
                    for k in range(3):
                        buy,sell=values[k*2:k*2+2]
                        if finite(buy) and finite(sell):pairs[i,k]=(buy+sell)/2 if k==1 else buy-sell
            self.raw[code]=dict(pairs=pairs,industry=industries,present=present)

    @lru_cache(None)
    def mean5(self,code,i):
        if i<5:return math.nan
        values=self.raw[code]['pairs'][i-5:i,0]
        return math.fsum(values)/5 if all(map(finite,values)) else math.nan

    def streak(self,code,i):
        if not i:return math.nan
        x=self.raw[code]['pairs'][:,0];last=x[i-1]
        if not finite(last):return math.nan
        if last==0:return 0.
        sign=1 if last>0 else -1;count=0
        for j in range(i-1,max(-1,i-6),-1):
            if not finite(x[j]) or x[j]==0 or (1 if x[j]>0 else -1)!=sign:
                return sign*count
            count+=1
        return math.nan if i<5 else sign*count

    @lru_cache(None)
    def groups(self,i):
        result={}
        for code in self.members[self.days[i]]:
            industry=self.raw[code]['industry'].get(i)
            if pd.notna(industry):result.setdefault(industry,[]).append(code)
        return result

    @lru_cache(None)
    def industry_main(self,code,i):
        industry=self.raw[code]['industry'].get(i)
        if pd.isna(industry):return math.nan
        peers=[float(self.raw[c]['pairs'][i,0]) for c in self.groups(i).get(industry,[]) if c!=code]
        outside=[float(self.raw[c]['pairs'][i,0]) for k,codes in self.groups(i).items() if k!=industry for c in codes]
        peers=[v for v in peers if finite(v)];outside=[v for v in outside if finite(v)]
        return math.fsum(peers)/len(peers)-math.fsum(outside)/len(outside) if len(peers)>=5 and outside else math.nan

    @lru_cache(None)
    def common(self,i):
        x=[float(self.raw[c]['pairs'][i,0]) for c in self.members[self.days[i]]]
        y=[float(self.raw[c]['pairs'][i,2]) for c in self.members[self.days[i]]]
        x=[v for v in x if finite(v)];y=[v for v in y if finite(v)]
        total=math.fsum(abs(v) for v in x)
        return dict(flow=mean(x),taker=mean(y),breadth=mean([1. if v>0 else -1. if v<0 else 0. for v in x]),
                    sync=len(x)*math.fsum((abs(v)/total)**2 for v in x) if x and total else math.nan)

    @lru_cache(None)
    def withdrawal(self,i,number):
        results=[]
        for code in self.members[self.days[i]]:
            values=self.raw[code]['pairs'][:,1];current=values[i]
            if not finite(current):continue
            previous=[float(v) for v in values[:i] if finite(v)]
            if number==1:
                if len(previous)>=10:results.append(float(current>linear_quantile(sorted(previous[-20:]),.9)))
            else:
                z=scalar_z(current,previous[-60:])
                if finite(z):results.append(z)
        return mean(results)

    def value(self,column,day,code=None):
        i=self.index[day];number=int(column[-2:])
        if 'CROWD-COMMONFLOW' in column:
            key={1:'flow',2:'taker',3:'breadth',4:'flow',6:'taker',8:'breadth'}[number]
            current=self.common(i)[key]
            return current if number<=3 else scalar_z(current,[self.common(j)[key] for j in range(max(0,i-60),i)])
        if 'CROWD-SYNC' in column:
            current=self.common(i)['sync']
            return current if number==2 else scalar_z(current,[self.common(j)['sync'] for j in range(max(0,i-60),i)])
        if 'CROWD-WITHDRAWAL' in column:return self.withdrawal(i,number)
        if 'INDUSTRY-ALGOFLOW' in column:
            current=self.industry_main(code,i)
            return current if number==1 else scalar_z(current,[self.industry_main(code,j) for j in range(max(0,i-60),i)])
        if number==2:return self.streak(code,i)
        current=self.mean5(code,i)
        if number==1:return current
        if number==5:return scalar_z(current,[self.mean5(code,j) for j in range(max(0,i-60),i)])
        industry=self.raw[code]['industry'].get(i)
        if not finite(current) or pd.isna(industry):return math.nan
        peers=[self.mean5(c,i) for c in self.groups(i).get(industry,[]) if c!=code]
        peers=[v for v in peers if finite(v)]
        return current-statistics.median(peers) if peers else math.nan


def finite(value):
    return pd.notna(value) and math.isfinite(float(value))


def mean(values):
    return math.fsum(values)/len(values) if len(values) else math.nan


def audit_dates(days):
    indices=[0,5,10,40,45,60]
    holiday=next((i for i in range(1,len(days)) if (pd.Timestamp(days[i])-pd.Timestamp(days[i-1])).days>3),len(days)//3)
    indices += [holiday,len(days)//2,4*len(days)//5,len(days)-1]
    result=list(dict.fromkeys(days[min(i,len(days)-1)] for i in indices))
    for i in np.linspace(0,len(days)-1,20,dtype=int):
        if days[i] not in result:result.append(days[i])
        if len(result)>=10:break
    if len(result)<10:raise ValueError('ten distinct prefix dates required')
    return sorted(result[:10])


def samples(stock,records,days):
    selected=[]
    for record in records:
        column=record['variant_id']
        for i,day in enumerate(audit_dates(days)):
            row=dict(variant=column,date=day)
            if record['scope']=='stock':
                rows=stock.loc[stock.date.eq(day) & stock.market.eq('sse' if i%2==0 else 'szse')]
                if rows.empty:raise ValueError('sample market missing')
                valid=rows.loc[rows[column].notna()]
                chosen=(valid if not valid.empty else rows).sort_values('code').iloc[0]
                row['code']=chosen.code;row['market']=chosen.market
            selected.append(row)
    return selected


def prefix_checks(frame,days,records,stock,market,columns):
    oracle=Oracle(frame,days,columns);ss=stock.set_index(['date','code']);mm=market.set_index('date')
    checks=[]
    for sample in samples(stock,records,days):
        c=sample['variant'];d=sample['date'];code=sample.get('code')
        actual=ss.loc[(d,code),c] if code is not None else mm.loc[d,c]
        expected=oracle.value(c,d,code)
        checks.append(dict(**sample,actual=actual,expected=expected,passed=equal(actual,expected)))
    return clean(dict(checks=checks,failed=sorted({r['variant'] for r in checks if not r['passed']}),
                      contract='literal prefixes; fsum, independent leave-self-out lists, linear quantiles and sample stdev'))


def future_checks(frame,days,records,stock,market,compute,columns,workers=15):
    ss=stock.set_index(['date','code']);mm=market.set_index('date');chosen=samples(stock,records,days);checks=[];timings=[]
    for day in audit_dates(days):
        print(json.dumps(dict(stage='future_prefix',date=day,rows=len(frame))),flush=True)
        altered=frame.copy()
        altered.loc[altered.date.gt(day),list(columns)]=np.array([.123,.876,.234,.765,.345,.654])
        altered.loc[altered.date.gt(day),'industry']='FUTURE_ONLY'
        altered.loc[altered.date.gt(day),'is_suspended']=~altered.loc[altered.date.gt(day),'is_suspended']
        # Projection excludes these post-cutoff fields; their values cannot enter a calculation.
        altered['value_at_093500']=np.where(altered.date.ge(day),987654321.,0.)
        altered['value_after_093500']=np.where(altered.date.ge(day),-987654321.,0.)
        a,b,timing=compute(altered,days,workers=workers);a=a.set_index(['date','code']);b=b.set_index('date')
        timings.append(dict(date=day,**timing))
        for sample in [r for r in chosen if r['date']==day]:
            c=sample['variant'];code=sample.get('code')
            before=ss.loc[(day,code),c] if code is not None else mm.loc[day,c]
            after=a.loc[(day,code),c] if code is not None else b.loc[day,c]
            checks.append(dict(**sample,passed=equal(before,after)))
    return dict(checks=checks,failed=sorted({r['variant'] for r in checks if not r['passed']}),timings=timings,
                cutoff_contract='only six signed [09:30,09:35) columns; T 09:35:00 and later columns excluded; all six future-date columns, industry and suspension states perturbed')


def missing_report(stock,market,records,days):
    result=[];positions={d:i for i,d in enumerate(days)}
    for record in records:
        c=record['variant_id']
        if record['scope']=='market':
            f=market.copy();f['market']='sse';f=pd.concat([f,f.assign(market='szse')],ignore_index=True)
            minimum=10 if 'WITHDRAWAL' in c and c.endswith('-01') else 40 if record['computed_form']=='ts_zscore_own_history' else 0
            structural=f.date.map(positions).lt(minimum)
        else:
            f=stock;number=int(c[-2:])
            minimum=(45 if number==5 else 5) if 'CROSSDAY' in c else 40 if number==2 else 0
            structural=f.streak_structural if 'CROSSDAY' in c and number==2 else f.opportunity_history.lt(minimum)
        for (market_name,year),part in f.groupby(['market',f.date.str[:4]],sort=True):
            missing=part[c].isna();warm=missing & structural.loc[part.index]
            result.append(dict(variant=c,market=market_name,year=year,rows=len(part),missing=int(missing.sum()),
                missing_rate=float(missing.mean()),structural_missing=int(warm.sum()),structural_missing_rate=float(warm.mean()),
                other_missing=int((missing&~warm).sum()),denominator='dates' if record['scope']=='market' else 'stock_days'))
    return result


def comparison_registry(request,repo):
    """Resolve accepted record mappings from the reports that bind the copied bytes."""
    import hashlib
    import yaml
    result={};sources=[]
    for binding in request['source_bindings']:
        path=Path(repo)/binding['path'];raw=path.read_bytes().replace(b'\r\n',b'\n')
        if hashlib.sha256(raw).hexdigest()!=binding['sha256']:
            raise ValueError('signed correlation report differs: '+str(path))
        report=json.loads(raw);wanted=[x for x in request['copy_files']
            if x.get('review')==path.name and x['kind']=='signed_comparison']
        candidates=[]
        def walk(o):
            if isinstance(o,dict):
                if isinstance(o.get('records'),list) and isinstance(o.get('files'),list):candidates.append(o)
                for v in o.values():
                    if isinstance(v,(dict,list)):walk(v)
            elif isinstance(o,list):
                for v in o:
                    if isinstance(v,(dict,list)):walk(v)
        walk(report)
        accepted=report.get('accepted');blocked=set(report.get('blocked_variants',[]))
        for item in wanted:
            matching=[m for m in candidates if any(f.get('path')==item['path'] for f in m['files'])]
            if matching:
                signatures={json.dumps(m['records'],sort_keys=True) for m in matching}
                if len(signatures)!=1:raise ValueError('ambiguous accepted record mapping')
                records=matching[0]['records'];blocked.update(matching[0].get('blocked',{}))
            elif path.name=='2026-11-03-batch2-acceptance.json':
                records=yaml.safe_load((Path(repo)/'PLAN/factor_preregister_candidates_batch2_v1.yaml').read_text(encoding='utf-8'))['records']
            elif 'batch3b-acceptance' in path.name:
                records=yaml.safe_load((Path(repo)/'PLAN/factor_preregister_candidates_batch3b_v1.yaml').read_text(encoding='utf-8'))['records']
            elif path.name=='2026-11-06-batch4a-acceptance.json':
                records=yaml.safe_load((Path(repo)/'PLAN/factor_preregister_candidates_batch4a_v1.yaml').read_text(encoding='utf-8'))['records']
                accepted=report['acceptance']['accepted']
            else:raise ValueError('accepted source mapping missing: '+item['path'])
            records=[r for r in records if r['variant_id'] not in blocked and
                     (not isinstance(accepted,list) or r['variant_id'] in accepted)]
            result[item['path']]=records
        sources.append(dict(path=str(path),sha256=binding['sha256'],files=len(wanted)))
    return result,sources


def correlation_inputs(inputs,repo,stock,market):
    mapping,sources=comparison_registry(inputs.request,repo)
    # The already transferred 3a stock panels have the same signed manifest as its six copied small panels.
    stock3a=next(records for records in mapping.values() if any(str(r.get('batch'))=='3a' for r in records))
    for row in inputs.transfer.get('existing_files',[]):
        if row.get('kind')=='signed_values' or '/batch3a/' in row['source_path']:mapping[row['source_path']]=stock3a
    grouped={}
    for origin,records in mapping.items():
        row=inputs.files[origin];key=tuple(r['variant_id'] for r in records)
        grouped.setdefault(key,dict(records=records,files=[]))['files'].append(row)
    idx=pd.MultiIndex.from_frame(stock[['date','code']]);industry_idx=pd.MultiIndex.from_frame(stock[['date','industry']])
    current={c:stock[c].to_numpy() for c in stock if c.startswith('VAR-')}
    mk={c:market[c].to_numpy() for c in market if c.startswith('VAR-')};skipped={};days=market.date.tolist()
    for group in grouped.values():
        parts={'stock':[],'market':[],'industry':[]}
        for row in group['files']:
            f=inputs.frame(row);name=Path(row['source_path']).name.split('-')[0].split('.')[0]
            scope='market' if 'code' not in f and 'industry' not in f else 'industry' if 'code' not in f else 'stock'
            names={r['shared_market_column'] if scope in ('market','industry') else r['market_columns'][name]:r['variant_id']
                   for r in group['records'] if r['scope']==scope}
            names={a:b for a,b in names.items() if a in f}
            for a,b in list(names.items()):
                if not pd.api.types.is_numeric_dtype(f[a]):
                    skipped[b]='native nonnumeric column; no numerical encoding';names.pop(a)
            if names:
                keys=['date','code'] if scope=='stock' else ['date','industry'] if scope=='industry' else ['date']
                parts[scope].append(f[[*keys,*names]].rename(columns=names))
        for scope,frames in parts.items():
            if not frames:continue
            keys=['date','code'] if scope=='stock' else ['date','industry'] if scope=='industry' else ['date']
            f=pd.concat(frames,ignore_index=True)
            if f.duplicated(keys).any():raise ValueError('accepted comparison keys repeat')
            aligned=f.set_index(keys).reindex(idx if scope=='stock' else industry_idx if scope=='industry' else days)
            target=mk if scope=='market' else current
            for c in aligned:target[c]=aligned[c].to_numpy()
    for c,values in mk.items():current[c]=pd.Series(values,index=days).reindex(stock.date).to_numpy()
    expected={r['variant_id'] for records in mapping.values() for r in records}
    missing=expected-set(current)-set(mk)-set(skipped)
    if missing:raise ValueError('accepted comparison columns were not supplied: '+','.join(sorted(missing)))
    joined=pd.DataFrame(dict(date=stock.date.to_numpy(),code=stock.code.to_numpy(),**current),copy=False)
    daily=pd.DataFrame(dict(date=days,**mk),copy=False)
    new={c for c in [*stock,*market] if c.startswith('VAR-')}
    names=sorted(set(current)|set(mk))
    return dict(stock=joined,market=daily,new=new,names=names,market_names=set(mk),sources=sources,
                categorical_skipped=skipped)


def correlations(inputs,repo,stock,market,workers=15):
    global _CORR_CONTEXT
    prepared=correlation_inputs(inputs,repo,stock,market)
    _CORR_CONTEXT=prepared
    pairs=[p for p in combinations(prepared['names'],2) if prepared['new'].intersection(p)]
    try:
        if workers==1:values=[correlation_pair(pair) for pair in pairs]
        else:
            with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:
                values=list(executor.map(correlation_pair,pairs,chunksize=1,buffersize=30))
    finally:_CORR_CONTEXT=None
    shared=bool(prepared['stock'].groupby('date')[sorted(prepared['market_names'])].nunique(dropna=False).eq(1).all().all())
    maxima={c:max((abs(r['r']) for r in values if c in (r['left'],r['right']) and r['r'] is not None),default=None)
            for c in prepared['new']}
    result=dict(pairs=values,high=[r for r in values if r['above_095']],max_abs_by_new_column=maxima,
                market_shared=shared,sources=prepared['sources'])
    result['categorical_skipped']=prepared['categorical_skipped']
    result['compared_columns']=prepared['names']
    result['new_columns']=sorted(prepared['new'])
    return result


def correlation_pair(pair):
    a,b=pair;data=_CORR_CONTEXT
    daily=a in data['market_names'] and b in data['market_names']
    source=data['market'] if daily else data['stock'];values=source[[a,b]].dropna()
    with np.errstate(invalid='ignore',divide='ignore'):
        r=values[a].corr(values[b])
    return dict(left=a,right=b,n=len(values),r=float(r) if finite(r) else None,
                above_095=bool(abs(r)>.95) if finite(r) else False,
                denominator='dates' if daily else 'stock_days')
