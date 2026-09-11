import numpy as np
import pytest
from scipy import sparse
from scipy.sparse.csgraph import min_weight_full_bipartite_matching
from algobench.formal_sparse_assignment import rectangular_sparse_assignment


@pytest.mark.parametrize("maximize",[False,True])
@pytest.mark.parametrize("kind",["continuous","ties","adjacent","subnormal"])
def test_rectangular_search_matches_scipy_edges_and_objective(maximize,kind):
    rng = np.random.default_rng(195)
    choices = np.array([np.nextafter(0.,1.),.1,np.nextafter(.1,1.),.5,1.])
    for n in range(1,19):
        for repeat in range(12):
            right = int(rng.integers(1,35))
            values = rng.uniform(.01,1.,(n,right))
            if kind=="ties":values=np.round(values*4)/4+.25
            elif kind=="adjacent":values=rng.choice(choices[1:3],(n,right))
            elif kind=="subnormal":values=rng.choice(choices,(n,right))
            mask = rng.random((n,right)) < rng.uniform(.05,1.)
            rows,columns=np.nonzero(mask)
            graph=sparse.csr_matrix((np.r_[values[rows,columns],np.full(n,np.nextafter(0.,1.))],
                (np.r_[rows,np.arange(n)],np.r_[columns,right+np.arange(n)])),shape=(n,right+n))
            graph.sort_indices()
            before=graph.data.copy()
            expected=min_weight_full_bipartite_matching(graph,maximize=maximize)
            actual=rectangular_sparse_assignment(graph,maximize=maximize)
            np.testing.assert_array_equal(actual[0],expected[0])
            np.testing.assert_array_equal(actual[1],expected[1])
            np.testing.assert_array_equal(graph.data,before)


def test_rectangular_infeasibility_and_format_fail_closed():
    graph=sparse.csr_matrix([[1.,0.,0.],[2.,0.,0.]])
    with pytest.raises(ValueError,match="no full matching"):
        rectangular_sparse_assignment(graph)
    with pytest.raises(ValueError,match="more columns"):
        rectangular_sparse_assignment(sparse.eye(2,format="csr"))
    graph=sparse.csr_matrix(([0.],([0],[0])),shape=(1,2))
    with pytest.raises(ValueError,match="nonzero"):
        rectangular_sparse_assignment(graph)


@pytest.mark.parametrize("dtype", [np.int32, np.int64])
def test_column_workspace_preserves_ties_across_displaced_rows(dtype):
    from algobench.formal_sparse_assignment import _rectangular_assignment

    # Later rows displace earlier assignments across several equal-cost paths.
    graph = sparse.csr_matrix(np.array([
        [3., 3., 0., 0., 1., 0., 0.],
        [4., 0., 2., 0., 0., 1., 0.],
        [0., 4., 2., 0., 0., 0., 1.],
    ]))
    expected = min_weight_full_bipartite_matching(graph, maximize=True)[1]
    actual = _rectangular_assignment(graph.indptr.astype(dtype),
        graph.indices.astype(dtype), -graph.data, *graph.shape)
    np.testing.assert_array_equal(actual, expected)


def test_reached_column_search_preserves_repeated_augmenting_paths():
    n, right = 180, 4000
    rows = np.repeat(np.arange(n), 4)
    columns = np.column_stack([np.zeros(n, dtype=int), np.ones(n, dtype=int),
        np.full(n, 2), right+np.arange(n)]).ravel()
    values = np.column_stack([3.+np.arange(n)/10000, 2.+np.arange(n)/10000,
        1.+np.arange(n)/10000, np.full(n, np.nextafter(0., 1.))]).ravel()
    graph = sparse.csr_matrix((values, (rows, columns)), shape=(n, n+right))
    expected = min_weight_full_bipartite_matching(graph, maximize=True)
    actual = rectangular_sparse_assignment(graph, maximize=True)
    np.testing.assert_array_equal(actual[1], expected[1])


@pytest.mark.parametrize("maximize", [False, True])
@pytest.mark.parametrize("dtype", [np.int32, np.int64])
def test_dense_matching_preserves_long_displacement_paths(maximize, dtype):
    rng = np.random.default_rng(9122640)
    n, right = 101, 137
    for kind in ("continuous", "ties", "adjacent"):
        values = rng.uniform(.01, 1., (n, right))
        if kind == "ties":
            values = np.round(values * 3) / 3 + .25
        elif kind == "adjacent":
            values = rng.choice([.1, np.nextafter(.1, 0.), np.nextafter(.1, 1.)], (n, right))
        mask = rng.random((n, right)) < .8
        rows, columns = np.nonzero(mask)
        graph = sparse.csr_matrix((np.r_[values[rows, columns], np.full(n, np.nextafter(0., 1.))],
            (np.r_[rows, np.arange(n)], np.r_[columns, right + np.arange(n)])), shape=(n, right + n))
        graph.indices = graph.indices.astype(dtype)
        graph.indptr = graph.indptr.astype(dtype)
        expected = min_weight_full_bipartite_matching(graph, maximize=maximize)
        actual = rectangular_sparse_assignment(graph, maximize=maximize)
        np.testing.assert_array_equal(actual[1], expected[1])
