"""Audit timestamp-adjacent sequence maps using retained server data only."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.sse_clock_audit import audit_event_distances
from algobench.sse_clock_runtime import FIELDS,TABLES


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',required=True)
    p.add_argument('--raw-root',type=Path,required=True)
    p.add_argument('--reference',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--channels',type=int,nargs='+')
    a=p.parse_args()
    started=time.perf_counter()
    parts=[]
    for table in TABLES:
        f=pd.read_parquet(a.raw_root/f'{table}.parquet',columns=list(FIELDS))
        if a.channels:
            f=f.loc[f.channel_no.isin(a.channels)]
        parts.append(f)
    raw=pd.concat(parts,ignore_index=True)
    reference=pd.read_parquet(a.reference,columns=list(FIELDS))
    read_seconds=time.perf_counter()-started
    result=audit_event_distances(raw,reference,day=a.date)
    result.update(revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        raw_root=str(a.raw_root),reference_path=str(a.reference),read_seconds=read_seconds,
        total_seconds=time.perf_counter()-started,query_count=0,raw_rows=len(raw))
    a.output.mkdir(parents=True,exist_ok=True)
    (a.output/'audit.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    rows=[]
    for channel,record in result['channels'].items():
        for group,value in record['groups'].items():
            rows.append(dict(channel=channel,group=group,pairs=value['pairs'],
                old_ratio=value['old_right_endpoint']['weighted_ratio'],new_ratio=value['sequence_map']['weighted_ratio']))
    pd.DataFrame(rows).to_csv(a.output/'ratios.csv',index=False)
    print(json.dumps(dict(rows=rows,acceptance=result['acceptance'],seconds=result['total_seconds'],query_count=0)),flush=True)


if __name__=='__main__': main()
