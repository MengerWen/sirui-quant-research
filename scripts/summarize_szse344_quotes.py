"""只读已签收V3集合，汇总标签对照、排除和容量报告。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

import _bootstrap
import numpy as np
import pandas as pd

import produce_szse344_quotes as production
import prepare_szse344_model_inputs as sources
import measure_szse344_quotes as shared
from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError


def paired_moments(x,y):
    x,y=np.asarray(x,dtype=float),np.asarray(y,dtype=float)
    valid=np.isfinite(x)&np.isfinite(y);x,y=x[valid],y[valid]
    return dict(n=len(x),x=float(x.sum()),y=float(y.sum()),xx=float(x@x),yy=float(y@y),xy=float(x@y))


def combine_moments(rows):
    total={k:sum(row[k] for row in rows) for k in ('n','x','y','xx','yy','xy')}
    n=total['n'];correlation=None
    if n>1:
        vx=total['xx']-total['x']**2/n;vy=total['yy']-total['y']**2/n
        if vx>0 and vy>0:correlation=(total['xy']-total['x']*total['y']/n)/np.sqrt(vx*vy)
    return dict(paired_rows=n,mid_vwap_correlation=None if correlation is None else float(correlation),
        mid_minus_vwap_bp=(total['x']-total['y'])/n*1e4 if n else None)


def read_json(path,expected=None):
    document,digest=ObjectPublication.for_path(path).read_json(path,with_sha256=True)
    if expected is not None and digest!=expected:raise ContractError('报告来源SHA不同：'+str(path))
    return document,digest


def compare_day(record):
    day=record['date'];receipt,_=read_json(Path(record['receipt']['path']),record['receipt']['sha256'])
    old,old_sha=shared.read_b4_json('receipts/labels-'+day+'.json')
    if old_sha!=receipt['b4_receipt_sha256']:raise ContractError('标签对照的B4直接依赖不同')
    results=[]
    for horizon in ('m10','morning','close'):
        new=sources.read_frame(record['artifacts'][horizon],columns=['code','label_valid','raw_return','mid_return','short_return'])
        r=old['artifacts'][horizon]
        previous=sources.read_frame({**r,'path':r.get('persistent_path',r['path'])},columns=['code','label_valid','raw_return'])
        if previous.code.duplicated().any() or new.code.duplicated().any() or set(new.code)!=set(previous.code):
            raise ContractError('标签对照的完整股票池不同')
        previous=previous.set_index('code').reindex(new.code)
        valid=new.label_valid.to_numpy(bool);paired=valid&previous.label_valid.to_numpy(bool)
        moments=paired_moments(new.mid_return.to_numpy()[paired],previous.raw_return.to_numpy()[paired])
        results.append(dict(date=day,horizon=horizon,moments=moments,valid=int(valid.sum()),
            long_sum=float(new.raw_return.to_numpy()[valid].sum()),
            short_sum=float(new.short_return.to_numpy()[valid].sum()),mid_sum=float(new.mid_return.to_numpy()[valid].sum())))
    return results


def run(collection_path,expected_sha):
    started=time.monotonic();production.configure()
    collection,digest=read_json(collection_path,expected_sha)
    if not collection['complete'] or collection['contract_publication'] or collection['training_started']:
        raise ContractError('不是V3只读完整集合')
    production.split_dates(collection['dates'])
    if [r['date'] for r in collection['days']]!=collection['dates']:raise ContractError('报告日期覆盖不同')
    summary,summary_sha=read_json(production.OUTPUT/'summary.json')
    if not summary['complete'] or summary['collection']['sha256']!=digest:raise ContractError('全期审计未绑定集合')
    duplicate_path=production.OUTPUT/'duplicate-window-audit-2025-01-09.json'
    duplicate_source,duplicate_sha=read_json(duplicate_path)
    duplicate_detail=dict(source=dict(path=str(duplicate_path),sha256=duplicate_sha),
        **{k:duplicate_source[k] for k in ('duplicate_keys','stocks','conflicting_keys','identical_keys',
                                          'rows_per_key_distribution','stock_code_distribution')})
    with ThreadPoolExecutor(max_workers=8) as pool:
        compared=[row for result in pool.map(compare_day,collection['days']) for row in result]
    comparisons=[];counts=[];price=[];capacity=[]
    for horizon in ('m10','morning','close'):
        rows=[r for r in compared if r['horizon']==horizon];n=sum(r['valid'] for r in rows)
        comparisons.append(dict(horizon=horizon,**combine_moments([r['moments'] for r in rows]),
            valid_rows=n,long_mean_bp=sum(r['long_sum'] for r in rows)/n*1e4,
            short_mean_bp=sum(r['short_sum'] for r in rows)/n*1e4,
            mid_mean_bp=sum(r['mid_sum'] for r in rows)/n*1e4,
            counterparty_minus_mid_bp=sum(r['long_sum']-r['mid_sum'] for r in rows)/n*1e4))
        audits=[r for r in summary['daily_labels'] if r['horizon']==horizon]
        reasons={key:sum(r['exclusions'].get(key,0) for r in audits)
                 for key in sorted({k for r in audits for k in r['exclusions']})}
        counts.append(dict(horizon=horizon,stock_days=sum(r['stocks'] for r in audits),
            valid_stock_days=sum(r['valid'] for r in audits),exclusions=reasons,
            no_long=sum(r['no_long'] for r in audits),no_short=sum(r['no_short'] for r in audits),
            new_listing=sum(r['new_listing'] for r in audits),delisting=sum(r['delisting'] for r in audits)))
        grouped={}
        for daily in summary['daily_comparisons']:
            if daily['horizon']!=horizon:continue
            for band in daily['by_price']:
                grouped.setdefault(band['price_band'],[]).append(band['counterparty_minus_mid_bp'])
        for band,rows in grouped.items():
            number=sum(r['n'] for r in rows)
            price.append(dict(horizon=horizon,price_band=band,n=number,
                mean_bp=sum(r['n']*r.get('mean',0) for r in rows)/number if number else None))
    for window in production.WINDOWS:
        for band in ('Q1','Q2','Q3','Q4','Q5','missing'):
            rows=[r for r in summary['daily_capacity'] if r['window']==window and r['size_band']==band]
            if not rows:continue
            capacity.append(dict(window=window,size_band=band,days=len(rows),
                stock_days=sum(r['stocks'] for r in rows),
                daily_median_distributions={k:shared.distribution([r[k]['p50'] for r in rows if r[k]['n']]) for k in
                    ('market_cap','window_turnover','bid_qty_mean','ask_qty_mean','bid_notional_mean','ask_notional_mean')}))
    gaps=summary['traded_without_snapshot'];keys=sorted({(r['code'],r['date']) for r in gaps})
    coverage=[dict(code=c,date=d,windows=[r for r in gaps if r['code']==c and r['date']==d]) for c,d in keys]
    report=dict(schema='szse344-quote-report-v1',complete=True,collection=summary['collection'],
        summary_sha256=summary_sha,science_hash=collection['science_hash'],dates=collection['dates'],
        development_days=len(collection['development']),remaining_days=len(collection['remaining']),
        label_counts=counts,comparisons=comparisons,price_bands=price,
        daily_labels=summary['daily_labels'],daily_duplicates=summary['daily_duplicates'],
        duplicate_2025_01_09=duplicate_detail,daily_quote_impacts=summary['quote_impacts'],
        missing_start_cases=summary['missing_start_cases'],traded_without_snapshot=coverage,
        traded_without_snapshot_stock_days=len(keys),traded_without_snapshot_windows=len(gaps),
        capacity_daily_median_distributions=capacity,capacity_full_daily_source=str(production.OUTPUT/'summary.json'),
        benchmark=summary['benchmark'],stages=summary['stages'],final_verification=summary['final_verification'],
        retained_signed_bytes=summary['retained_signed_bytes'],unsigned_prefix_inventory_verified=False,
        wall_seconds=time.monotonic()-started,
        verification='native_full_sha_readback_of_three_new_and_three_B4_label_payloads_per_day')
    artifact=production.write_document('report.json',report)
    sources.emit('v3_report',artifact=artifact,comparison=comparisons,counts=counts,
                 missing_snapshot_stock_days=len(keys),wall_seconds=report['wall_seconds'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collection',type=Path,required=True);parser.add_argument('--collection-sha',required=True)
    args=parser.parse_args();run(args.collection,args.collection_sha)


if __name__=='__main__':main()
