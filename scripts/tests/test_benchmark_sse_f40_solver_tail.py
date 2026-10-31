import numpy as np
from scipy import sparse
from benchmark_sse_f40_solver_tail import compare


def test_real_solver_comparison_preserves_ties_and_int64_coordinates():
    graph=sparse.csr_matrix([[3.,3.,0.,1.,0.],[4.,0.,2.,0.,1.]])
    result=compare(graph.indptr.astype(np.int64),graph.indices.astype(np.int64),-graph.data,*graph.shape,repeats=1)
    assert result['all_assignments_exact']
    assert len(result['records'])==4
    assert result['input_arrays'][0]['dtype']=='int64'
