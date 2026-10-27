import math
from types import SimpleNamespace

import numpy as np
import pandas as pd

from algobench.formal_stock_score_matrix import component_scores, geometric_rows
from algobench.formal_scorers import _geometric_mean
from algobench.formal_primitives import sat


def test_whole_stock_cluster_columns_match_scalar_formulas_and_missingness():
    rng = np.random.default_rng(331)
    values = rng.uniform(0., 1., (1024, 7))
    values[:, 0] = rng.integers(1, 100, len(values))
    values[:6, 1] = [np.nan, np.inf, -1., 0., -0., np.nextafter(0., 1.)]
    frame = pd.DataFrame(values, columns=['node_count', 'edge_time_quality_mean', 'quantity_stability',
        'depth_consumption', 'completion_ratio', 'state_response', 'market_volume_alignment'])
    params = SimpleNamespace(theta_chain_length=4.)
    expected = []
    for row in frame.itertuples(index=False):
        length = sat(max(int(row.node_count)-1, 0), c=params.theta_chain_length)
        expected.append([length * _geometric_mean([row.edge_time_quality_mean, row.quantity_stability, row.depth_consumption]),
            length * _geometric_mean([row.edge_time_quality_mean, row.quantity_stability, row.completion_ratio])
                * (.5 + .5 * max(row.state_response, row.market_volume_alignment))])
    actual = component_scores(frame, 'cluster', params)
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=0., equal_nan=True)
    np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected))
    np.testing.assert_array_equal(actual.view(np.uint64), np.asarray(expected).view(np.uint64))
    assert component_scores(frame.iloc[:0], 'cluster', params).shape == (0, 2)


def test_whole_stock_chain_paths_keep_scalar_accumulation_order_and_empty_nan_rules():
    rng = np.random.default_rng(49)
    extra = [list(range(10, 10+size)) for size in (8, 19, 257)]
    paths = [[], [1], [1, 2, 3], [3, 2, 1], [4, 1], [5, 1], *extra]
    frame = pd.DataFrame(dict(order_ids=paths, completion_ratio=[.5]*len(paths),
        edge_quality_q20=[.7]*len(paths), node_count=list(map(len, paths))))
    marketability = {1:.1, 2:.8, 3:.3, 4:math.nan, 5:.0}
    marketability.update({i: float(value) for i,value in zip(range(10,267),rng.random(257))})
    params = SimpleNamespace(theta_chain_length=4., c_marketability_gain=.5)
    expected = []
    for row in frame.itertuples(index=False):
        path = [marketability.get(i, math.nan) for i in row.order_ids]
        if not path or any(math.isnan(v) for v in path):
            expected.append(math.nan)
            continue
        increase = sum(max(path[i]-path[i-1], 0.) for i in range(1, len(path)))
        expected.append(row.edge_quality_q20 * sat(max(row.node_count-1, 0), c=params.theta_chain_length)
            * _geometric_mean([1.-path[0], max(path[1:], default=path[0]),
                sat(increase, c=params.c_marketability_gain), row.completion_ratio]))
    actual = component_scores(frame, 'chain', params, marketability)
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=0., equal_nan=True)
    np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected))
    np.testing.assert_array_equal(actual.view(np.uint64), np.asarray(expected).view(np.uint64))
