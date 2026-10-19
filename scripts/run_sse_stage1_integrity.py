"""Quarterly/monthly channel coverage and zero-query Q_equity diagnostics."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import time
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import Budget, OLD, RUN, TABLES, collect, load_raw, write, sha, bounded_snapshot_sql
from algobench.sse_channel_sequence import EQUITY_CLOCK, EQUITY_PREFIXES, build_channel_index, descriptive_kappas

def coverage(day, raw, out):
    rows = []
    members = []
    for table in TABLES:
        f = load_raw(raw, table, columns=['seq','channel_no','code'])
        f['code'] = f.code.astype(str)
        rows.append(f.assign(table=table))
        grouped = f.assign(prefix=f.code.str[:3]).groupby(['channel_no','prefix','code']).size().rename('messages').reset_index()
        members.append(grouped.assign(table=table))
    all_rows = pd.concat(rows, ignore_index=True).drop_duplicates(['channel_no','seq'])
    m = pd.concat(members, ignore_index=True)
    prefix = m.groupby(['channel_no','prefix']).agg(securities=('code','nunique'),messages=('messages','sum')).reset_index()
    prefix['class'] = np.where(prefix.prefix.isin(EQUITY_PREFIXES),'equity',np.where(prefix.prefix.str.startswith('5'),'fund','other'))
    prefix['date'] = day
    result = []
    for ch, f in all_rows.groupby('channel_no'):
        seq = np.sort(f.seq.to_numpy(np.int64))
        lengths = np.diff(seq)-1
        lengths = lengths[lengths>0]
        values, counts = np.unique(lengths,return_counts=True)
        span = int(seq[-1]-seq[0]+1)
        result.append(dict(date=day,channel_no=int(ch),observed=len(seq),span=span,
                           completeness=len(seq)/span,missing_positions=int(lengths.sum()),
                           gap_segments=len(lengths),gap_max=int(lengths.max()) if len(lengths) else 0,
                           gap_length_distribution={str(int(a)):int(b) for a,b in zip(values,counts)},securities=int(f.code.nunique())))
    write(out / f'{day}-coverage.json', result)
    prefix.to_csv(out / f'{day}-prefix.csv',index=False)
    print(json.dumps(dict(date=day,completeness=[r['completeness'] for r in result])),flush=True)
    return result

def equity(day, out):
    raw = OLD / f'sse-input-{day}'
    frames = {t:load_raw(raw,t) for t in TABLES}
    indices = [build_channel_index(frames['trade'],frames['order'],frames['cancel'],day=day,
                                  channel_no=ch,clock=EQUITY_CLOCK) for ch in range(1,7)]
    kappas = descriptive_kappas(indices)
    result = []
    for i in indices:
        i.save(out / f'equity-{day}-channel-{i.channel_no}.npz')
        result.append(dict(date=day,channel_no=i.channel_no,clock=EQUITY_CLOCK,**i.completeness,
                           same_day_kappa=kappas[i.channel_no],new_queries=0,identity=i.identity))
    write(out / f'{day}-equity.json', result)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dates',nargs='+',default=[])
    p.add_argument('--equity',action='store_true')
    p.add_argument('--describe-snapshot',action='store_true')
    p.add_argument('--refine-monthly',action='store_true')
    a = p.parse_args()
    out = RUN / 'integrity'
    out.mkdir(parents=True,exist_ok=True)
    budget = Budget()
    if a.describe_snapshot:
        schema=bounded_snapshot_sql('DESCRIBE l2.snapshot', ['field','type','null','key','default','extra'],
                                    budget,stage='snapshot-schema')
        schema.to_csv(out/'snapshot-schema.csv',index=False)
        print(schema.to_json(orient='records'),flush=True)
        return
    budget.install('integrity-scan')
    start = time.perf_counter()
    print(json.dumps(dict(estimate_seconds=120*len(a.dates),estimate_basis='prior two-day narrow-field fetch and diagnostics',
                          scope='three fields; exclusive 09:35 cutoff; no parameter estimation')),flush=True)
    results = []
    for day in a.dates:
        cached = OLD / f'sse-input-{day}'
        raw = cached if (cached/'receipt.json').exists() else out / f'raw-{day}'
        if raw != cached:
            collect(day,raw,{t:('seq','channel_no','code') for t in TABLES})
        results.extend(coverage(day,raw,out))
    refinement = None
    if a.refine_monthly:
        means = {d: min(r['completeness'] for r in results if r['date']==d) for d in a.dates}
        ordered = sorted(means)
        drops = [d for d in ordered if means[d]<.995]
        if drops:
            after = drops[0]
            earlier = [d for d in ordered if d<after and means[d]>=.995]
            before = earlier[-1] if earlier else ordered[0]
            reference = Path('/home/wenjie/hdd-store/outputs/sirui/algobench/anchors/raw/reference/XSHG/v1/manifest.json')
            calendar=json.loads(reference.read_text())['dates']
            monthly={}
            for d in calendar: monthly.setdefault(d[:7],d)
            expanded=[d for d in monthly.values() if before<d<after]
            for day in expanded:
                raw=out/f'raw-{day}'
                collect(day,raw,{t:('seq','channel_no','code') for t in TABLES})
                measured=coverage(day,raw,out)
                results.extend(measured)
                means[day]=min(r['completeness'] for r in measured)
            after=min(d for d,v in means.items() if v<.995)
            before=max((d for d,v in means.items() if d<after and v>=.995),default=None)
            refinement=dict(quarter_interval=[earlier[-1] if earlier else None,drops[0]],
                            monthly_dates=expanded,monthly_interval=[before,after],
                            localization_rule='first sampled channel completeness below 99.5%; no missing-message type inferred')
            write(out/'comparison-dates.json',sorted(set(['2024-01-02','2026-06-30',before,after])-{None}))
    if a.equity:
        for day in ['2024-01-02','2026-06-30']:
            equity(day,out)
    write(out/'scan-receipt.json',dict(dates=a.dates,channels=results,refinement=refinement,seconds=time.perf_counter()-start,budget=budget.value,
                                     scientific_sha256=sha(Path(__file__))))

if __name__ == '__main__': main()
