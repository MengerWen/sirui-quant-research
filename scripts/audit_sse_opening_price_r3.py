"""Apply the published minimum-quote rounding rule to retained opening facts."""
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
from certify_sse_native_replay_r3 import ROOT,R2,read_projection,merge_projection
from sse_certification_r2_external import snapshot_signature

def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('opening price audit requires wenjie')
    catalog_path=R2/'supplement/catalog.json';catalog=json.loads(catalog_path.read_text())
    prior=json.loads((ROOT/'layered-analysis.json').read_text())
    selected={(r['date'],r['code']):r for group in prior['r2_opening_mismatch_examples'].values() for r in group}
    total=Counter();days=[];samples=[];examples=[];price_samples=[]
    for day in DATES:
        with gzip.open(ROOT/'receipts'/f'{day}.jsonl.gz','rt') as stream:receipts=[json.loads(l) for l in stream]
        lookup={r['code']:r for r in receipts}
        parts=[]
        for item in catalog['pages']:
            if item['date']==day and item['label']=='auction':
                if sha(item['path'])!=item['sha256']:raise ValueError('opening snapshot input identity differs')
                parts.append(pd.read_parquet(item['path']))
        frames=pd.concat(parts,ignore_index=True).drop_duplicates()
        projection,errors=read_projection(ROOT,'q1',day)
        metadata=projection.loc[projection.mdtime.lt(93000000)]
        phase={c:f for c,f in metadata.groupby('code',sort=False)}
        count=Counter()
        for code,frame in frames.groupby('code',sort=False):
            source=lookup[code];opening=source['w4']['forensic']['opening'];calculation=opening['calculated']
            rounded=None if calculation is None or calculation['price'] is None else ((calculation['price']+50)//100)*100
            if opening['actual_comparable']:
                count['actual_compared']+=1
                count['actual_price_equal']+=opening['actual']['prices']==[rounded]
                count['actual_volume_equal']+=opening['actual']['volume']==calculation['volume']
                count['raw_midpoint_price_equal']+=opening['actual_price_equal']
                if opening['actual']['prices']!=[calculation['price']] and len(price_samples)<50:
                    price_samples.append(dict(date=day,code=code,midpoint=calculation['price'],rounded_price=rounded,actual=opening['actual']['prices']))
            aligned,alignment=merge_projection(frame,phase.get(code,pd.DataFrame()),day)
            virtual=aligned.loc[pd.to_numeric(aligned.mdtime).eq(92500000) & aligned.tradingphasecode.astype(str).eq('1')]
            count['virtual_frames']+=len(virtual)
            count['snapshot_only_virtual_frames' if source['snapshot_only'] else 'native_virtual_frames']+=len(virtual)
            for row in virtual.to_dict('records'):
                if rounded is None:
                    count['virtual_calculation_unavailable']+=1
                    count['snapshot_only_virtual_unavailable' if source['snapshot_only'] else 'native_virtual_unavailable']+=1
                    continue
                sig=snapshot_signature(row)
                pe=sig[0][0]==sig[2][0]==rounded
                ve=sig[1][0]==sig[3][0]==calculation['volume']
                count['virtual_compared']+=1;count['virtual_price_equal']+=pe;count['virtual_volume_equal']+=ve
                if not (pe and ve) and len(samples)<30:
                    samples.append(dict(date=day,code=code,mdtime=int(row['mdtime']),phase=str(row['tradingphasecode']),
                        calculated_price=rounded,calculated_volume=calculation['volume'],actual=opening['actual'],
                        virtual_bid=sig[0][0],virtual_ask=sig[2][0],virtual_bid_volume=sig[1][0],virtual_ask_volume=sig[3][0],
                        price_equal=pe,volume_equal=ve))
            if (day,code) in selected:
                after=aligned.loc[pd.to_numeric(aligned.mdtime).gt(92500000)].sort_values('mdtime',kind='stable')
                if len(after):
                    row=after.iloc[0];sig=snapshot_signature(row)
                    examples.append(dict(selected[(day,code)],first_after_mdtime=int(row.mdtime),phase=row.get('tradingphasecode'),
                        cumulative_count=int(row.numtrades),cumulative_volume=int(row.totalvolumetrade),lastpx=int(row.lastpx),
                        bid=sig[0][0],ask=sig[2][0],bid_volume=sig[1][0],ask_volume=sig[3][0]))
        days.append(dict(date=day,counts=dict(count),projection_errors=errors));total.update(count)
    write(ROOT/'opening-rule-audit.json',dict(contract='sse-auction-maximum-volume-minimum-unmatched-midpoint-quote-rounding-v1',
        rule_articles=['2023 3.5.2','2023 3.5.4'],
        effective_scope='all thirteen source dates precede the 2026 edition effective date 2026-07-06',counts=dict(total),days=days,
        virtual_mismatch_samples=samples,raw_midpoint_difference_samples=price_samples,legacy_examples=examples,
        main_receipt_identity_sha256=sha(ROOT/'identity.json'),r2_catalog_sha256=sha(catalog_path),
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        scientific_scope='scalar opening-price rounding and source virtual-frame comparisons; no event replay or production/factor changes'))
    print(json.dumps(dict(event='opening_rule_complete',counts=dict(total))),flush=True)

if __name__=='__main__':main()
