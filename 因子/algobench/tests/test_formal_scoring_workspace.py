from __future__ import annotations

from dataclasses import replace

import pandas as pd

from algobench.formal_engine import ScoreParameters, ScorerOutput
from algobench.formal_scoring_workspace import (
    ScoringWorkspace,
    chain_cache_key,
    cluster_cache_key,
    matching_cache_key,
    pair_score_key,
    scorer_output_cache_key,
)


PARAMS = ScoreParameters(
    theta_wall_seconds=1.0,
    theta_events=2.0,
    theta_qty=3.0,
    theta_price=4.0,
    p=1.5,
    w_t=0.5,
    w_q=0.75,
    w_p=1.25,
    theta_chain_length=2.0,
    c_depth_consumption=3.0,
    c_state_response_ratio=4.0,
    sequence="seq_both",
    matching="match_local_best",
    calibration="calib_na",
    registered_logic="soft_repost",
)


def test_pair_matching_chain_and_cluster_keys_cover_required_dimensions():
    base = pair_score_key(
        PARAMS,
        quantity_component="cancelled",
        include_price=True,
    )
    changed = (
        replace(PARAMS, sequence="seq_cancel_first"),
        replace(PARAMS, theta_wall_seconds=9.0),
        replace(PARAMS, theta_events=9.0),
        replace(PARAMS, theta_qty=9.0),
        replace(PARAMS, theta_price=9.0),
        replace(PARAMS, theta_marketability_ticks=9.0),
        replace(PARAMS, p=2.0),
        replace(PARAMS, w_t=9.0),
        replace(PARAMS, w_q=9.0),
        replace(PARAMS, w_p=9.0),
    )
    assert all(
        pair_score_key(
            params,
            quantity_component="cancelled",
            include_price=True,
        )
        != base
        for params in changed
    )
    assert pair_score_key(
        PARAMS,
        quantity_component="residual",
        include_price=True,
    ) != base
    assert pair_score_key(
        PARAMS,
        quantity_component="cancelled",
        include_price=False,
    ) != base

    matching = matching_cache_key(
        base,
        matching="match_local_best",
        transform_identity=("identity",),
    )
    assert matching != matching_cache_key(
        base,
        matching="match_local_best",
        transform_identity=("price_saving",),
    )
    standard = chain_cache_key(
        matching,
        chain_variant="standard",
        chain_parameter_signature=("chain_v1",),
    )
    evidence = chain_cache_key(
        matching,
        chain_variant="evidence_window",
        chain_parameter_signature=("chain_v1",),
    )
    assert standard != evidence
    assert cluster_cache_key(PARAMS, specification_id='f26_default_v1') != cluster_cache_key(
        replace(PARAMS, c_state_response_ratio=9.0), specification_id='f26_default_v1'
    )


def test_scorer_output_key_uses_complete_parameters_and_workspace_counts_hits():
    key = scorer_output_cache_key(
        base_logic="soft_repost",
        params=PARAMS,
        scorer_variant="score_soft_repost",
    )
    assert key != scorer_output_cache_key(
        base_logic="soft_repost",
        params=replace(PARAMS, registered_logic="another_logic"),
        scorer_variant="score_soft_repost",
    )

    workspace = ScoringWorkspace()
    computed = workspace.get_or_compute(
        "scorer_output",
        key,
        lambda: pd.Series({1: 0.5}, dtype="float64"),
    )
    reused = workspace.get_or_compute(
        "scorer_output",
        key,
        lambda: pd.Series({1: 1.0}, dtype="float64"),
    )

    assert computed.equals(reused)
    assert workspace.cache_counts["scorer_output_cache_miss"] == 1
    assert workspace.cache_counts["scorer_output_cache_hit"] == 1


def test_scorer_cache_plan_bypasses_unique_and_clones_reused_outputs():
    workspace = ScoringWorkspace()
    unique_key = ("unique",)
    duplicate_key = ("duplicate",)
    plan = workspace.plan_scorer_output_cache(
        [unique_key, duplicate_key, duplicate_key]
    )
    unique = ScorerOutput(
        scores=pd.Series({1: 0.25}, dtype="float64"),
    )
    first = ScorerOutput(
        scores=pd.Series({1: 0.5}, dtype="float64"),
    )

    unique_result = workspace.scorer_output(
        plan,
        unique_key,
        lambda: unique,
    )
    first_result = workspace.scorer_output(
        plan,
        duplicate_key,
        lambda: first,
    )
    first_result.scores.iloc[0] = 0.75
    reused = workspace.scorer_output(
        plan,
        duplicate_key,
        lambda: ScorerOutput(
            scores=pd.Series({1: 1.0}, dtype="float64")
        ),
    )

    assert unique_result is unique
    assert first_result is first
    assert reused is not first
    assert reused.scores.iloc[0] == 0.5
    counts = workspace.cache_counts
    assert counts["scorer_output_cache_eligible_key_count"] == 1
    assert counts["scorer_output_cache_eligible_request_count"] == 2
    assert counts["scorer_output_cache_bypass_request_count"] == 1
    assert counts["scorer_output_cache_miss"] == 1
    assert counts["scorer_output_cache_hit"] == 1
    assert counts["scorer_output_cache_reused_count"] == 1
    assert counts["scorer_output_clone_count"] == 2


def test_retained_bytes_reports_dataframe_payload_without_copying():
    workspace = ScoringWorkspace()
    frame = pd.DataFrame({"order_id": [1, 2], "label": ["a", "longer"]})
    workspace.store("matching", ("key",), frame)

    retained = workspace.retained_bytes_by_cache()

    assert retained["matching"] == int(
        frame.memory_usage(index=True, deep=True).sum()
    )
    assert retained["pair_score"] == 0
    assert set(retained) == {
        "pair_score",
        "matching",
        "chain",
        "cluster",
        "order_projection",
        "response_edge_batch",
        "response_primitive",
        "scorer_output",
        "horizon_mask",
        "aggregation",
        "order_context_matrix",
        "window_state_vector",
        "purpose_factor_bank",
        "formal_proxy_bank",
    }


def test_retained_bytes_does_not_walk_large_scalar_mappings():
    class LargeMapping(dict):
        def values(self):
            raise AssertionError("large mapping values were traversed")

    workspace = ScoringWorkspace()
    mapping = LargeMapping({number: number for number in range(65)})
    workspace.store("order_projection", ("key",), mapping)

    retained = workspace.retained_bytes_by_cache()

    assert retained["order_projection"] > 0


def test_retained_dataframe_bytes_exclude_metadata_without_copying_it():
    import numpy as np

    class Metadata:
        def __deepcopy__(self, memo):
            raise AssertionError('cache payload statistics copied metadata')

    indices = [pd.RangeIndex(2), pd.Index(['a', 'b']),
        pd.MultiIndex.from_tuples([('a', 1), ('b', 2)])]
    columns = [{'value': np.array([1., np.nan]), 'label': ['a', 'longer']},
        {'value': pd.array([1, None], dtype='Int64')},
        {'value': pd.Categorical(['a', 'b'])}]
    for index in indices:
        for data in columns:
            expected = int(pd.DataFrame(data, index=index).memory_usage(index=True, deep=True).sum())
            frame = pd.DataFrame(data, index=index)
            metadata = Metadata()
            frame.attrs['source'] = metadata
            workspace = ScoringWorkspace()
            workspace.store('matching', 'stock', frame)
            assert workspace.retained_bytes_by_cache()['matching'] == expected
            assert frame.attrs['source'] is metadata
