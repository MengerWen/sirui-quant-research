"""Materialize report counters from signed receipts without another replay."""
from collections import Counter
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import write,sha
from audit_sse_native_certification_inputs import DATES
from certify_sse_native_replay_r3 import ROOT,read_projection

def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('report metrics require wenjie')
    clocks=[];phases=[];raw=[];counts=[];minute=[];continuous=[];openings=[];samples={};sample_sources=[];sample_candidates=Counter()
    source=json.loads((ROOT/'q1-alignment-and-phases.json').read_text())
    for day in DATES:
        with gzip.open(ROOT/'receipts'/f'{day}.jsonl.gz','rt') as stream:rows=[json.loads(l) for l in stream]
        native=[r for r in rows if not r['snapshot_only']]
        eligible=[r for r in native if r['w4']['counts'].get('window_unique_compared',0)>0]
        equal=[r for r in eligible if r['w4']['counts'].get('window_unique_compared',0)==r['w4']['counts'].get('window_unique_equal',0)]
        fitted=[r for r in native if r['w4']['fixed_fit']['status']=='fitted']
        clocks.append(dict(date=day,unique_eligible_stock_days=len(eligible),unique_all_equal_stock_days=len(equal),
            unique_differing_stock_days=len(eligible)-len(equal),unique_inapplicable_stock_days=len(native)-len(eligible),
            fitted_stock_days=len(fitted),point_holdout_all_equal_stock_days=sum(r['w4']['counts'].get('heldout_compared',0)>0 and
                r['w4']['counts'].get('heldout_compared',0)==r['w4']['counts'].get('heldout_equal',0) for r in fitted)))
        original=next(r for r in source['days'] if r['date']==day)
        raw.append(dict(date=day,phases=original['phases']))
        if day=='2025-01-02':
            frame,errors=read_projection(ROOT,'q1',day)
            unique=frame.drop_duplicates()
            variants=unique.duplicated(['code','mdtime'],keep=False)
            if variants.any():raise ValueError('phase projection has conflicting duplicate keys')
            phase=[dict(code=str(k),rows=len(f),first_mdtime=int(f.mdtime.min()),last_mdtime=int(f.mdtime.max()))
                for k,f in unique.groupby('tradingphasecode',dropna=False)]
        else:
            phase=[{k:r[k] for k in ('code','rows','first_mdtime','last_mdtime')} for r in original['phases']]
        phases.append(dict(date=day,phases=phase))
        summary=json.loads((ROOT/'days'/f'{day}.json').read_text())
        checkpoint=ROOT/'checkpoints'/f'{day}.jsonl.gz'
        with gzip.open(checkpoint,'rt') as stream:
            source_rows=[json.loads(line) for line in stream]
        if {r['code'] for r in source_rows}!={r['code'] for r in rows}:raise ValueError('sample checkpoint coverage differs')
        if any(r['input_identity']!=rows[0]['input_identity'] for r in source_rows):raise ValueError('sample checkpoint identity differs')
        sample_sources.append(dict(date=day,path=str(checkpoint),sha256=sha(checkpoint)))
        for row in source_rows:
            for group,values in row['w4']['forensic']['cancellation_samples'].items():
                for value in values:
                    period='preopen' if value['time'][11:19]<'09:30:00' else 'continuous'
                    key='|'.join((group,period,value['preceding_kind']))
                    item=dict(date=day,code=row['code'],**value)
                    sample_candidates[key]+=1
                    pool=samples.setdefault(key,[]);pool.append(item)
                    pool.sort(key=lambda v:hashlib.sha256(json.dumps(v,sort_keys=True).encode()).hexdigest())
                    del pool[20:]
        for key,n in summary['cancellation_counts'].items():
            group,period,kind,side,position=key.split('|')
            counts.append(dict(date=day,group=group,period=period,preceding_kind=kind,side=side,price_position=position,count=n))
        for group in ('same_timestamp_adjacent','same_timestamp_nonadjacent','within_one_second'):
            minute.extend(dict(date=day,group=group,second=i,count=summary['cancellation_first_minute'].get(group+'|'+str(i),0)) for i in range(60))
            continuous.extend(dict(date=day,group=group,second=i,count=summary['cancellation_continuous_second'].get(group+'|'+str(i),0)) for i in range(300))
        positive=Counter(summary['opening_after_cumulative'])
        zero=ROOT/'opening-zero'/f'{day}.jsonl.gz'
        if zero.exists():
            with gzip.open(zero,'rt') as stream:
                for l in stream:positive.update(json.loads(l)['counts'])
        openings.append(dict(date=day,after_cumulative=dict(positive)))
    target=ROOT/'report-tables';target.mkdir(exist_ok=True)
    for name,values in [('cancellation-cross',counts),('cancellation-0915-seconds',minute),('cancellation-0930-seconds',continuous)]:
        with (target/(name+'.csv')).open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(values[0]));writer.writeheader();writer.writerows(values)
    write(ROOT/'report-metrics.json',dict(clock_days=clocks,phase_distinct_keys=phases,phase_raw_rows=raw,opening_days=openings,
        phase_identity='identical Q1 projection rows coalesced; conflicting keys rejected; main complete-snapshot receipts remain authoritative',
        main_identity_sha256=sha(ROOT/'identity.json'),layered_analysis_sha256=sha(ROOT/'layered-analysis.json')))
    write(ROOT/'cancellation-samples.json',dict(samples=samples,candidate_counts=dict(sample_candidates),sources=sample_sources,
        sample_limit_per_group_period_preceding_kind=20,selection='lowest stable SHA256 of retained forensic examples; counts use complete day summaries'))
    print(json.dumps(dict(event='report_metrics_complete',clock_days=len(clocks),cross_rows=len(counts),minute_rows=len(minute))),flush=True)

if __name__=='__main__':main()
