"""Attribute original opening comparisons by first-frame phase and input scope."""
from collections import Counter,defaultdict
import gzip
import json
import os
from pathlib import Path
import runpy
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import write,sha
from audit_sse_native_certification_inputs import DATES
from certify_sse_native_replay_r3 import ROOT,R2,read_projection

def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('phase report audit requires wenjie')
    categories=Counter();samples=defaultdict(list);only=[];only_phases=Counter()
    for day in DATES:
        with gzip.open(ROOT/'receipts'/f'{day}.jsonl.gz','rt') as stream:rows={r['code']:r for r in map(json.loads,stream)}
        with gzip.open(R2/'receipts'/f'{day}.jsonl.gz','rt') as stream:prior={r['code']:r for r in map(json.loads,stream)}
        frame,errors=read_projection(ROOT,'q1',day)
        if errors:raise ValueError('phase input identity differs')
        frame=frame.drop_duplicates()
        if frame.duplicated(['code','mdtime']).any():raise ValueError('phase key values conflict')
        grouped={c:f.sort_values('mdtime',kind='stable') for c,f in frame.groupby('code',sort=False)}
        for code,row in rows.items():
            before=prior[code]['w4']['counts']
            n=before.get('auction_book_compared',0)-before.get('auction_book_equal',0)
            if n:
                available=grouped[code].loc[lambda f:f.mdtime.gt(92500000)&f.mdtime.lt(93000000)]
                if available.empty:raise ValueError('original mismatching opening has no Q1 frame')
                first=available.iloc[0];actual=row['w4']['forensic']['opening']['actual']
                key='phase_'+str(first.tradingphasecode)+('___actual_auction' if actual['trades'] else '___no_auction_trade')
                categories[key]+=n
                if len(samples[key])<20:samples[key].append(dict(date=day,code=code,mdtime=int(first.mdtime),
                    phase=str(first.tradingphasecode),actual_auction_trades=actual['trades'],actual_auction_volume=actual['volume'],
                    legacy_diagnostic=row['w4']['forensic']['opening']['legacy_comparison']))
            if not row['snapshot_only']:continue
            source=grouped[code];continuous=source.loc[source.mdtime.ge(93000000)]
            pre=source.loc[source.mdtime.lt(93000000)]
            only_phases.update(source.tradingphasecode.astype(str))
            b=c=False
            if len(pre):
                first=pre.iloc[0];high=pd.to_numeric(first.maxpx,errors='coerce');low=pd.to_numeric(first.minpx,errors='coerce')
                b=bool(pd.notna(high) and pd.notna(low) and (high<=0 or low<=0 or high<low))
                c=bool(pd.notna(high) and pd.notna(low) and high==low and high>0)
            only.append(dict(date=day,code=code,a_nonmodal_phase=bool(len(continuous) and continuous.tradingphasecode.astype(str).ne('3').any()),
                b_invalid_preopen_limits=b,c_equal_positive_preopen_limits=c,preopen_frame_missing=pre.empty,
                native_events=0,phase_values=sorted(source.tradingphasecode.astype(str).unique())))
    assert sum(categories.values())==4921
    write(ROOT/'phase-report-audit.json',dict(contract='first-opening-frame-phase-and-population-v1',
        opening_mismatch_categories=dict(categories),opening_samples=dict(samples),snapshot_only_stock_days=len(only),
        snapshot_only_phase_frames=dict(only_phases),snapshot_only_candidates={k:sum(r[k] for r in only) for k in
            ('a_nonmodal_phase','b_invalid_preopen_limits','c_equal_positive_preopen_limits')},snapshot_only_rows=only,
        source_main_identity_sha256=sha(ROOT/'identity.json'),q1_catalog_sha256=sha(ROOT/'q1/catalog.json'),
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        scope='metadata and signed receipts only; native replay and original diagnostic counts retained'))
    print(json.dumps(dict(opening=dict(categories),snapshot_only=len(only),candidates={k:sum(r[k] for r in only) for k in
        ('a_nonmodal_phase','b_invalid_preopen_limits','c_equal_positive_preopen_limits')})),flush=True)

if __name__=='__main__':main()
