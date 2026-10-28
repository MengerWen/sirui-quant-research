import numpy as np
import pandas as pd
import pytest

from algobench.formal_chains import (
    AGGRESSIVE_CLUSTER_SCHEMA_VERSION, AGGRESSIVE_CLUSTER_SCHEMA_VERSION_V1,
    AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT, build_aggressive_clusters,
)
from algobench.formal_exactness import frame_exactness_identity


@pytest.mark.parametrize("schema", [AGGRESSIVE_CLUSTER_SCHEMA_VERSION,
    AGGRESSIVE_CLUSTER_SCHEMA_VERSION_V1, AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT])
@pytest.mark.parametrize("step", [1, 7, 1000])
@pytest.mark.parametrize("dtype", ["int64", "uint64", "Int64"])
def test_sparse_trade_rows_preserve_complete_nodes_and_cluster_contract(schema, step, dtype):
    count = 140
    day = pd.Timestamp("2024-01-02 09:30:00")
    ids = np.arange(count)+1
    events = [None if row % 13 == 0 else [] for row in range(count)]
    for row in range(step-1, count, step):
        events[row] = [None, dict(formal_aggressor_determined=False, qty=10),
            dict(formal_aggressor_determined=True, formal_aggressor_order_id=int(ids[row]),
                qty=100., seq=row*4+2, ts=day+pd.Timedelta(seconds=row))]
    frame = pd.DataFrame(dict(date=["2024-01-02"]*count, code=["000001"]*count,
        order_id=pd.array(ids, dtype=dtype), submit_seq=np.arange(count)*4+1,
        submit_ts=day+pd.to_timedelta(np.arange(count), unit="s"), side=np.where(ids%2, "B", "S"),
        submit_qty=np.full(count, 1000.), trade_events=events, traded_qty=np.zeros(count)))
    frame.index = np.zeros(count, dtype=np.int64)
    reference = frame.copy()
    reference["order_id"] = reference.order_id.astype(object)
    kwargs = dict(theta_wall_seconds=2., theta_events=10., theta_qty=100., p=1.,
        c_depth_consumption=100., c_state_response_ratio=100., order_prestate_by_id={}, schema_version=schema)
    expected = build_aggressive_clusters(reference, pd.DataFrame(), **kwargs)
    actual = build_aggressive_clusters(frame, pd.DataFrame(), **kwargs)
    assert frame_exactness_identity(actual.nodes) == frame_exactness_identity(expected.nodes)
    assert frame_exactness_identity(actual.clusters) == frame_exactness_identity(expected.clusters)
    assert actual.nodes.attrs == expected.nodes.attrs
    assert actual.clusters.attrs == expected.clusters.attrs


def test_noninteger_order_axis_retains_invalid_identity_validation_on_empty_children():
    frame = pd.DataFrame(dict(date=["2024-01-02"], code=["000001"], order_id=["invalid"],
        submit_seq=[1], submit_ts=[pd.NaT], side=["B"], submit_qty=[10.],
        trade_events=[[]], traded_qty=[0.]))
    with pytest.raises(ValueError):
        build_aggressive_clusters(frame, pd.DataFrame(), theta_wall_seconds=1., theta_events=1.,
            theta_qty=1., p=1., c_depth_consumption=1., c_state_response_ratio=1., order_prestate_by_id={})
