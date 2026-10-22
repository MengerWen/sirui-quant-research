import pickle

import pandas as pd
import pytest

from algobench.event_prestate import _PostStateFrame


def test_projected_post_state_builds_only_requested_columns_and_keeps_full_reader():
    calls = []

    def materialize(*, columns=None):
        calls.append(columns)
        frame = pd.DataFrame({"event_pos": [1, 2], "quote": [101., 102.], "book": [[1], [2]]})
        return frame if columns is None else frame.loc[:, list(columns)]

    holder = _PostStateFrame.deferred(materialize, projection_factory=materialize)
    pd.testing.assert_frame_equal(holder.project(("event_pos", "quote")),
        pd.DataFrame({"event_pos": [1, 2], "quote": [101., 102.]}))
    assert calls == [("event_pos", "quote")]
    assert holder.frame.book.tolist() == [[1], [2]]
    assert calls == [("event_pos", "quote"), None]
    assert holder.project(("quote",)).quote.tolist() == [101., 102.]
    assert len(calls) == 2


def test_projected_post_state_applies_pending_transforms_before_selection():
    frame = pd.DataFrame({"event_pos": [1, 2], "quote": [101., 102.]})
    holder = _PostStateFrame.deferred(lambda: frame.copy())
    holder.transform(lambda value: value.loc[value.event_pos == 2].assign(quote=203.))
    assert holder.project(("quote",)).quote.tolist() == [203.]
    pd.testing.assert_frame_equal(holder.project(("event_pos",)), holder.frame[["event_pos"]])


def test_materialized_post_state_projection_survives_pickle():
    holder = pickle.loads(pickle.dumps(_PostStateFrame(pd.DataFrame({"event_pos": [1], "quote": [3.]}))))
    assert holder.project(("quote",)).quote.tolist() == [3.]


def test_compiled_post_state_projection_equals_full_materialization():
    from algobench.event_prestate_accel import acceleration_available
    if not acceleration_available():
        pytest.skip("requires the Linux numeric replay runtime")
    from algobench.event_prestate import build_event_prestate
    from algobench.replay_options import ReplayOptions
    from test_event_prestate import _causal_windows
    value = build_event_prestate(_causal_windows(), capture_post=True, replay_options=ReplayOptions())
    holder = value.attrs["szse_post_state_frame"]
    columns = ("ts", "event_pos", "best_bid_tick_pre", "best_ask_tick_pre",
               "best_bid_qty_pre", "best_ask_qty_pre")
    projected = holder.project(columns)
    pd.testing.assert_frame_equal(projected, holder.frame.loc[:, list(columns)], check_exact=True)
