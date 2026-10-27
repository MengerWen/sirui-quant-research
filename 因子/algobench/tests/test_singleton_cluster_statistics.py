from copy import deepcopy
import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_chains import _aggressive_cluster_statistics, AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT
from algobench.formal_primitives import sat
from test_aggressive_clusters_v2 import node


@pytest.mark.parametrize('quantity', [100., -0., 0., -1., np.nan, np.inf])
@pytest.mark.parametrize('depth', [1000., 0., np.nan, np.inf])
def test_singleton_statistics_match_numpy_reductions_bitwise(quantity, depth):
    row = node(1, qty=quantity)
    row['opponent_depth_topn_pre'] = depth
    result = _aggressive_cluster_statistics([deepcopy(row)], [[0]], {}, qty_scale=1., depth_scale=1.,
        schema_version=AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT)
    actual = result.clusters.iloc[0]
    quantities = np.array([quantity], dtype='float64')
    valid = quantities[np.isfinite(quantities) & (quantities > 0)]
    total = float(np.sum(np.array([row['aggressive_traded_qty']], dtype='float64')))
    submitted = float(np.nansum(quantities))
    expected = dict(quantity_stability=math.exp(-float(np.std(np.log(valid)))) if len(valid) else math.nan,
        aggressive_traded_qty=total, depth_consumption=sat(total/depth,c=1.) if np.isfinite(depth) and depth>0 else math.nan,
        completion_ratio=min(total/submitted,1.) if submitted>0 else math.nan,
        interval_cv=math.nan,edge_time_quality_mean=0.,state_response=0.,market_volume_alignment=0.)
    for key, value in expected.items():
        left, right = np.float64(actual[key]), np.float64(value)
        assert (np.isnan(left) and np.isnan(right)) or left.view('u8') == right.view('u8'), key
    assert actual.order_ids == (1,) and actual.node_count == 1 and actual.interval_seconds == ()
    assert actual.cluster_start_ts == row['aggressive_first_ts']
    assert actual.cluster_end_ts == row['aggressive_last_ts']
