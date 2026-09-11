import math

import numpy as np
import pandas as pd

from algobench.formal_cancel_primitives import build_cancel_primitives, score_cancel_primitives


def sample():
    start = pd.Timestamp("2026-04-22 09:30")
    return pd.DataFrame([{"submit_qty": 100., "submit_ts": start, "submit_seq": 1,
        "cancel_events": [{"seq": 2, "ts": start+pd.Timedelta(seconds=.1), "qty": 10., "remaining_before": 100.},
                          {"seq": 5, "ts": start+pd.Timedelta(seconds=20), "qty": 40., "remaining_before": 40.}],
        "trade_events": [{"seq": 4, "ts": start+pd.Timedelta(seconds=10), "qty": 50., "remaining_after": 40.}]}])


def test_each_cancel_increment_receives_its_own_time_weight():
    values = score_cancel_primitives(build_cancel_primitives(sample()), theta_wall=1., theta_events=1., p=1., kind="fast")
    np.testing.assert_allclose(values, [.1*math.exp(-.1)+.4*math.exp(-20.)])


def test_fleeting_uses_remaining_at_action_and_is_bounded_by_urgency():
    primitives = build_cancel_primitives(sample())
    urgency = score_cancel_primitives(primitives, theta_wall=1., theta_events=1., p=1., kind="urgency")
    fleeting = score_cancel_primitives(primitives, theta_wall=1., theta_events=1., p=1., kind="fleeting")
    np.testing.assert_allclose(fleeting, [.1*.1*math.exp(-.05)+.4*math.exp(-11.5)])
    assert np.all(fleeting <= urgency)


def test_post_fill_exit_excludes_earlier_cancels_and_uses_last_fill_remaining():
    score = score_cancel_primitives(build_cancel_primitives(sample()), theta_wall=1., theta_events=1., p=1., kind="post_fill")
    np.testing.assert_allclose(score, [math.exp(-5.)])


def test_invalid_remaining_is_unobserved_instead_of_clipped():
    frame = sample()
    frame.iloc[0].cancel_events[1]["remaining_before"] = 30.
    values = score_cancel_primitives(build_cancel_primitives(frame), theta_wall=1., theta_events=1., p=1., kind="fleeting")
    assert np.isnan(values[0])


def test_missing_child_columns_preserve_unobservable_orders():
    frame = pd.DataFrame({"submit_qty": [100., np.nan, 0.]})
    primitives = build_cancel_primitives(frame)
    assert primitives.order_count == 3
    assert primitives.observable.tolist() == [False, False, False]
    assert len(primitives.parent) == 0
    for kind in ("urgency", "fast", "fleeting", "post_fill"):
        values = score_cancel_primitives(primitives, theta_wall=1., theta_events=1., p=1., kind=kind)
        assert np.isnan(values).all()


def test_additional_lifecycle_fields_preserve_complete_cancel_primitives():
    from dataclasses import fields
    base = sample()
    extended = base.assign(order_id=pd.array([2**54+7], dtype="Int64"),
                           metadata=[{"events": [1, 2, 3]}],
                           live_qty=pd.array([pd.NA], dtype="Int64"))
    expected, actual = build_cancel_primitives(base), build_cancel_primitives(extended)
    for field in fields(expected):
        np.testing.assert_array_equal(getattr(actual, field.name), getattr(expected, field.name))


def test_orders_without_cancels_have_zero_incremental_scores():
    frame = pd.DataFrame({"submit_qty": [100., 50.], "cancel_events": [[], []], "trade_events": [[], []]})
    primitives = build_cancel_primitives(frame)
    for kind in ("urgency", "fast", "fleeting", "post_fill"):
        values = score_cancel_primitives(primitives, theta_wall=1., theta_events=1., p=1., kind=kind)
        np.testing.assert_array_equal(values, [0., 0.])
        assert values.dtype == np.dtype("float64")
