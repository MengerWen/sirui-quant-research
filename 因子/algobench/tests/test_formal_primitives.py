from __future__ import annotations

import math
from datetime import time

import numpy as np
import pandas as pd
import pytest

from algobench.formal_primitives import (
    ActivityRateBucket,
    activity_time_distance,
    bbo_proximity,
    cancelled_qty_for_event,
    directed_price_change,
    event_time_distance,
    execution_speed,
    lifecycle_fractions,
    link_score_full,
    link_score_minus_price,
    marketability,
    positive_exponential_decay,
    positive_exponential_decay_array,
    price_distance,
    price_similarity,
    quantity_similarity,
    sat,
    time_kernels,
    wall_time_distance,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


def test_sat_matches_plan_equation_and_validates_domain():
    assert sat(0.0, c=2.0) == 0.0
    assert sat(2.0, c=2.0) == pytest.approx(1.0 - math.exp(-1.0))
    with pytest.raises(ValueError, match="non-negative"):
        sat(-1.0, c=2.0)
    with pytest.raises(ValueError, match="positive"):
        sat(1.0, c=0.0)


def test_wall_event_and_hybrid_time_kernels_have_known_answers():
    start = pd.Timestamp("2024-01-02 09:30:01")
    end = pd.Timestamp("2024-01-02 09:30:03")

    assert wall_time_distance(start, end) == 2.0
    assert event_time_distance(100, 104) == 3.0
    kernels = time_kernels(
        start,
        end,
        100,
        104,
        theta_wall_seconds=2.0,
        theta_events=3.0,
        p=1.0,
    )

    assert kernels.within_boundary
    assert kernels.wall_seconds == 2.0
    assert kernels.event_count == 3.0
    assert kernels.wall == pytest.approx(math.exp(-1.0))
    assert kernels.event == pytest.approx(math.exp(-1.0))
    assert kernels.hybrid == pytest.approx(math.exp(-1.0))


@pytest.mark.parametrize(
    ("start", "end", "segment_start", "segment_end"),
    [
        ("2024-01-02 09:29:59.999", "2024-01-02 09:30:00", None, None),
        ("2024-01-02 10:29:59.999", "2024-01-02 10:30:00", None, None),
        ("2024-01-02 09:31:00", "2024-01-03 09:31:00", None, None),
        ("2024-01-02 09:31:00", "2024-01-02 09:31:01", "before_halt", "after_halt"),
    ],
)
def test_time_kernels_are_zero_across_window_day_or_halt_boundaries(
    start, end, segment_start, segment_end
):
    kernels = time_kernels(
        pd.Timestamp(start),
        pd.Timestamp(end),
        10,
        11,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        segment_id_start=segment_start,
        segment_id_end=segment_end,
    )

    assert not kernels.within_boundary
    assert math.isinf(kernels.wall_seconds)
    assert math.isinf(kernels.event_count)
    assert kernels.wall == kernels.event == kernels.hybrid == 0.0


def test_open3m_time_kernels_reject_0933_and_later_events() -> None:
    window = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    inside = time_kernels(
        pd.Timestamp("2024-01-02 09:32:58"),
        pd.Timestamp("2024-01-02 09:32:59.999"),
        1,
        2,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        window_spec=window,
    )
    outside = time_kernels(
        pd.Timestamp("2024-01-02 09:32:59.999"),
        pd.Timestamp("2024-01-02 09:33:00"),
        2,
        3,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        window_spec=window,
    )

    assert inside.within_boundary
    assert not outside.within_boundary
    assert outside.wall == outside.event == outside.hybrid == 0.0


def test_historical_activity_rate_produces_delta_tau_and_activity_kernel():
    start = pd.Timestamp("2024-01-02 09:31:00")
    end = pd.Timestamp("2024-01-02 09:31:01")

    kernels = time_kernels(
        start,
        end,
        10,
        11,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        theta_activity=20.0,
        historical_activity_rate=20.0,
    )

    assert activity_time_distance(start, end, historical_activity_rate=20.0) == 20.0
    assert kernels.activity_count == pytest.approx(20.0)
    assert kernels.activity == pytest.approx(math.exp(-1.0))
    # Existing registered wall/event/hybrid meanings do not change.
    assert kernels.wall == pytest.approx(math.exp(-1.0))
    assert kernels.event == 1.0
    assert kernels.hybrid == pytest.approx(math.exp(-0.5))


def test_activity_time_integrates_across_fixed_intraday_rate_buckets():
    start = pd.Timestamp("2024-01-02 09:31:00")
    end = pd.Timestamp("2024-01-02 09:32:00")
    schedule = (
        ActivityRateBucket(time(9, 31), time(9, 31, 30), 2.0),
        ActivityRateBucket(time(9, 31, 30), time(9, 32), 4.0),
    )

    distance = activity_time_distance(
        start,
        end,
        historical_activity_rate=schedule,
    )

    assert distance == pytest.approx(30.0 * 2.0 + 30.0 * 4.0)


def test_lifecycle_fractions_and_event_cancel_qty_use_unclipped_remaining():
    fractions = lifecycle_fractions(submit_qty=1000, traded_qty=300, cancelled_qty=200)

    assert fractions.C == pytest.approx(0.2)
    assert fractions.E == pytest.approx(0.3)
    assert fractions.U == pytest.approx(0.7)
    assert cancelled_qty_for_event(remaining_before=500, remaining_after=200) == 300
    with pytest.raises(ValueError, match="cannot increase"):
        cancelled_qty_for_event(remaining_before=200, remaining_after=300)


def test_quantity_price_and_direction_kernels_match_plan_equations():
    expected_q = math.exp(-abs(math.log((9500 + 1.0) / (10000 + 1.0))) / 0.2)
    assert quantity_similarity(9500, 10000, theta_q=0.2, epsilon=1.0) == pytest.approx(expected_q)
    assert quantity_similarity(10000, 10000, theta_q=0.2, epsilon=1.0) == 1.0

    assert price_distance(100, 102, tick_size=1, spread_at_cancel=4) == 0.5
    assert price_similarity(100, 102, tick_size=1, spread_at_cancel=4, theta_p=2) == pytest.approx(
        math.exp(-0.25)
    )
    assert directed_price_change("B", 100, 102) == 2
    assert directed_price_change("S", 100, 98) == 2
    assert directed_price_change("S", 100, 102) == -2


def test_bbo_marketability_and_execution_speed_are_causal_soft_scores():
    assert bbo_proximity(2, theta_bbo=4) == pytest.approx(math.exp(-0.5))
    assert marketability("B", "M", 0, opponent_best_tick_pre=102) == 1.0
    assert marketability("B", "M", 0, opponent_best_tick_pre=None) == 1.0
    assert marketability("B", "L", 102, opponent_best_tick_pre=102) == 1.0
    assert marketability(
        "B", "L", 100, opponent_best_tick_pre=102, theta_ticks=2
    ) == pytest.approx(math.exp(-1.0))
    assert marketability(
        "S", "U", 0, opponent_best_tick_pre=99, effective_price_tick_pre=101, theta_ticks=2
    ) == pytest.approx(math.exp(-1.0))

    assert execution_speed(100, trade_qtys=[20, 30], time_kernel_values=[1.0, 0.5]) == pytest.approx(0.35)


def test_marketability_saturates_observable_float_underflow_as_positive():
    smallest_positive = math.ulp(0.0)

    assert marketability(
        "B",
        "L",
        100,
        opponent_best_tick_pre=1_100,
    ) == smallest_positive
    np.testing.assert_array_equal(
        positive_exponential_decay_array(
            np.asarray([0.0, 1_000.0]),
            theta=1.0,
        ),
        np.asarray([1.0, smallest_positive]),
    )


def test_positive_decay_array_is_bitwise_scalar_exact_at_frozen_scale():
    distances = np.random.default_rng(20260910).uniform(0., 3000., size=(32, 32))
    scale = 2.8853900817779268
    expected = np.array([positive_exponential_decay(float(value), theta=scale)
                         for value in distances.ravel()]).reshape(distances.shape)
    np.testing.assert_array_equal(positive_exponential_decay_array(distances, theta=scale), expected)


def test_full_and_minus_price_links_use_powers_and_same_side_gate():
    full = link_score_full(
        same_side=True,
        time_similarity=0.8,
        quantity_similarity_value=0.9,
        price_similarity_value=0.5,
        w_t=1.0,
        w_q=2.0,
        w_p=0.5,
    )
    minus_price = link_score_minus_price(
        same_side=True,
        time_similarity=0.8,
        quantity_similarity_value=0.9,
        w_t=1.0,
        w_q=2.0,
    )

    assert full == pytest.approx((0.8**1.0) * (0.9**2.0) * (0.5**0.5))
    assert minus_price == pytest.approx((0.8**1.0) * (0.9**2.0))
    assert link_score_full(False, 0.8, 0.9, 0.5) == 0.0
    assert link_score_minus_price(False, 0.8, 0.9) == 0.0
