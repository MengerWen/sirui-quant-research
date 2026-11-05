"""Raw-source causal checks and accepted-column correlations for batch3b."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from decimal import Decimal
from itertools import combinations
import json
import math
import multiprocessing as mp
from pathlib import Path
import time

import numpy as np
import pandas as pd

import run_factor_candidates_batch3b as source
import factor_candidates_batch3b as math3
from algobench.durable_control import durable_json
from algobench.read_cache import sha256_file,release_read_cache
from verify_factor_candidates_batch1c import equal
from verify_factor_candidates_batch2 import clean


def scalar_flow(frame,day):
    identities={};total=known=net=0
    for r in frame.itertuples(index=False):
        if not pd.Timestamp(day+' 09:30')<=pd.Timestamp(r.data_time)<pd.Timestamp(day+' 09:35'):
            continue
        ticks=Decimal(str(r.price))*1000;quantity=Decimal(str(r.qty))
        if ticks!=ticks.to_integral_value() or quantity!=quantity.to_integral_value() or ticks<=0 or quantity<=0:
            raise ValueError('independent ETF tick or integer quantity check failed')
        side=None if pd.isna(r.side) else str(r.side)
        key=str(r.code),int(r.channel_no),int(r.seq)
        payload=str(r.data_time),int(ticks),int(quantity),side
        if key in identities:
            if identities[key]!=payload:raise ValueError('conflicting native ETF trade identity')
            continue
        identities[key]=payload;amount=int(ticks)*int(quantity);total+=amount
        if side in ('B','S'):
            known+=amount;net+=amount if side=='B' else -amount
    value=net/1000 if total and 20*known>=19*total else math.nan
    return dict(net_flow=value,positive_amount_ticks=str(total),classified_amount_ticks=str(known),
                unique_rows=len(identities))


def raw_trade_checks(args,days,flows):
    expected=flows.set_index(['date','etf']).net_flow
    output=[]
    for day in days:
        path=args.root/'work/oracles'/('raw-etf-'+day+'.json')
        if path.exists():
            proof=json.loads(path.read_text());release_read_cache(path)
            if proof['preregister_sha256']!=sha256_file(source.PRE):raise ValueError('raw oracle recovery differs')
            output.append(proof);continue
        checks=[]
        for etf in source.ETFS:
            frame,metrics=source.query_etf_trade(day,etf,args.revision,
                args.root/'work/progress'/('oracle-ETF-query-'+day+'.json'))
            checked=scalar_flow(frame,day)
            if not equal(checked['net_flow'],expected.loc[(day,etf)]):raise ValueError('raw scalar ETF flow differs')
            changed=frame.tail(1).copy();changed['data_time']=day+' 09:35:00'
            changed['qty']=997
            next_day=changed.copy();next_day['data_time']=str(pd.Timestamp(day)+pd.Timedelta(days=1))
            original=math3.trade_flows(frame,day,[etf])
            altered=math3.trade_flows(pd.concat([frame,changed,next_day],ignore_index=True),day,[etf])
            pd.testing.assert_frame_equal(original,altered,check_exact=True)
            checks.append(dict(etf=etf,passed=True,after_0935_and_future_unchanged=True,
                               derived=checked,telemetry=asdict(metrics)))
        proof=clean(dict(date=day,preregister_sha256=sha256_file(source.PRE),checks=checks,raw_l2_persisted=False))
        durable_json(path,proof);output.append(proof)
    return output


def endpoint_oracle(bars,day):
    output={}
    for code,g in bars.groupby('rq_code',sort=False):
        clocks=pd.to_datetime(g.timestamp)
        first=g.loc[clocks.eq(pd.Timestamp(day+' 09:31'))]
        last=g.loc[clocks.eq(pd.Timestamp(day+' 09:35'))]
        value=math.nan
        if len(first)==len(last)==1:
            a,b=first.iloc[0],last.iloc[0]
            if all(pd.notna(x) and math.isfinite(float(x)) and x>0 for x in (a.close,b.close,a.volume,b.volume)):
                value=float(b.close)/float(a.close)-1
        output[str(code)[:6]]=value
    return output


def raw_minute_checks(args,days,endpoints,etf_minutes):
    from check_factor_candidates_round12 import SignedMinutes
    full=SignedMinutes('full',args.hot/'raw-oracles');prior=SignedMinutes('prior',args.hot/'raw-oracles')
    coverage={Path(r['path']).stem:r for r in full.json('coverage_index.json')['files']}
    expected=endpoints.set_index(['date','code']).ret
    proofs=[]
    ledger=json.loads((args.input_root/'downloads.json').read_text());release_read_cache(args.input_root/'downloads.json')
    expected_etf=etf_minutes.set_index(['date','code'])
    for day in days:
        meta=coverage[day]
        if meta['sha256']!=full.record(meta['path'])['sha256']:raise ValueError('raw minute coverage identity differs')
        index=full.frame(meta['path']);count=0;sources=[]
        for (run,path),rows in index.loc[index.status.isin(['prior','returned'])].groupby(['run_id','path']):
            origin=prior if run==prior.root.name else full
            if run!=origin.root.name:raise ValueError('raw minute producer differs')
            bars=origin.frame(path,columns=['rq_code','timestamp','close','volume','total_turnover'],codes=rows.rq_code)
            values=endpoint_oracle(bars,day)
            if not all(equal(value,expected.get((day,c),math.nan)) for c,value in values.items()):
                raise ValueError('independent stock minute endpoint differs')
            future=bars.copy();mask=pd.to_datetime(future.timestamp).ge(pd.Timestamp(day+' 09:36'))
            future.loc[mask,['close','volume','total_turnover']]*=997
            pd.testing.assert_frame_equal(math3.minute_primitives(bars,day),math3.minute_primitives(future,day),check_exact=True)
            count+=len(values);sources.append(origin.record(path))
        candidates=[p for p in ledger['parts'] if p['stage']=='etf_minutes'
                    and p['parameters']['start']<=day<=p['parameters']['end']]
        if len(candidates)!=1:raise ValueError('raw ETF minute parent is not unique')
        record=candidates[0];path=args.input_root/record['path']
        if sha256_file(path)!=record['sha256']:raise ValueError('raw ETF minute source differs')
        bars=pd.read_parquet(path,filters=[('date','=',day)]);release_read_cache(path)
        for code,value in endpoint_oracle(bars,day).items():
            if not equal(value,expected_etf.loc[(day,code),'ret']):raise ValueError('independent ETF endpoint differs')
        for rq,g in bars.groupby('rq_code'):
            early=g.loc[pd.to_datetime(g.timestamp).isin(pd.date_range(day+' 09:31',day+' 09:35',freq='min'))]
            valid=len(early)==5 and all(pd.notna(v) and math.isfinite(float(v)) and v>=0 for v in early.total_turnover)
            amount=math.fsum(map(float,early.total_turnover)) if valid else math.nan
            if not equal(amount,expected_etf.loc[(day,str(rq)[:6]),'early_amount']):raise ValueError('independent ETF selection turnover differs')
        proofs.append(dict(date=day,stock_endpoints=count,etf_endpoints=bars.rq_code.nunique(),passed=True,
                           after_0935_unchanged=True,sources=sources,etf_source_sha256=record['sha256']))
    return proofs


def raw_checks(args,samples,flows,endpoints,etf_minutes):
    days=sorted({r['date'] for r in samples})
    return dict(trades=raw_trade_checks(args,days,flows) if 'pressure' in args.families else [],
                minutes=raw_minute_checks(args,days,endpoints,etf_minutes) if 'lead' in args.families else [],
                raw_l2_persisted=False)


_FUTURE_CONTEXT=None


def future_case(job):
    from run_factor_candidates_batch3b_compute import panels
    day,family=job;start=time.perf_counter();cpu=time.process_time()
    raw,days,pool,stock,market,flows,endpoints,weights,etf_minutes,announcement_events,metadata=_FUTURE_CONTEXT
    altered_raw=raw.copy();altered_raw.loc[altered_raw.date.ge(day),['total_turnover','volume']]*=997
    altered_flows=flows.copy();altered_flows.loc[altered_flows.date.gt(day),'net_flow']*=997
    altered_endpoints=endpoints.copy();altered_endpoints.loc[altered_endpoints.date.gt(day),'ret']*=997
    altered_weights=weights.copy();future_weights=altered_weights.date.gt(day)
    factors=2+pd.to_numeric(altered_weights.code,errors='raise').mod(17)
    altered_weights.loc[future_weights,'weight']*=factors.loc[future_weights]
    altered_etf=etf_minutes.copy();altered_etf.loc[altered_etf.date.gt(day),['ret','early_amount']]*=997
    altered_events=announcement_events.copy()
    mask=altered_events.info_date.gt(day)|altered_events.create_tm.ge(pd.Timestamp(day+' 09:35'))
    altered_events.loc[mask,'period']='future-mutated'
    altered_events.loc[mask,'info_date']=(pd.Timestamp(day)+pd.Timedelta(days=3650)).strftime('%Y-%m-%d')
    changed,changed_market,_=panels(altered_raw,days,pool,altered_flows,altered_endpoints,altered_weights,
        altered_etf,altered_events,metadata,[family])
    before=stock.loc[stock.date.eq(day)].sort_values('code');after=changed.loc[changed.date.eq(day)].sort_values('code')
    checks=[];failed=set()
    prefixes={'pressure':['VAR-ETF-PRESSURE'],'lead':['VAR-ETF-LEAD'],'events':['VAR-EVENT-AGE','VAR-EVENT-CONGESTION']}[family]
    for column in [c for c in stock if any(c.startswith(p) for p in prefixes)]:
        passed=bool(np.allclose(before[column],after[column],rtol=1e-6,atol=1e-8,equal_nan=True))
        checks.append(dict(column=column,date=day,all_future_rows_retained=True,passed=passed))
        if not passed:failed.add(column)
    a=market.loc[market.date.eq(day)];b=changed_market.loc[changed_market.date.eq(day)]
    for column in [c for c in market if any(c.startswith(p) for p in prefixes)]:
        passed=equal(a[column].iloc[0],b[column].iloc[0]);checks.append(dict(column=column,date=day,passed=passed))
        if not passed:failed.add(column)
    return dict(date=day,family=family,checks=checks,failed=sorted(failed),wall_seconds=time.perf_counter()-start,
                cpu_seconds=time.process_time()-cpu)


def future_checks(raw,days,pool,stock,market,flows,endpoints,weights,etf_minutes,announcement_events,metadata,samples,families,*,workers=1):
    global _FUTURE_CONTEXT
    if not 1<=workers<=15:raise ValueError('future-check workers must leave one of sixteen cores for the parent')
    _FUTURE_CONTEXT=(raw,days,pool,stock,market,flows,endpoints,weights,etf_minutes,announcement_events,metadata)
    jobs=[(day,family) for day in sorted({r['date'] for r in samples}) for family in families]
    actual_workers=min(workers,len(jobs))
    try:
        if actual_workers<=1:results=[future_case(job) for job in jobs]
        else:
            with ProcessPoolExecutor(max_workers=actual_workers,mp_context=mp.get_context('fork')) as executor:
                results=list(executor.map(future_case,jobs,chunksize=1))
    finally:_FUTURE_CONTEXT=None
    return dict(checks=[c for r in results for c in r['checks']],failed=sorted({c for r in results for c in r['failed']}),
        workers=actual_workers,jobs=[{k:v for k,v in r.items() if k not in ('checks','failed')} for r in results],
        announcement_cutoff='create_tm >= T 09:35 mutated and retained')


def correlation_input(stock,market,*,extra_manifests=()):
    from run_factor_candidates_batch3b_compute import read_json
    report=read_json(source.common.REPO/'research/factor-candidates/reviews/2026-11-03-batch2-acceptance.json')
    identity=next(r for r in report['native_receipts'] if r['name']=='values-manifest')
    if sha256_file(identity['path'])!=identity['sha256']:raise ValueError('accepted batch2 manifest differs')
    manifest=read_json(Path(identity['path']))
    if report['status']!='verified' or set(report['accepted'])!={r['variant_id'] for r in manifest['records']}:
        raise ValueError('batch2 accepted record set differs')
    old_stock=[];old_market=[]
    for record in manifest['files']:
        frame=source.batch2.base.read_checked(record);release_read_cache(record['path'])
        exchange=Path(record['path']).name.split('-')[0]
        if exchange=='market':
            names={r['shared_market_column']:r['variant_id'] for r in manifest['records'] if r['scope']=='market'}
            old_market.append(frame.rename(columns=names))
        else:
            names={r['market_columns'][exchange]:r['variant_id'] for r in manifest['records'] if r['scope']=='stock'}
            old_stock.append(frame.rename(columns=names))
    joined=stock.merge(pd.concat(old_stock,ignore_index=True),on=['date','code'],how='left',validate='one_to_one')
    mk=market.merge(pd.concat(old_market,ignore_index=True),on='date',how='left',validate='one_to_one')
    sources=[dict(batch='batch2',path=identity['path'],sha256=identity['sha256'],columns=len(manifest['records']))]
    has_batch3a=False
    for binding in extra_manifests:
        text,expected=binding.rsplit('#',1)
        path=Path(text)
        if len(expected)!=64 or sha256_file(path)!=expected:
            raise ValueError('additional accepted correlation manifest differs')
        extra=read_json(path)
        if not extra.get('complete') or not extra.get('records'):
            raise ValueError('additional correlation source is incomplete')
        existing={c for c in [*joined,*mk] if c.startswith('VAR-')}
        records=[r for r in extra['records'] if r['variant_id'] not in existing]
        if len({r['variant_id'] for r in records})!=len(records):
            raise ValueError('additional correlation variants overlap')
        stock_parts,market_parts,industry_parts=[],[],[]
        for file in extra['files']:
            frame=source.batch2.base.read_checked(file);release_read_cache(file['path'])
            exchange=Path(file['path']).name.split('-')[0]
            if exchange=='market':
                mapping={r['shared_market_column']:r['variant_id'] for r in records if r['scope']=='market'}
                if mapping:market_parts.append(frame[['date',*mapping]].rename(columns=mapping))
            elif exchange=='industry':
                mapping={r['shared_market_column']:r['variant_id'] for r in records if r['scope']=='industry'}
                if mapping:industry_parts.append(frame[['date','industry',*mapping]].rename(columns=mapping))
            else:
                mapping={r['market_columns'][exchange]:r['variant_id'] for r in records if r['scope']=='stock'}
                if mapping:stock_parts.append(frame[['date','code',*mapping]].rename(columns=mapping))
        if stock_parts:
            joined=joined.merge(pd.concat(stock_parts,ignore_index=True),on=['date','code'],how='left',validate='one_to_one')
        if market_parts:
            mk=mk.merge(pd.concat(market_parts,ignore_index=True),on='date',how='left',validate='one_to_one')
        if industry_parts:
            if 'industry' not in joined:
                raise ValueError('PIT industry labels are required for accepted industry correlations')
            joined=joined.merge(pd.concat(industry_parts,ignore_index=True),on=['date','industry'],
                                how='left',validate='many_to_one',sort=False)
        has_batch3a |= any(str(r.get('batch'))=='3a' for r in extra['records'])
        sources.append(dict(batch='additional_accepted',path=str(path),sha256=expected,
                            columns=len(records),variants=[r['variant_id'] for r in records]))
    if not has_batch3a:
        sources.append(dict(batch='batch3a',columns=0,basis='no accepted batch3a manifest supplied at this execution'))
    new={c for c in [*stock,*market] if c.startswith('VAR-')}
    names=sorted({c for c in [*joined,*mk] if c.startswith('VAR-')})
    market_names={c for c in mk if c.startswith('VAR-')}
    return dict(stock=joined.merge(mk,on='date',validate='many_to_one'),market=mk,new=new,names=names,
        market_names=market_names,sources=sources)


def correlations(stock,market,*,workers=15,prepared=None):
    import verify_factor_candidates_batch2 as existing
    data=prepared if prepared is not None else correlation_input(stock,market)
    new,names,market_names=data['new'],data['names'],data['market_names']
    existing._CORR_STOCK=data['stock'];existing._CORR_MARKET=data['market'];existing._MARKET_COLUMNS=market_names
    pairs=[p for p in combinations(names,2) if new.intersection(p)]
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:
        results=list(executor.map(existing.correlation_pair,pairs,chunksize=1))
    shared=bool(existing._CORR_STOCK.groupby('date')[sorted(market_names)].nunique(dropna=False).eq(1).all().all())
    existing._CORR_STOCK=existing._CORR_MARKET=None
    maxima={c:max((abs(r['r']) for r in results if c in (r['left'],r['right']) and r['r'] is not None),default=None) for c in new}
    return dict(pairs=results,high=[r for r in results if r['above_095']],max_abs_by_new_column=maxima,
        market_shared=bool(shared),sources=data['sources'])
