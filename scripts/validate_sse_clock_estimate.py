"""Measure causal clock pools through the research gateway on one stock day."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
import numpy as np
import pandas as pd
from algobench.config import load_config
from algobench.formal_reference import load_formal_universe
from algobench.paths import ensure_reuse_paths
from algobench.sse_clock import channel_rates, calibrate_clock_profiles, save_clock_profiles

TABLES = ('order', 'trade', 'cancel')
FIELDS = ('seq', 'channel_no', 'code', 'data_time')


def collect(day, codes, root, tag):
    ensure_reuse_paths()
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
    started = time.perf_counter()
    telemetry, points, ranks, counts = [], [], [], []
    plan = QueryPlan.for_research(day, codes, tables=TABLES,
        columns_by_table={t: FIELDS for t in TABLES}, data_time_upper_bound=f'{day} 09:35:00')
    for stock in iter_raw_day_by_code(plan, arrow_threads=4,
            telemetry_sink=lambda row: telemetry.append(asdict(row))):
        for table in TABLES:
            frame = getattr(stock, table)
            if frame.empty:
                continue
            frame = frame.loc[pd.to_datetime(frame.data_time).lt(f'{day} 09:35:00')]
            pre = frame.loc[frame.data_time.lt(pd.Timestamp(f'{day} 09:30:00'))]
            ranks.extend(pre.groupby(['channel_no', 'code']).size().rename('messages').reset_index().to_dict('records'))
            during = frame.loc[frame.data_time.ge(pd.Timestamp(f'{day} 09:30:00'))].copy()
            during['bucket'] = ((during.data_time-pd.Timestamp(f'{day} 09:30:00')).dt.total_seconds()).astype(int)
            counts.append(during.groupby(['channel_no', 'bucket']).size().rename('messages').reset_index())
            points.append(frame.groupby(['code', 'channel_no', 'data_time'], sort=False, as_index=False).seq.max())
    frame = pd.concat(points, ignore_index=True) if points else pd.DataFrame(columns=FIELDS)
    rank = pd.DataFrame(ranks).groupby(['channel_no', 'code'], as_index=False).messages.sum()
    count = pd.concat(counts).groupby(['channel_no', 'bucket'], as_index=False).messages.sum()
    measurement = dict(tag=tag, codes=len(codes), elapsed_seconds=time.perf_counter()-started,
        query_count=sum(r['query_count'] for r in telemetry), bytes_read=sum(r['bytes_read'] for r in telemetry),
        read_rows=sum(r['read_rows'] for r in telemetry), retained_rows=sum(r['retained_rows'] for r in telemetry),
        drain_seconds=sum(r['drain_seconds'] for r in telemetry), parse_seconds=sum(r['parse_seconds'] for r in telemetry),
        grouping_seconds=sum(r['grouping_seconds'] for r in telemetry), telemetry=telemetry)
    (root/f'{tag}-cost.json').write_text(json.dumps(measurement, indent=2)+'\n')
    print(json.dumps({k:v for k,v in measurement.items() if k!='telemetry'}), flush=True)
    return frame, rank, count, measurement


def select(rank, n):
    return sorted(rank.sort_values(['channel_no', 'messages', 'code'], ascending=[True, False, True],
        kind='stable').groupby('channel_no', sort=True).head(n).code.unique())


def quantiles(values):
    a = np.asarray(values, float)
    a = a[np.isfinite(a)]
    return {name:float(np.quantile(a, q)) for name,q in [('p50',.5),('p90',.9),('p95',.95),('p99',.99),('max',1.)]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--pilot', action='store_true')
    p.add_argument('--existing-inputs',type=Path,help='Reuse already measured full-market observations and pool query costs')
    a=p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    cfg=load_config(ROOT/'因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml')
    universe=load_formal_universe(cfg,[a.date],exchanges=('XSHE','XSHG'))
    pools={m:sorted(universe.loc[universe.exchange.eq(e),'code']) for m,e in [('sh','XSHG'),('sz','XSHE')]}
    # These blocks contain Shanghai ordinary A shares, including STAR shares.
    # The accepted historical L1 cache may cover Shenzhen only.
    if not pools['sh']:
        pools['sh']=[f'{c:06d}' for lo,hi in ((600000,605999),(688000,689999)) for c in range(lo,hi+1)]
    result=dict(day=a.date, revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        universe_counts={m:len(c) for m,c in pools.items()}, ranking='same-day strictly before 09:30 three-table message count; code ascending ties')
    if a.pilot:
        result['pilot']={}
        for m,codes in pools.items():
            _,_,_,cost=collect(a.date,codes[:80],a.output,m+'-pilot80')
            result['pilot'][m]={k:v for k,v in cost.items() if k!='telemetry'}
        (a.output/'pilot.json').write_text(json.dumps(result,indent=2)+'\n')
        return
    datasets, costs, ranks, observed = {}, {}, {}, {}
    for m,codes in pools.items():
        if a.existing_inputs:
            f=pd.read_parquet(a.existing_inputs/f'{m}-points.parquet')
            r=pd.read_parquet(a.existing_inputs/f'{m}-preopen-ranking.parquet')
            c=None
            cost=json.loads((a.existing_inputs/f'{m}-all-cost.json').read_text())
        else:
            f,r,c,cost=collect(a.date,codes,a.output,m+'-all')
        datasets[m+'-all']=f
        costs[m+'-all']=cost
        ranks[m]=r
        if c is not None:
            observed[m]=c
        # Stock-level sequence observations remain on the company server.
        if not a.existing_inputs:
            f.to_parquet(a.output/f'{m}-points.parquet', index=False)
            r.to_parquet(a.output/f'{m}-preopen-ranking.parquet',index=False)
            c.to_csv(a.output/f'{m}-message-counts.csv',index=False)
    selected={}
    for m in ('sh','sz'):
        for n in (3,10,30):
            tag=f'{m}-{n}'
            codes=select(ranks[m],n)
            selected[tag]=codes
            if a.existing_inputs:
                f=datasets[m+'-all'].loc[datasets[m+'-all'].code.isin(codes)]
                cost=json.loads((a.existing_inputs/f'{tag}-cost.json').read_text())
            else:
                f,_,_,cost=collect(a.date,codes,a.output,tag)
            datasets[tag]=f
            costs[tag]=cost
    source=ROOT/f'reports/2026-10/2026-10-08-sse-adapter-roundtrip-evidence/results/channel-density-seconds-{a.date}.tsv'
    truth=pd.read_csv(source,sep='\t')
    result['truth_sha256']=hashlib.sha256(source.read_bytes()).hexdigest()
    result['selected_codes']=selected
    result['existing_inputs']=str(a.existing_inputs) if a.existing_inputs else None
    result['costs']={k:{name:value for name,value in v.items() if name!='telemetry'} for k,v in costs.items()}
    result['message_count_reference_mismatches']={}
    for m,c in observed.items():
        joined=truth.loc[truth.market.eq(m)].merge(c,on=['channel_no','bucket'],how='outer',suffixes=('_truth','_observed')).fillna(0)
        result['message_count_reference_mismatches'][m]=dict(cells=int((joined.messages_truth!=joined.messages_observed).sum()),
            total_observed=int(joined.messages_observed.sum()),total_reference=int(joined.messages_truth.sum()))
    ref=truth.loc[truth.market.eq('sz')].groupby('bucket').messages.median()
    detail, summary, rate_detail=[],[],[]
    for tag,frame in datasets.items():
        rate=channel_rates(frame,day=a.date)
        m=tag[:2]
        for ch,v in rate.items():
            actual=truth.loc[truth.market.eq(m)&truth.channel_no.eq(ch)].set_index('bucket').messages
            for i,r in enumerate(v['rates']):
                count=float(actual.get(i,0))
                rate_detail.append(dict(pool=tag,channel=ch,second=i,seq_rate=r,message_count=count,
                    relative_error=(r/count-1) if count else np.nan, covered_seconds=v['covered_seconds'][i]))
    for target in ('sh-all','sh-3','sh-10','sh-30'):
        for reference in ('sz-3','sz-10','sz-30'):
            started=time.perf_counter()
            profiles,evidence=calibrate_clock_profiles(datasets[reference],datasets[target],day=a.date)
            combo=target+'__'+reference
            save_clock_profiles(a.output/f'{combo}-clock.json',profiles,evidence)
            rows=[]
            for ch,profile in profiles.items():
                cnt=truth.loc[truth.market.eq('sh')&truth.channel_no.eq(ch)].set_index('bucket').messages
                for i,scale in enumerate(profile.scales):
                    exact=float(ref.get(i,0))/float(cnt.get(i,0)) if cnt.get(i,0)>0 else np.nan
                    row=dict(combination=combo,channel=ch,second=i,scale=scale,message_count_scale=exact,
                        relative_error=scale/exact-1 if exact>0 else np.nan,
                        fallback=i in evidence['target_channels'][ch]['fallback_buckets'])
                    rows.append(row)
            detail.extend(rows)
            d=pd.DataFrame(rows)
            summary.append(dict(combination=combo,abs_relative_error=quantiles(abs(d.relative_error)),
                first10_abs_relative_error=quantiles(abs(d.loc[d.second.lt(10),'relative_error'])),
                fallback_buckets=int(d.fallback.sum()),estimate_seconds=time.perf_counter()-started,
                read_rows=costs[target]['read_rows']+costs[reference]['read_rows'],
                bytes_read=costs[target]['bytes_read']+costs[reference]['bytes_read'],
                query_count=costs[target]['query_count']+costs[reference]['query_count'],
                collection_seconds=costs[target]['elapsed_seconds']+costs[reference]['elapsed_seconds']))
    pd.DataFrame(detail).to_csv(a.output/'ratio-errors.csv',index=False)
    pd.DataFrame(rate_detail).to_csv(a.output/'rate-errors.csv',index=False)
    result['combinations']=summary
    (a.output/'validation.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    print(json.dumps(summary),flush=True)


if __name__=='__main__':
    main()
