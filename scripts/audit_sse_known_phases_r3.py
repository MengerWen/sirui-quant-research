"""Known-case phase facts, observable exclusion candidates and matched controls."""
from collections import Counter
import gzip
import json
import math
import os
from pathlib import Path
import runpy
import subprocess

os.environ['PYTHONDONTWRITEBYTECODE']='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import sha,write
from audit_sse_native_certification_inputs import DATES,read_verified,remove_restored
from scan_sse_matching_timestamps_r3 import ROOT,HOT,REPO,KNOWN
from certify_sse_native_replay_r3 import R2,read_projection,old_receipts
from sse_certification_r2_independent import parse_queue
from sse_certification_r3_external import has_queue
from sse_certification_r3_policy import report_state


def latest(day):
    catalog=json.loads((R2/'supplement/catalog.json').read_text())
    parts=[]
    for item in catalog['pages']:
        if item['date']==day and item['label']=='continuous':
            if sha(item['path'])!=item['sha256']:
                raise ValueError('r2 supplement identity differs')
            frame=pd.read_parquet(item['path'])
            frame['lastpx']=pd.to_numeric(frame.lastpx,errors='coerce')
            parts.append(frame)
    return pd.concat(parts,ignore_index=True)


def layer_counts(rows):
    return dict(stock_days=len(rows),unusable=sum(r.get('unusable',False) for r in rows),
        w1_differing_stock_days=sum(any(r['w1_differences'].values()) for r in rows),
        w2_violating_stock_days=sum(any(r['w2'].values()) for r in rows),
        w3_differing_stock_days=sum(any(r['w3_differences'].values()) for r in rows),
        w5_differing_stock_days=sum(any(r['w5_differences'].values()) for r in rows),
        existence_failed_stock_days=sum(r['w4']['counts'].get('existence_equal',0)<r['w4']['counts'].get('existence_compared',0) for r in rows),
        monotone_failed_stock_days=sum(not r['w4']['monotone']['path_exists'] for r in rows))


def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('known-phase audit requires wenjie')
    audit=json.loads((REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json').read_text())
    modes=Counter()
    q1={}
    for day in DATES:
        frame,errors=read_projection(ROOT,'q1',day)
        q1[day]=frame.drop_duplicates()
        normal=frame.loc[frame.mdtime.ge(93000000) & ~frame.code.isin([c for d,c in KNOWN if d==day])]
        modes.update(normal.tradingphasecode.astype(str))
    continuous_code=modes.most_common(1)[0][0]
    candidates={name:[] for name in ('a_nonmodal_phase','b_invalid_preopen_limits','c_equal_positive_preopen_limits')}
    case_outputs=[]
    all_records={}
    flags=[]
    HOT.mkdir(exist_ok=True)
    for day in DATES:
        with gzip.open(ROOT/'receipts'/f'{day}.jsonl.gz','rt') as stream:
            records=[json.loads(line) for line in stream]
        native={r['code']:dict(r,**report_state(r)) for r in records if not r['snapshot_only']}
        all_records.update({(day,c):r for c,r in native.items()})
        for code,frame in q1[day].groupby('code',sort=False):
            if code not in native:
                continue
            continuous=frame.loc[frame.mdtime.ge(93000000)]
            pre=frame.loc[frame.mdtime.lt(93000000)].sort_values('mdtime',kind='stable')
            a=bool(len(continuous) and continuous.tradingphasecode.astype(str).ne(continuous_code).any())
            b=c=False
            if len(pre):
                first=pre.iloc[0]
                high=pd.to_numeric(first.maxpx,errors='coerce')
                low=pd.to_numeric(first.minpx,errors='coerce')
                b=bool(pd.notna(high) and pd.notna(low) and (high<=0 or low<=0 or high<low))
                c=bool(pd.notna(high) and pd.notna(low) and high==low and high>0)
            row=dict(date=day,code=code,a_nonmodal_phase=a,b_invalid_preopen_limits=b,
                c_equal_positive_preopen_limits=c,preopen_frame_missing=pre.empty,
                continuous_phase_values=sorted(continuous.tradingphasecode.astype(str).unique()))
            flags.append(row)
            for name in candidates:
                if row[name]:
                    candidates[name].append((day,code))
        targets=[c for d,c in KNOWN if d==day]
        if not targets:
            continue
        queue_projection,queue_errors=read_projection(ROOT,'q2',day)
        external=latest(day)
        price=external.groupby('code').lastpx.median()
        prior=old_receipts(day)
        selected=set(targets)
        controls={}
        for code in targets:
            base=float(price.get(code,0))
            activity=prior[code]['source_trade_count']
            distances=[]
            for candidate,row in prior.items():
                px=float(price.get(candidate,0))
                if candidate in targets or px<=0 or base<=0 or row['snapshot_only']:
                    continue
                score=abs(math.log(px/base))+abs(math.log((row['source_trade_count']+1)/(activity+1)))
                distances.append(dict(code=candidate,median_last_price_tick=px,source_trade_count=row['source_trade_count'],distance=score))
            controls[code]=sorted(distances,key=lambda r:(r['distance'],r['code']))[:8]
            selected.update(r['code'] for r in controls[code])
        parts=[]
        depth_columns=['code','mdtime','numtrades','totalvolumetrade','buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue']
        for item in audit['pages']:
            if item['date']!=day or item['table']!='snapshot':
                continue
            path,method=read_verified(item,HOT)
            frame=pd.read_parquet(path)
            frame['code']=frame.nescsecurityid.astype(str).str.slice(0,6)
            parts.append(frame.loc[frame.code.isin(selected),depth_columns])
            if method=='verified_object_restore':
                remove_restored(path,item,HOT)
        for item in json.loads((R2/'supplement/catalog.json').read_text())['pages']:
            if item['date']==day and item['label']=='auction':
                if sha(item['path'])!=item['sha256']:
                    raise ValueError('r2 opening supplement identity differs')
                frame=pd.read_parquet(item['path'])
                parts.append(frame.loc[frame.code.isin(selected),depth_columns])
        snapshots=pd.concat(parts,ignore_index=True).drop_duplicates()
        snapshots['mdtime']=pd.to_numeric(snapshots.mdtime).astype('int64')
        metadata=q1[day]
        metadata=metadata.loc[~metadata.duplicated(['code','mdtime'],keep=False)]
        snapshots=snapshots.merge(metadata,on=['code','mdtime'],how='left',validate='many_to_one')
        for code in targets:
            frames=[]
            for candidate in [code]+[r['code'] for r in controls[code]]:
                subset=snapshots.loc[snapshots.code.eq(candidate)].sort_values('mdtime',kind='stable')
                previous=None
                for row in subset.to_dict('records'):
                    bid=next(iter(parse_queue(row['buypricequeue'])),0)
                    ask=next(iter(parse_queue(row['sellpricequeue'])),0)
                    bq=next(iter(parse_queue(row['buyorderqtyqueue'])),0)
                    aq=next(iter(parse_queue(row['sellorderqtyqueue'])),0)
                    n,v=int(row['numtrades']),int(row['totalvolumetrade'])
                    frames.append(dict(code=candidate,mdtime=int(row['mdtime']),tradingphasecode=row.get('tradingphasecode'),
                        maxpx=row.get('maxpx'),minpx=row.get('minpx'),bid_price_tick=bid,ask_price_tick=ask,
                        bid_volume=bq,ask_volume=aq,
                        cumulative_count=n,cumulative_volume=v,locked=bid>0 and bid==ask,crossed=bid>ask>0,
                        cumulative_unchanged=previous==(n,v)))
                    previous=(n,v)
            queue_rows=queue_projection.loc[queue_projection.code.eq(code)] if len(queue_projection) else pd.DataFrame()
            case_outputs.append(dict(date=day,code=code,controls=controls[code],frames=frames,
                queue_source_rows=len(queue_rows),queue_complete_field_rows=sum(has_queue(row) for row in queue_rows.to_dict('records')),
                queue_input_errors=queue_errors,queue_diagnostic=native[code]['w4']['queue_candidate_matches'],
                source_trade_count=prior[code]['source_trade_count'],median_last_price_tick=float(price.get(code,0))))
    result={}
    for name,identities in candidates.items():
        covered=[dict(date=d,code=c) for d,c in sorted(set(identities)&KNOWN)]
        extra=[key for key in identities if key not in KNOWN]
        result[name]=dict(excluded_stock_days=len(identities),known_covered=covered,
            additional_excluded_stock_days=len(extra),additional_layers=layer_counts([all_records[key] for key in extra]),
            all_excluded_layers=layer_counts([all_records[key] for key in identities]))
    write(ROOT/'known-phases.json',dict(continuous_main_code=continuous_code,phase_code_counts=dict(modes),
        candidates=result,cases=case_outputs,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        q1_catalog_sha256=sha(ROOT/'q1/catalog.json'),main_identity_sha256=sha(ROOT/'identity.json'),
        phase_semantics='data-derived modal code; semantic claims require the reported stage/time/quote evidence'))
    (ROOT/'known-phase-flags.jsonl.gz').write_bytes(gzip.compress(
        ('\n'.join(json.dumps(r) for r in flags)+'\n').encode(),mtime=0))
    print(json.dumps(dict(continuous_main_code=continuous_code,candidates=result)),flush=True)


if __name__=='__main__':
    main()
