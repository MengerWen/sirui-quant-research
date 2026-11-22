import os
import numpy as np
import pytest
from scipy import sparse

from algobench.formal_sparse_assignment import _rectangular_assignment
from algobench.formal_calibration_assignment_native import load_calibration_assignment


@pytest.fixture(scope='module')
def native():
    path=os.environ.get('SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD')
    if not path:
        pytest.skip('requires the frozen calibration assignment build')
    return load_calibration_assignment(path)


@pytest.mark.parametrize('dtype',[np.int32,np.int64])
def test_typed_csr_preserves_assignments_with_ties_sparse_axes_and_empty_rows(native,dtype):
    rng=np.random.default_rng(41239)
    for rows in range(19):
        columns=rows*2+3
        values=rng.integers(-4,5,size=(rows,columns)).astype(float)
        values[rng.random(values.shape)<.6]=0
        # Private dummy columns make every tested sparse graph feasible.
        if rows:
            values[np.arange(rows),columns-rows+np.arange(rows)]=1e-9
        graph=sparse.csr_matrix(values)
        first=graph.indptr.astype(dtype)
        indices=graph.indices.astype(dtype)
        expected=_rectangular_assignment(first,indices,graph.data,*graph.shape)
        actual=native.solve(first,indices,graph.data,*graph.shape)
        np.testing.assert_array_equal(actual,expected)


def test_native_assignment_reports_infeasible_graph(native):
    with pytest.raises(ValueError,match='no full matching'):
        native.solve(np.array([0,1,2],np.int32),np.array([0,0],np.int32),np.ones(2),2,3)


def test_default_assignment_discovery_and_reference_override(tmp_path, monkeypatch):
    from algobench import formal_calibration_assignment_native as module
    monkeypatch.setattr(module,'SOURCE',tmp_path/'因子/algobench/native/calibration_assignment.cpp')
    monkeypatch.delenv('SIRUI_F40_ASSIGNMENT_ENGINE',raising=False)
    assert module.preferred_assignment_build() is None
    installed=tmp_path/'.local-output/native/calibration-assignment/BUILD.json'
    installed.parent.mkdir(parents=True)
    installed.touch()
    assert module.preferred_assignment_build()==installed
    shared = installed.parent.with_name('calibration-assignment-v2')/'BUILD.json'
    shared.parent.mkdir()
    shared.touch()
    assert module.preferred_assignment_build()==shared
    monkeypatch.setenv('SIRUI_F40_ASSIGNMENT_ENGINE','python')
    assert module.preferred_assignment_build() is None
    with pytest.raises(ValueError):
        module.preferred_assignment_build(installed)


@pytest.mark.parametrize("dtype", [np.int32, np.int64])
def test_f40_borrowed_csr_matches_materialized_objective_and_ties(native, dtype):
    from algobench import formal_f40_streaming as stream
    rng = np.random.default_rng(4358)
    for size in (1, 2, 7, 35, 67):
        weights = rng.choice([0., .2, np.nextafter(.2, 1.), .9], size=(size, size+3))
        weights[0] = 0.
        local = sparse.csr_matrix(weights)
        graph = sparse.csr_matrix((local.data.copy(), local.indices+6, local.indptr),
                                  shape=(size, size+9))
        graph.indices = graph.indices.astype(dtype)
        graph.indptr = graph.indptr.astype(dtype)
        before = graph.data.view(np.uint64).copy()
        expected = stream._solve_component(graph, .1, False, 6, size+3)[1]
        np.testing.assert_array_equal(native.solve_f40(graph,.1,6,size+3), expected)
        np.testing.assert_array_equal(graph.data.view(np.uint64), before)


def test_free_endpoint_bound_preserves_large_tied_component(native):
    if not native.shared_f40:
        pytest.skip("requires the shared F40 assignment build")
    size, degree, origin = 4096, 512, 9
    first = np.arange(size+1, dtype=np.int32)*degree
    centers = np.minimum(np.arange(size), size-degree)
    columns = (centers[:,None]+np.arange(degree, dtype=np.int32)+origin).astype(np.int32)
    weights = np.full((size,degree), .25)
    idx = np.arange(size)
    weights[idx,idx-centers] = 1.
    weights[::2,1] = 1.
    graph = sparse.csr_matrix((weights.ravel(),columns.ravel(),first),shape=(size,size+origin))
    reference = native._solve('calibration_f40_assignment', graph.indptr, graph.indices, graph.data,
                              size, size*2, origin, .1)
    np.testing.assert_array_equal(native.solve_f40(graph,.1,origin,size), reference)


def test_f40_borrowed_csr_preserves_zero_cost_rejection(native):
    graph = sparse.csr_matrix([[.2, .8], [0., .6]])
    with pytest.raises(ValueError, match="nonzero"):
        native.solve_f40(graph, .2, 0, 2)


def test_shared_wrapper_uses_typed_assignment_and_restores_python_context(native,monkeypatch):
    from algobench import formal_sparse_assignment as assignment
    from algobench.formal_pair_native import current_pair_native_execution
    from algobench.formal_calibration_assignment_native import (
        calibration_assignment_execution,current_calibration_assignment,
    )
    graph=sparse.csr_matrix([[2.,1.,0.],[2.,3.,1.]])
    expected=assignment.rectangular_sparse_assignment(graph,maximize=True)
    def reference(*args):
        raise AssertionError('Python reference selected')
    monkeypatch.setattr(assignment,'_rectangular_assignment',reference)
    with calibration_assignment_execution(os.environ['SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD']):
        assert not current_pair_native_execution().enabled
        actual=assignment.rectangular_sparse_assignment(graph,maximize=True)
        for left,right in zip(expected,actual):np.testing.assert_array_equal(left,right)
    assert current_calibration_assignment() is None
    with pytest.raises(AssertionError,match='Python reference selected'):
        assignment.rectangular_sparse_assignment(graph,maximize=True)
