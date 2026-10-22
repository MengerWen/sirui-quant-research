"""Reconcile the full-channel timestamp proof to the registered A-share pool."""
import json
import os
from pathlib import Path
import runpy

os.environ['PYTHONDONTWRITEBYTECODE']='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import sha,write
from audit_sse_native_certification_inputs import read_verified,remove_restored,CacheIntegrityError,DATES
from scan_sse_matching_timestamps_r3 import ROOT,HOT,REPO,SCAN_COLUMNS,compact_tables,scan


def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('scope reconciliation requires wenjie')
    audit_path=REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path)!='1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise CacheIntegrityError('input admission identity differs')
    audit=json.loads(audit_path.read_text())
    full=json.loads((ROOT/'closure/matching-summary.json').read_text())
    manifests=[]
    for item in audit['manifests']:
        if sha(item['path'])!=item['sha256']:
            raise ValueError('registered cache manifest differs')
        manifests.append(json.loads(Path(item['path']).read_text()))
    days=[]
    HOT.mkdir(exist_ok=True)
    for day in DATES:
        frames=[]
        for table in ('order','trade','cancel'):
            parts=[]
            for manifest in manifests:
                if manifest['date']!=day or table not in Path(manifest['files'][0]['path']).name:
                    continue
                for item in manifest['files']:
                    lo,hi=item['code_range']
                    if hi<'689000' or lo>'689999':
                        continue
                    source,method=read_verified(item,HOT)
                    frame=pd.read_parquet(source,columns=list(SCAN_COLUMNS[table]))
                    codes=frame.code.astype('string').str.slice(0,6)
                    parts.append(frame.loc[codes.str.startswith('689')])
                    if method=='verified_object_restore':
                        remove_restored(source,item,HOT)
            frames.append(pd.concat(parts,ignore_index=True) if parts else pd.DataFrame(columns=SCAN_COLUMNS[table]))
        events=compact_tables(frames,day)
        excluded=scan(events,day)
        previous=next(r for r in full['days'] if r['date']==day)
        corrected={k:int(previous['counts'].get(k,0))-int(excluded['counts'].get(k,0))
                   for k in set(previous['counts'])|set(excluded['counts'])}
        days.append(dict(date=day,excluded_codes=sorted(events.code.unique()),
            excluded_counts=excluded['counts'],counts=corrected,
            excluded_timestamp_exceptions=excluded['counts']['timestamp_exceptions']))
    counts={k:sum(r['counts'].get(k,0) for r in days) for k in set().union(*(set(r['counts']) for r in days))}
    write(ROOT/'closure/matching-A-share-summary.json',dict(days=days,counts=counts,
        prediction_A=counts['timestamp_exceptions_outside_known']==0,
        original_full_channel_receipt_sha256=sha(ROOT/'closure/matching-summary.json'),
        selected_closure_contract=full['selected_closure_contract'],
        excluded_events=sum(r['excluded_counts']['canonical_events'] for r in days)))
    print(json.dumps(dict(counts=counts,excluded_events=sum(r['excluded_counts']['canonical_events'] for r in days))),flush=True)


if __name__=='__main__':
    main()
