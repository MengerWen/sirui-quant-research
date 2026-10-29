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
