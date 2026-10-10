"""Compare every numeric panel column with exact values and identical NaNs."""
import argparse
import hashlib
import json
from pathlib import Path
import time
import numpy as np
import pandas as pd


def compare(reference, actual):
    keys=['date','code']
    frames=[]
    for f in (reference,actual):
        f=f.copy()
        f['date']=f.date.astype(str)
        f['code']=f.code.astype(str).str.zfill(6)
        if f.duplicated(keys).any():
            raise ValueError('duplicate stock-day keys')
        frames.append(f.set_index(keys).sort_index())
    a,b=frames
    if not a.index.equals(b.index):
        raise ValueError('stock-day keys differ')
    cols=[c for c in a if pd.api.types.is_numeric_dtype(a[c])]
    other=[c for c in b if pd.api.types.is_numeric_dtype(b[c])]
    if set(cols)!=set(other):
        raise ValueError(f'numeric columns differ: missing={set(cols)-set(other)}, extra={set(other)-set(cols)}')
    summary,mismatches=[],[]
    for c in cols:
        x,y=a[c].to_numpy(),b[c].to_numpy()
        nx,ny=pd.isna(x),pd.isna(y)
        equal=(nx&ny)|((~nx)&(~ny)&(x==y))
        summary.append(dict(column=c,stocks=len(x),equal=int(equal.sum()),nan_mismatch=int((nx!=ny).sum()),
            value_mismatch=int(((~equal)&(nx==ny)).sum()),reference_dtype=str(a[c].dtype),actual_dtype=str(b[c].dtype)))
        for i in np.flatnonzero(~equal):
            mismatches.append(dict(date=a.index[i][0],code=a.index[i][1],column=c,
                reference=str(x[i]),actual=str(y[i]),nan_mismatch=bool(nx[i]!=ny[i])))
    return pd.DataFrame(summary),pd.DataFrame(mismatches,columns=['date','code','column','reference','actual','nan_mismatch'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reference',type=Path,required=True)
    p.add_argument('--actual',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--expected-columns',type=int,default=2220)
    a=p.parse_args()
    start=time.perf_counter()
    left,right=pd.read_parquet(a.reference),pd.read_parquet(a.actual)
    columns,values=compare(left,right)
    a.output.mkdir(parents=True,exist_ok=True)
    columns.to_csv(a.output/'columns.csv',index=False)
    values.to_csv(a.output/'mismatches.csv',index=False)
    result=dict(reference=str(a.reference),actual=str(a.actual),stocks=len(left),numeric_columns=len(columns),
        expected_columns=a.expected_columns,equal_columns=int((columns.equal==len(left)).sum()),
        mismatch_cells=len(values),nan_mismatches=int(columns.nan_mismatch.sum()),
        diagnostic_columns=sum(c.startswith('diag__') for c in columns.column),
        exact=bool(len(columns)==a.expected_columns and values.empty),
        hashes={name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in [('reference',a.reference),('actual',a.actual)]},
        wall_seconds=time.perf_counter()-start)
    (a.output/'comparison.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result),flush=True)
    return 0 if result['exact'] else 1


if __name__=='__main__':
    raise SystemExit(main())
