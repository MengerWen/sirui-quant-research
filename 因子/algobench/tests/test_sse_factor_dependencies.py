"""Original-formula input sensitivity; all event data here are synthetic."""
from __future__ import annotations

import json
import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_factors import compute_cancel_phase_bank, build_cancel_phase_event_table
from algobench.cancel_phase_panel import WINDOW, compute_phase_from_lifecycle
from algobench.cancel_phase_registry import expand_cancel_phase_specs
from algobench.formal_engine import build_shared_artifacts, ScoreParameters
from algobench.formal_scorers import (
    score_soft_repost, score_marketable_fill, score_same_level_refresh, score_aggressive_repost,
)
from algobench.formal_aggregation import AggregationContext, reduce_count_directional_matrix


def test_phase_total_order_denominator_only_affects_cph04():
    inputs = dict(lag_ns=np.array([1, 2, 3, 4], dtype=np.int64)*1_000_000_000,
                  order_index=np.arange(4, dtype=np.int64))
    a = compute_cancel_phase_bank(**inputs, all_order_count=4)
    b = compute_cancel_phase_bank(**inputs, all_order_count=8)
    specs = expand_cancel_phase_specs()
    affected = [i for i, spec in enumerate(specs) if spec.family_id.startswith("cph04_")]
    unchanged = [i for i in range(24) if i not in affected]
    np.testing.assert_array_equal(a[unchanged], b[unchanged])
    np.testing.assert_allclose(b[affected], a[affected]/4, rtol=0, atol=0)
    assert len(affected) == 4 and np.all(np.isfinite(a[affected]))
    print(json.dumps(dict(case="cancel_phase_denominator", unchanged_columns=len(unchanged),
                         affected_columns=len(affected), doubled_N_multiplier=0.25)))


def phase_fixture(side="B"):
    start = pd.Timestamp("2026-04-01 09:30:00")
    life = pd.DataFrame(dict(channel_no=[1]*4, order_id=[1,2,3,4], side=[side]*4,
                             submit_ts=[start]*4, count_eligible_pre=[True]*4,
                             conservation_ok=[True]*4, ref_complete=[True]*4,
                             observable_for_lifecycle=[True]*4, anomaly_reasons=[[] for _ in range(4)]))
    events = pd.DataFrame(dict(channel_no=[1]*4, order_id=[1,2,3,4], etype=["cancel"]*4,
                              ts=[start+pd.Timedelta(seconds=s) for s in (1,2,3,4)]))
    return life, events


@pytest.mark.parametrize("direction,side", [("buy", "B"), ("sell", "S")])
def test_phase_mathematics_does_not_require_original_price_quantity_type(direction, side):
    life, events = phase_fixture(side)
    expected = compute_phase_from_lifecycle(life, events, direction=direction)[0]
    for price, qty, kind in ((100000,1000,"L"),(100100,2000,"M")):
        augmented = life.assign(submit_price_tick=price, submit_qty=qty, ord_type=kind)
        actual = compute_phase_from_lifecycle(augmented, events, direction=direction)[0]
        np.testing.assert_array_equal(list(actual.values()), list(expected.values()))
    print(json.dumps(dict(case="cancel_phase_attributes", direction=direction, invariant_columns=24)))


def test_phase_10ms_origin_change_can_alter_age_eligibility():
    life, events = phase_fixture()
    a = build_cancel_phase_event_table(life, events, window_spec=WINDOW, direction="buy")
    life.loc[0, "submit_ts"] += pd.Timedelta(milliseconds=10)
    b = build_cancel_phase_event_table(life, events, window_spec=WINDOW, direction="buy")
    assert len(a.lag_ns) == 4 and len(b.lag_ns) == 3
    assert a.all_order_count == b.all_order_count == 4
    print(json.dumps(dict(case="cancel_phase_10ms_origin", original_events=4, shifted_events=3)))


def event(seq, time, kind, **kwargs):
    return dict(seq=seq, ts=pd.Timestamp("2026-04-01 " + time), etype=kind, code="000001",
                channel_no=2014, **(dict(order_id=0,bid_id=0,ask_id=0,side="",ord_type="",qty=0,price_tick=0)|kwargs))


@pytest.mark.parametrize("direction", ["buy", "sell"])
def test_old_repost_formulas_have_distinct_original_limit_dependencies(direction):
    params = ScoreParameters(theta_wall_seconds=1, theta_events=10, theta_qty=1, theta_price=1,
                             contract_version=2, matching="match_local_best", sequence="seq_both")
    common = [
        event(1,"09:29:59","order",order_id=901,side="B",ord_type="L",qty=1000,price_tick=99900),
        event(2,"09:29:59","order",order_id=902,side="S",ord_type="L",qty=1000,price_tick=100000),
        event(3,"09:29:59","order",order_id=903,side="S",ord_type="L",qty=2000,price_tick=100100),
        event(4,"09:30:00","order",order_id=1,side="B",ord_type="L",qty=1000,price_tick=99900),
        event(5,"09:30:02","cancel",order_id=1,qty=1000),
    ]
    soft, marketable, refresh, aggressive, visible = [], [], [], [], []
    for price in (100000,100100):
        frame = pd.DataFrame(common + [
            event(6,"09:30:02.010","order",order_id=2,side="B",ord_type="L",qty=1000,price_tick=price),
            event(7,"09:30:02.010","trade",bid_id=2,ask_id=902,side="B",qty=1000,price_tick=100000),
        ])
        if direction == "sell":
            frame["side"] = frame["side"].replace({"B": "S", "S": "B"})
            frame[["bid_id", "ask_id"]] = frame[["ask_id", "bid_id"]].to_numpy()
            positive = frame.price_tick.gt(0)
            frame.loc[positive, "price_tick"] = 200000 - frame.loc[positive, "price_tick"]
        artifacts = build_shared_artifacts(frame, window_spec=WINDOW)
        soft.append(float(score_soft_repost(artifacts,params).scores.loc[1]))
        marketable.append(float(score_marketable_fill(artifacts,params).loc[2]))
        aggregation = AggregationContext.from_lifecycle(artifacts.lifecycle)
        assert aggregation.window_count == 2
        for scorer, output in ((score_same_level_refresh, refresh), (score_aggressive_repost, aggressive)):
            values = scorer(artifacts, params).scores.reindex(aggregation.order_id).to_numpy()
            projection = reduce_count_directional_matrix(aggregation, values)
            output.append(float(projection.total[0]))
        visible.append(frame.loc[frame.seq.ne(6)].reset_index(drop=True).assign(code="600000"))
    pd.testing.assert_frame_equal(*visible,check_exact=True)
    assert np.isfinite(refresh).all() and 0 < refresh[1] < refresh[0]
    assert np.isfinite(aggressive).all() and 0 < aggressive[0] < aggressive[1]
    assert soft[0] == soft[1]
    assert marketable[0] == marketable[1]
    print(json.dumps(dict(case="old_factor_price_identifiability",direction=direction,same_visible_sse_events=True,
                         f10_soft_repost_scores=soft,f22_marketable_fill_scores=marketable,
                         f13_refresh_total=refresh,f15_aggressive_repost_total=aggressive,
                         parameters="synthetic_positive_scales_not_frozen_runtime")))
