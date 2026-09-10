#!/usr/bin/env python3
"""按日期等权汇总已验收日包的测量、相关性和重采样支持度证据。"""
from __future__ import annotations
import argparse
from pathlib import Path
import subprocess
import time
import numpy as np
import pandas as pd
from run_cancel_phase_prescreen import ROOT,read_json,write_json


def accumulate(state,frame,keys,metrics):
    values=frame.set_index(keys)[metrics]
    if values.index.has_duplicates:raise ValueError('duplicate daily research keys')
    sums=values.fillna(0.)
    counts=values.notna().astype(float)
    if state is None:return sums,counts
    return state[0].add(sums,fill_value=0.),state[1].add(counts,fill_value=0.)


def finish(states):
    total=None;frames=[]
    for year,(sums,counts) in sorted(states.items()):
        value=sums/counts.replace(0,np.nan)
        value=value.join(counts.add_suffix('_days')).reset_index();value['period']=year;frames.append(value)
        total=(sums,counts) if total is None else (total[0].add(sums,fill_value=0.),total[1].add(counts,fill_value=0.))
    sums,counts=total;value=(sums/counts.replace(0,np.nan)).join(counts.add_suffix('_days')).reset_index()
    value['period']='all';frames.append(value)
    return pd.concat(frames,ignore_index=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-root',type=Path,required=True);p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--expected-revision',required=True);a=p.parse_args();r=a.run_root
    if (r/'_SUCCESS').exists():raise ValueError('sealed result is immutable')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if head!=a.expected_revision or subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip():raise ValueError('research checkout mismatch')
    if not read_json(r/'acceptance/day_acceptance.json')['passed']:raise ValueError('day audit incomplete')
    started=time.monotonic();support={};correlations={};hist={};means=[];layers=[]
    for i,row in enumerate(read_json(r/'acceptance/day_inventory.json')):
        date=row['date'];year=date[:4];day=r/row['artifact_root']/'output'/('day='+date)
        frame=pd.read_parquet(day/'support_diagnostics.parquet')
        support[year]=accumulate(support.get(year),frame,['direction','descriptor','block_seconds','support_layer','factor_group'],
                                ['stocks','estimated','mean_se','mean_migration','mean_active_blocks'])
        frame=pd.read_parquet(day/'descriptor_correlations.parquet')
        correlations[year]=accumulate(correlations.get(year),frame,['direction','descriptor','reference'],['spearman'])
        for item in read_json(r/'acceptance/research'/f'{date}.json'):
            side=item['direction'];positive=item['positive_cancel_stocks'];event=np.asarray(item['event_histogram'])
            equal=np.asarray(item['stock_equal_histogram'])
            for period in (year,'all'):
                key=(side,period)
                if key not in hist:hist[key]=dict(event=np.zeros(len(event)),equal=np.zeros(len(equal)),days=0)
                if event.sum() and positive:
                    hist[key]['event']+=event/event.sum();hist[key]['equal']+=equal/positive;hist[key]['days']+=1
            means.append(dict(date=date,direction=side,**item['descriptor_means']))
            layers.append(dict(date=date,direction=side,stocks=item['stocks'],positive_cancel_stocks=positive,**item['support_counts']))
        if i%10==0:write_json(a.hot/'progress.json',dict(stage='research_evidence',completed_days=i+1,total=601))
    out=r/'review';finish(support).to_csv(out/'support_annual.csv',index=False)
    finish(correlations).to_csv(out/'descriptor_correlations_annual.csv',index=False)
    pd.DataFrame(means).to_csv(out/'descriptor_daily_means.csv',index=False)
    pd.DataFrame(layers).to_csv(out/'support_daily_counts.csv',index=False)
    rows=[]
    for (side,period),value in hist.items():
        for i,(event,equal) in enumerate(zip(value['event'],value['equal'])):
            rows.append(dict(direction=side,period=period,age_ms=1000+10*i,days=value['days'],event_weighted=event/value['days'],stock_equal=equal/value['days']))
    pd.DataFrame(rows).to_csv(out/'age_histogram_annual.csv',index=False)
    write_json(out/'research_collection.json',dict(passed=True,revision=head,days=601,seconds=time.monotonic()-started,weighting='date_equal; each daily histogram normalized before annual mean'))
    write_json(a.hot/'progress.json',dict(stage='research_collection_complete',days=601))


if __name__=='__main__':main()
