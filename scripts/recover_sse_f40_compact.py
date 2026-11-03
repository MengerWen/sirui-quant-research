"""复用F40原始成本与求解器，在目标数组内取负以降低精确匹配峰值。"""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
import numpy as np
from scipy import sparse
from algobench import formal_f40_streaming as streaming
import run_sse_public340_factor_production as production

_STANDARD_SOLVE=streaming._solve_component


def solve_component(graph,penalty,allow_dense,column_offset=0,column_count=None):
    if allow_dense:return _STANDARD_SOLVE(graph,penalty,True,column_offset,column_count)
    started=time.perf_counter();left_count,right_count=graph.shape
    if column_count is not None:right_count=column_count
    size=graph.nnz+left_count
    dtype=np.int32 if max(size,left_count+right_count)<=np.iinfo(np.int32).max else np.int64
    indptr=graph.indptr.astype(dtype)+np.arange(left_count+1,dtype=dtype)
    indices=np.empty(size,dtype=dtype);values=np.empty(size,dtype=np.float64)
    streaming._objective_data(graph.indptr,graph.indices,graph.data,right_count,penalty,
        indptr,indices,values,column_offset)
    objective=sparse.csr_matrix((values,indices,indptr),shape=(left_count,left_count+right_count),copy=False)
    # 目标矩阵不再被正成本消费；原权重图仍用于回读最终选边的W。
    np.negative(objective.data,out=objective.data)
    solver_started=time.perf_counter()
    result=streaming.rectangular_sparse_assignment(objective,maximize=False)
    if graph.nnz>=streaming._OBSERVATION_MIN_EDGES:
        streaming._observe('component_solver',edges=graph.nnz,left_nodes=left_count,right_nodes=right_count,
            dense=False,objective_build_seconds=solver_started-started,
            solver_seconds=time.perf_counter()-solver_started,inplace_costs=True)
    return result


def recovery_module():
    path=Path(__file__).with_name('recover_sse_stock_f40.py')
    spec=importlib.util.spec_from_file_location('_sse_f40_recovery_bundle',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def main():
    recovery=recovery_module();parser=recovery.parser()
    parser.add_argument('--helper-revision',required=True)
    args=parser.parse_args();production.revision(args.expected_revision)
    for name in ('recover_sse_f40_compact.py','recover_sse_stock_f40.py'):
        raw=subprocess.check_output(['git','show',args.helper_revision+':scripts/'+name],cwd=production.ROOT)
        if hashlib.sha256(raw).digest()!=hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest():
            raise ValueError('F40精确匹配入口与已发布Git对象不一致')
    with patch.object(streaming,'_solve_component',solve_component):
        return recovery.recover(args,memory_profile='inplace_costs',operation_revision=args.helper_revision)


if __name__=='__main__':main()
