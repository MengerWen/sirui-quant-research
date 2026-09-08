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
