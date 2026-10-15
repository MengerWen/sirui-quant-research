"""Parity of the actual scalar/vector consumers of reconstructed event positions."""
import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import ScoreParameters
from algobench.formal_primitives import time_kernels, wall_time_distance, event_time_distance, activity_time_distance, ActivityRateBucket
from algobench.formal_pairing import _timedelta_total_seconds_abs
from algobench.formal_response_templates import response_event_action_kernel
from algobench.formal_scorers import _hybrid_kernel, _hybrid_kernel_values
from algobench.cancel_phase_factors import compute_cancel_phase_bank
from algobench.cancel_phase_registry import expand_cancel_phase_specs


@pytest.mark.parametrize('offset_ns', [400, -400, 1000000400, -1000000400])
def test_vector_hybrid_preserves_the_same_source_time_precision_as_scalar(offset_ns):
    start = pd.Timestamp('2026-06-30 09:31:00.123456789')
    end = start + pd.Timedelta(offset_ns, unit='ns')
    params = ScoreParameters(theta_wall_seconds=2., theta_events=4.)
    actual = _hybrid_kernel_values(pd.Series([start]), pd.Series([end]),
                                   pd.Series([10]), pd.Series([13]), params)[0]
    expected = _hybrid_kernel(start, end, 10, 13, params)
    assert actual == pytest.approx(expected, rel=1e-14, abs=0.)
    assert wall_time_distance(start, end) == abs(offset_ns) / 1e9
    assert wall_time_distance(end, start) == abs(offset_ns) / 1e9


def test_vector_hybrid_subtracts_integer_endpoints_before_float_conversion():
    start = pd.Timestamp('2026-06-30 09:31:00')
    end = start + pd.Timedelta(seconds=1)
    left, right = 2**53, 2**53 + 3
    params = ScoreParameters(theta_wall_seconds=2., theta_events=4.)
    assert event_time_distance(left, right) == 2.
    actual = _hybrid_kernel_values(pd.Series([start]), pd.Series([end]),
                                   pd.Series([left]), pd.Series([right]), params)[0]
    assert actual == pytest.approx(_hybrid_kernel(start, end, left, right, params), rel=1e-14)


def test_response_action_gap_and_ordinary_kernel_keep_their_distinct_endpoints():
    start = pd.Timestamp('2026-06-30 09:31:00')
    end = start + pd.Timedelta(seconds=1)
    ordinary = time_kernels(start, end, 10, 11, theta_wall_seconds=2., theta_events=4.).hybrid
    response = response_event_action_kernel(start.value, end.value, 10, 11,
                                            theta_wall_seconds=2., theta_events=4.)
    assert ordinary == pytest.approx(math.exp(-.25))
    assert response == pytest.approx(math.exp(-.375))


@pytest.mark.parametrize('offset_ns', [400, -400, 1000000400, -1000000400])
def test_pair_distance_uses_the_same_nanosecond_difference_as_the_scalar_kernel(offset_ns):
    assert _timedelta_total_seconds_abs(np.array([offset_ns]))[0] == abs(offset_ns)/1e9


def test_activity_distance_keeps_submicrosecond_source_precision_with_both_rate_forms():
    from datetime import time
    start = pd.Timestamp('2026-06-30 09:31:00.123456789')
    end = start + pd.Timedelta(400, unit='ns')
    schedule = [ActivityRateBucket(time(9, 30), time(10, 30), 3.)]
    for rate in (3., schedule):
        assert activity_time_distance(start, end, historical_activity_rate=rate) == pytest.approx(1.2e-6, rel=1e-14, abs=0.)


def test_historical_response_latency_preserves_positive_submicrosecond_events():
    from algobench.historical_baselines import _build_response_observations
    from algobench.cancel_phase_panel import WINDOW
    start = pd.Timestamp('2026-06-30 09:31:00.123456789')
    events = pd.DataFrame([dict(date='2026-06-30', code='600000', action_side='B', seq=11,
                                ts=start+pd.Timedelta(400, unit='ns'), action_order_id=1,
                                intraday_bucket=1, spread_ticks_pre=1., qty=100., price_tick=100.,
                                best_bid_tick_pre=99., best_ask_tick_pre=100.)])
    impacts = pd.DataFrame([dict(date='2026-06-30', code='600000', shock_seq=10,
                                 shock_ts=start, response_side='B', own_bbo_aggressive_strength=.5)])
    result = _build_response_observations(impacts, events, window_spec=WINDOW)
    assert result.response_latency_seconds.tolist() == [4e-7]


def test_an_unobserved_zero_age_order_changes_only_the_all_order_phase_denominator():
    lags = np.array([1100, 1300, 1600, 2200, 2500, 2800], dtype=np.int64) * 1000000
    orders = np.array([0, 1, 2, 0, 1, 2], dtype=np.int64)
    visible = compute_cancel_phase_bank(lag_ns=lags, order_index=orders, all_order_count=3)
    full = compute_cancel_phase_bank(lag_ns=lags, order_index=orders, all_order_count=4)
    for spec, a, b in zip(expand_cancel_phase_specs(), visible, full):
        if spec.family_id.startswith('cph04'):
            assert b == pytest.approx(a * 9/16)
        else:
            assert a == pytest.approx(b, nan_ok=True)
