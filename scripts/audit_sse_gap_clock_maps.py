"""Compare retained six-day v2/v3 maps, R100 primary and R1s control."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.anchors.sse_reference import sha256
from algobench.sse_clock_gap_audit import audit_gap_maps


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inputs',type=Path,nargs='+',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--gap-seconds',type=float,default=.3);a=p.parse_args();started=time.perf_counter();days=[]
    if (a.output/'audit.json').exists():raise ValueError('distance audit already exists')
    for root in a.inputs:
        receipt=json.loads((root/'receipt.json').read_text())
        for name in ('target-points.parquet','reference.parquet'):
            path=root/name;items=[item for item in receipt['source_files'] if item['path']==str(path)]
            if len(items)!=1 or sha256(path)!=items[0]['sha256']:raise ValueError(f'changed input observations: {path}')
        tick=time.perf_counter()
        result=audit_gap_maps(pd.read_parquet(root/'target-points.parquet'),pd.read_parquet(root/'reference.parquet'),
            day=receipt['date'],gap_seconds=a.gap_seconds)
        if set(result['channels'])!=set('123456'):raise ValueError('six-channel coverage is required')
        result['seconds']=time.perf_counter()-tick;result['input_receipt']=str(root/'receipt.json');days.append(result)
        print(json.dumps(dict(date=result['date'],acceptance=result['acceptance'],seconds=result['seconds'])),flush=True)
    dates=[d['date'] for d in days]
    if len(dates)!=len(set(dates)):raise ValueError('duplicate day in audit')
    v3=all(d['acceptance']['v3_abcde_passed'] for d in days);v2=all(d['acceptance']['v2_abc_passed'] for d in days)
    result=dict(schema_version='sse-gap-node-distance-audit-v1',
        revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),days=days,
        adopted_mapping='v3' if v3 else 'v2' if v2 else None,query_count=0,seconds=time.perf_counter()-started)
    a.output.mkdir(parents=True,exist_ok=True)
    (a.output/'audit.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(json.dumps(dict(adopted_mapping=result['adopted_mapping'],seconds=result['seconds'])),flush=True)


if __name__=='__main__':main()
