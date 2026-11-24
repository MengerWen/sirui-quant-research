import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_simple_paths import simple_path_quality, path_strength
from algobench.formal_structural_calibration import simple_path_bottlenecks


def edges(quality=(.9, .9, .2)):
    return pd.DataFrame({"cancel_order_id": [1,2,3], "replacement_order_id": [2,3,4],
        "cancel_seq": [10,20,30], "replacement_submit_seq": [11,21,31], "edge_score": quality})


def test_geometric_quality_and_bottleneck_preserve_weak_bridge():
    p, = simple_path_quality(edges())
    assert p.valid and p.observed
    assert path_strength(p, theta_length=2) == pytest.approx((.9*.9*.2)**(1/3)*(1-math.exp(-1.5)))
    assert path_strength(p, theta_length=2, tau_hc=.5) == 0
    q, = simple_path_quality(edges((.9,.9,.8)))
    assert 0 <= path_strength(q, theta_length=2, tau_hc=.5) <= path_strength(q, theta_length=2)


def test_missing_edge_cannot_be_pruned_into_a_valid_path():
    frame = edges((.9,.9,np.nan))
    p, = simple_path_quality(frame)
    assert not p.observed
    assert math.isnan(path_strength(p, theta_length=2))
    assert len(simple_path_bottlenecks(frame)) == 0


@pytest.mark.parametrize("change", ["branch", "cycle", "noncausal", "short"])
def test_observed_invalid_components_are_zero(change):
    frame = edges()
    if change == "branch": frame.loc[2,"cancel_order_id"] = 2
    if change == "cycle": frame.loc[2,"replacement_order_id"] = 1
    if change == "noncausal": frame.loc[1,"replacement_submit_seq"] = 19
    if change == "short": frame = frame.iloc[:1]
    for p in simple_path_quality(frame):
        assert p.observed and not p.valid
        assert path_strength(p, theta_length=2) == 0


def test_bottleneck_support_equals_full_components_with_branches_cycles_and_missing_edges():
    rng = np.random.default_rng(3140)
    for _ in range(100):
        n = int(rng.integers(1, 80))
        frame = pd.DataFrame({"cancel_order_id": rng.integers(-30, 30, n),
            "replacement_order_id": rng.integers(-30, 30, n), "cancel_seq": rng.integers(1, 100, n),
            "replacement_submit_seq": rng.integers(1, 100, n),
            "edge_score": rng.choice([0., .2, .8, 1., np.nan, np.inf, -1.], n)})
        frame = pd.concat([frame, edges().assign(cancel_order_id=lambda x: x.cancel_order_id + 100,
            replacement_order_id=lambda x: x.replacement_order_id + 100)], ignore_index=True).sample(frac=1, random_state=7)
        expected = [row.minimum for row in simple_path_quality(frame) if row.valid and row.minimum > 0]
        np.testing.assert_array_equal(simple_path_bottlenecks(frame), expected)


def test_path_quality_preserves_branch_and_null_evidence_with_resolved_chain_groups():
    from dataclasses import asdict

    from algobench.formal_chains import _group_edges_by_chain

    connected = edges().assign(chain_id="path")
    missing = edges((.9, np.nan, .8)).assign(
        cancel_order_id=lambda x: x.cancel_order_id + 10,
        replacement_order_id=lambda x: x.replacement_order_id + 10, chain_id="missing")
    branched = edges().assign(
        cancel_order_id=[31, 32, 32], replacement_order_id=[32, 33, 34], chain_id="branch")
    frame = pd.concat([connected, missing, branched], ignore_index=True).sample(frac=1, random_state=11)
    expected = simple_path_quality(frame)
    actual = simple_path_quality(frame, components=_group_edges_by_chain(frame).values())
    pd.testing.assert_frame_equal(pd.DataFrame(map(asdict, actual)),
        pd.DataFrame(map(asdict, expected)), check_exact=True)
