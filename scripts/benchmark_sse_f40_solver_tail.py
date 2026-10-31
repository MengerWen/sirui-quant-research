"""用真实派生输入的单个完整小图诊断 F40 指派阶段，不输出整股因子。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

import _bootstrap
import numpy as np
import pandas as pd
import scipy
from scipy import sparse
from scipy.sparse.csgraph import min_weight_full_bipartite_matching
from algobench import formal_sparse_assignment as assignment
from algobench.formal_f40_stages import match_f40_sources
from algobench.formal_f40_cache import matching_identity
from algobench.formal_f40_execution import F40Execution,f40_execution
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.artifact_io import ObjectPublication,publish_file
from algobench.ml.artifacts import atomic_write_json


def scipy_assignment(first,columns,costs,nr,nc):
    graph=sparse.csr_matrix((costs,columns,first),shape=(nr,nc),copy=False)
    graph.indptr,graph.indices=first,columns
    rows,result=min_weight_full_bipartite_matching(graph)
    np.testing.assert_array_equal(rows,np.arange(nr))
    return result


def compare(first,columns,costs,nr,nc,*,repeats=2):
    calls={'numba':assignment._rectangular_assignment,'scipy':scipy_assignment}
    expected=None
    records=[]
    for repeat in range(repeats+1):
        for name in (('numba','scipy') if repeat%2==0 else ('scipy','numba')):
            start,cpu=time.perf_counter(),time.process_time()
            result=calls[name](first,columns,costs,nr,nc)
            measurement=dict(wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
            if expected is None:expected=result.copy()
            np.testing.assert_array_equal(result,expected)
            records.append(dict(backend=name,repeat=repeat,warmup=repeat==0,**measurement))
    return dict(input_arrays=[dict(dtype=str(value.dtype),shape=list(value.shape),
            sha256=hashlib.sha256(value.tobytes()).hexdigest()) for value in (first,columns,costs)],
        selected_columns_sha256=hashlib.sha256(expected.astype('<i8').tobytes()).hexdigest(),
        rows=nr,columns=nc,edges=len(costs),all_assignments_exact=True,records=records)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--nodes',type=int,choices=(500,1000,3000),default=3000)
    args=parser.parse_args()
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if revision!=args.expected_revision or subprocess.check_output(['git','diff','--name-only'],text=True).strip():
        raise ValueError('diagnostic source revision differs')
    args.hot.mkdir(exist_ok=True,parents=True)
    pub=ObjectPublication.for_path(args.manifest)
    manifest,manifest_sha=pub.read_json(args.manifest,with_sha256=True)
    frames={}
    import pyarrow.parquet as pq
    for name,row in manifest['members'].items():
        path=args.hot/(name+'.parquet')
        pub.stage_verified(row['path'],path,expected_sha256=row['sha256'],maximum_bytes=128*1024**2)
        frames[name]=pq.ParquetFile(path).read().to_pandas()
    params=StructuralCalibrationParameters(**manifest['parameters'])
    settings=F40Execution(stock=manifest['identity']['stock'],candidate_memory_bytes=0)
    if matching_identity(frames['episodes'],frames['orders'],params,manifest['raw_units_per_tick'],settings)!=manifest['identity']:
        raise ValueError('prepared F40 dependencies differ')
    day=manifest['identity']['stock'].split('/')[0]
    episodes=frames['episodes'].loc[lambda f:f.side.eq('S')&f.end_ts.ge(pd.Timestamp(day+' 09:30'))].iloc[:args.nodes]
    orders=frames['orders'].loc[lambda f:f.side.eq('S')&f.submit_ts.ge(episodes.end_ts.min())].iloc[:args.nodes]
    captured=[]
    original=assignment._rectangular_assignment
    def capture(*values):
        if not captured or len(values[2])>len(captured[0][2]):captured[:]=[values]
        return original(*values)
    started=time.perf_counter()
    with patch.object(assignment,'_rectangular_assignment',capture),f40_execution(settings):
        _,counts=match_f40_sources(episodes,orders,params,raw_units_per_tick=manifest['raw_units_per_tick'])
    if not captured:raise ValueError('selected real subgraph did not reach sparse assignment')
    first,columns,costs,nr,nc=captured[0]
    results=[compare(first.astype(dtype),columns.astype(dtype),costs,nr,nc) for dtype in (np.int32,np.int64)]
    result=dict(schema_version='sse-f40-solver-tail-diagnostic-v1',diagnostic=True,
        factor_production_accepted=False,revision=revision,prepared_manifest_sha256=manifest_sha,
        subset_identity=matching_identity(episodes,orders,params,manifest['raw_units_per_tick'],settings),
        episodes=len(episodes),orders=len(orders),counts=counts,results=results,
        scipy_version=scipy.__version__,numpy_version=np.__version__,wall_seconds=time.perf_counter()-started)
    local=args.hot/'result.json';atomic_write_json(local,result)
    digest=publish_file(local,args.output,object_publication=ObjectPublication.for_path(args.output),prepare_parent=False)
    print(json.dumps(dict(path=str(args.output),sha256=digest,all_assignments_exact=True,
        diagnostic=True,factor_production_accepted=False,results=results)),flush=True)


if __name__=='__main__':main()
