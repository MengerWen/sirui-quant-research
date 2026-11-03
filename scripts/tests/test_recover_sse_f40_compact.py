import numpy as np
import pytest
from scipy import sparse

import recover_sse_f40_compact as compact
import recover_sse_stock_f40 as recovery


@pytest.mark.parametrize('seed,tied,offset',[(1,False,0),(2,False,7),(3,True,0),(4,True,5)])
def test_compact_assignment_preserves_exact_selected_nodes_and_source_weights(seed,tied,offset):
    rng=np.random.default_rng(seed);weights=rng.uniform(.2,1.,(24,35))
    if tied:weights[:]=.8
    weights[rng.random(weights.shape)<.65]=0
    local=sparse.csr_matrix(weights)
    graph=sparse.csr_matrix((local.data,local.indices+offset,local.indptr),shape=(24,35+offset))
    original=graph.data.copy()
    expected=compact._STANDARD_SOLVE(graph,.1,False,offset,35)
    actual=compact.solve_component(graph,.1,False,offset,35)
    for left,right in zip(actual,expected,strict=True):np.testing.assert_array_equal(left,right)
    np.testing.assert_array_equal(graph.data.view(np.uint64),original.view(np.uint64))


def test_cost_storage_reaches_solver_with_the_legacy_negative_float_bits(monkeypatch):
    graph=sparse.csr_matrix(np.array([[.2,.2,0.],[0.,.5,.8]]))
    size=graph.nnz+graph.shape[0];ptr=graph.indptr+np.arange(3)
    indices=np.empty(size,dtype=np.int32);values=np.empty(size)
    compact.streaming._objective_data(graph.indptr,graph.indices,graph.data,3,.1,ptr,indices,values)
    expected=(-values).view(np.uint64)
    solver=compact.streaming.rectangular_sparse_assignment
    def check(objective,*,maximize):
        assert maximize is False
        np.testing.assert_array_equal(objective.data.view(np.uint64),expected)
        return solver(objective,maximize=maximize)
    monkeypatch.setattr(compact.streaming,'rectangular_sparse_assignment',check)
    compact.solve_component(graph,.1,False)


def test_large_fixed_graph_has_a_bounded_compact_memory_plan():
    standard,workers=recovery.memory_plan(2866260042)
    compact_peak,compact_workers=recovery.memory_plan(2866260042,'inplace_costs')
    assert standard>=100*1024**3 and workers==1
    assert compact_peak<100*1024**3 and compact_workers==16
