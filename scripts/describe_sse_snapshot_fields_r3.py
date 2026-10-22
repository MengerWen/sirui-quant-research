"""Describe Q1 times/phases and align keys before choosing the registered clock."""
import json
import os
from pathlib import Path
import runpy

os.environ['PYTHONDONTWRITEBYTECODE']='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import sha,write
from audit_sse_native_certification_inputs import DATES
from scan_sse_matching_timestamps_r3 import ROOT
from certify_sse_native_replay_r3 import R2,read_projection
from sse_certification_r3_external import describe_times


def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('snapshot field description requires wenjie')
    catalog_path=R2/'supplement/catalog.json'
    catalog=json.loads(catalog_path.read_text())
    descriptions=[]
    days=[]
    for day in DATES:
        frame,errors=read_projection(ROOT,'q1',day)
        if frame.empty:
            days.append(dict(date=day,errors=errors,status='blocked_q1'))
            continue
        parts=[]
        for item in catalog['pages']:
            if item['date']!=day:
                continue
            if sha(item['path'])!=item['sha256']:
                errors.append(dict(path=item['path'],reason='r2_supplement_hash_changed'))
                continue
            parts.append(pd.read_parquet(item['path'],columns=['code','mdtime']))
        previous=pd.concat(parts,ignore_index=True)
        previous['mdtime']=pd.to_numeric(previous.mdtime).astype('int64')
        distinct=frame.drop_duplicates()
        ambiguous=distinct.duplicated(['code','mdtime'],keep=False)
        usable=distinct.loc[~ambiguous]
        joined=previous.drop_duplicates().merge(usable[['code','mdtime']],on=['code','mdtime'],how='outer',indicator=True)
        phases=[]
        for code,group in frame.groupby('tradingphasecode',dropna=False):
            phases.append(dict(code=str(code),rows=len(group),first_mdtime=int(group.mdtime.min()),last_mdtime=int(group.mdtime.max()),
                preopen_rows=int(group.mdtime.lt(93000000).sum()),continuous_clock_rows=int(group.mdtime.ge(93000000).sum())))
        result=dict(date=day,q1_rows=len(frame),q1_exact_duplicate_rows=len(frame)-len(distinct),
            q1_duplicate_key_rows=int(ambiguous.sum()),q1_duplicate_keys=len(distinct.loc[ambiguous,['code','mdtime']].drop_duplicates()),
            r2_rows=len(previous),r2_duplicate_keys=int(previous.duplicated(['code','mdtime']).sum()),
            matching_keys=int(joined._merge.eq('both').sum()),q1_missing_keys=int(joined._merge.eq('left_only').sum()),
            q1_extra_keys=int(joined._merge.eq('right_only').sum()),phases=phases,errors=errors,
            raw_samples=frame.head(3).to_dict('records'))
        days.append(result)
        if day in ('2024-01-02','2025-07-01','2026-06-30'):
            descriptions.append(describe_times(frame,day))
        print(json.dumps({k:v for k,v in result.items() if k not in ('raw_samples','phases')}),flush=True)
    subsecond=any(r['fields']['exchangetime']['has_registered_subsecond_information'] for r in descriptions)
    write(ROOT/'time-policy.json',dict(has_registered_subsecond_information=subsecond,
        primary='exchangetime_point_holdout' if subsecond else 'cumulative_existence_monotone_second_window',
        registered_rule='nonzero exchange milliseconds and multiple exchange values within one security/mdtime second',
        descriptions=descriptions,q1_catalog_sha256=sha(ROOT/'q1/catalog.json'),
        r2_supplement_catalog_sha256=sha(catalog_path)))
    write(ROOT/'q1-alignment-and-phases.json',dict(days=days))


if __name__=='__main__':
    main()
