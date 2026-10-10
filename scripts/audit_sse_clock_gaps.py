"""Describe retained channel timestamp gaps and both reference integrals."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.sse_clock_gaps import diagnose_gaps
from algobench.anchors.sse_reference import sha256


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inputs',type=Path,nargs='+',required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();start=time.perf_counter();days=[]
    if (a.output/'gaps.json').exists():raise ValueError('gap audit already exists')
    for root in a.inputs:
        receipt=json.loads((root/'receipt.json').read_text())
        for name in ('target-points.parquet','reference.parquet'):
            path=root/name
            items=[item for item in receipt['source_files'] if item['path']==str(path)]
            if len(items)!=1 or sha256(path)!=items[0]['sha256']:
                raise ValueError(f'changed input observations: {path}')
        points=pd.read_parquet(root/'target-points.parquet');reference=pd.read_parquet(root/'reference.parquet')
        result=diagnose_gaps(points,reference,day=receipt['date']);result['input_receipt']=str(root/'receipt.json')
        days.append(result);print(json.dumps(dict(date=result['date'],channels=result['channels'])),flush=True)
    document=dict(schema_version='sse-channel-gap-audit-v1',revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        days=days,query_count=0,seconds=time.perf_counter()-start)
    a.output.mkdir(parents=True,exist_ok=True)
    (a.output/'gaps.json').write_text(json.dumps(document,indent=2,allow_nan=False)+'\n',encoding='utf-8')


if __name__=='__main__':main()
