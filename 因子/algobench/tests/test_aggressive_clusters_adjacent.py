from dataclasses import replace
import math

import pandas as pd
import pytest

from algobench.formal_chains import (
    AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT as SCHEMA,
    AGGRESSIVE_LINK_NANOSECONDS as H,
    _adjacent_sized_aggressive_groups, aggressive_cluster_schema, aggressive_observation_spec,
)
from algobench.formal_aggregation import factor_observability
from algobench.cancel_phase_panel import WINDOW
from algobench.formal_scoring_workspace import cluster_cache_key
from test_aggressive_clusters_v2 import node, cluster
from test_formal_pair_reducers import PARAMS


def adjacent(rows):
    return cluster(rows, schema_version=SCHEMA)


@pytest.mark.parametrize('delay,qty,connected', [
    (H,110,True),(H+1,110,False),(0,110,True),(-1,100,False),
    (0,111,False),(0,0,False),(0,-1,False),(0,100.5,False),(0,float('nan'),False),
])
def test_adjacent_exact_integer_boundaries(delay,qty,connected):
    assert (len(adjacent([node(1),node(2,delay,qty)]).clusters)==1)==connected


def test_same_side_intervening_size_prevents_skipping():
    assert adjacent([node(1),node(2,1,200),node(3,2)]).clusters.order_ids.tolist()==[(1,),(2,),(3,)]
    assert adjacent([node(1),node(2,1,200,side='S'),node(3,2)]).clusters.order_ids.tolist()==[(1,3),(2,)]


def test_segments_are_maximal_and_quality_excludes_quantity_kernel():
    rows=[node(1),node(2,1_000_000_000,110),node(3,2_000_000_000,121),node(4,6_000_000_000)]
    value=adjacent(rows)
    assert value.clusters.order_ids.tolist()==[(1,2,3),(4,)]
    assert value.clusters.iloc[0].edge_time_quality_mean==math.sqrt(math.exp(-1.))
    groups,edges=_adjacent_sized_aggressive_groups(rows,1.,20.)
    assert groups==[[0,1,2],[3]]
    assert len({i for i,j in edges})==len(edges)==len({j for i,j in edges})


def test_input_order_and_preparation_batches_preserve_every_bit():
    rows=[node(i,i*100,100+(i%3)*10,side='B' if i%4 else 'S') for i in range(1,40)]
    expected=adjacent(rows)
    shuffled=pd.DataFrame(rows).sample(frac=1,random_state=31).to_dict('records')
    for actual in (adjacent(shuffled),adjacent(rows[:13]+rows[13:])):
        pd.testing.assert_frame_equal(expected.nodes,actual.nodes,check_exact=True)
        pd.testing.assert_frame_equal(expected.clusters,actual.clusters,check_exact=True)


def test_specification_mapping_and_cache_separate_all_three_schemas():
    ids=['f26_default_v1','f26_default_v2','f26_adjacent_v2']
    assert len({aggressive_cluster_schema(i) for i in ids})==3
    assert len({cluster_cache_key(PARAMS,specification_id=i) for i in ids})==3
    assert aggressive_cluster_schema('f27_adjacent_v2')==SCHEMA
    with pytest.raises(ValueError,match='specification_id'):
        aggressive_cluster_schema('unknown')


def test_adjacent_observation_uses_strict_fixed_boundary():
    boundary=pd.Timestamp('2026-06-30 09:35:00')-pd.Timedelta(H,unit='ns')
    anchors=pd.Series([boundary-pd.Timedelta(1,unit='ns'),boundary,boundary+pd.Timedelta(1,unit='ns')])
    for params in (PARAMS,replace(PARAMS,theta_wall_seconds=100.)):
        horizon=aggressive_observation_spec('f26_adjacent_v2',params)
        assert factor_observability(anchors,horizon,window_spec=WINDOW).tolist()==[True,False,False]


def test_rejected_scope_and_registry_require_explicit_historical_use():
    from algobench.formal_corrected344_manifest import REPO,load_corrected344_manifest
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_feature_scope import scoped_registry
    from algobench.formal_sse_calibration import scope_manifest
    registry=REPO/'PLAN/factor_preregister_intraday_open5m_raw_bank_v6.yaml'
    scope=REPO/'因子/algobench/configs/open5m_corrected_344_scope_v2.json'
    with pytest.raises(ValueError,match='已否决：2026-10-26 G3'):
        load_count_proxy_registry(registry)
    with pytest.raises(ValueError,match='已否决：2026-10-26 G3'):
        load_corrected344_manifest(scope)
    old_registry=load_count_proxy_registry(registry,historical_registration=True)
    old_scope=load_corrected344_manifest(scope,historical=True)
    with pytest.raises(ValueError,match='已否决：2026-10-26 G3'):
        scoped_registry(old_registry,old_scope)
    with pytest.raises(ValueError,match='已否决：2026-10-26 G3'):
        scope_manifest(method_version=2)
    assert len(scope_manifest(method_version=2,historical=True)['columns'])==340
