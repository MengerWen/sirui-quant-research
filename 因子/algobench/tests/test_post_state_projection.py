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


def test_owned_projection_reuses_scalar_columns_and_isolates_consumer_changes():
    calls = []
    def materialize(*, columns=None):
        calls.append(columns)
        return pd.DataFrame({"event_pos": [1, 2], "quote": [101., 102.]})
    holder = _PostStateFrame.deferred(materialize, projection_factory=materialize)
    value = holder.project(("event_pos", "quote"))
    value.loc[0, "quote"] = -1.
    assert holder.project(("quote",)).quote.tolist() == [101., 102.]
    assert calls == [("event_pos", "quote")]
    holder.transform(lambda value: value.assign(quote=value.quote + 1), projection_columns=("quote",))
    assert holder.project(("quote",)).quote.tolist() == [102., 103.]
    assert len(calls) == 2


def test_owned_scalar_projection_survives_pickle():
    holder = _PostStateFrame.deferred(pd.DataFrame, {"event_pos": [1], "quote": [101.]},
        projection_factory=pd.DataFrame)
    holder.project(("event_pos", "quote"))
    restored = pickle.loads(pickle.dumps(holder))
    assert restored.project(("quote",)).quote.tolist() == [101.]


def test_observable_post_projection_builds_identity_columns_without_book_lists():
    from snapshot.replay.visible import project_observable_post_frame
    calls = []
    frame = pd.DataFrame({"event_pos": [1, 2, 3], "event_leg": ["order", "cancel", "order"],
        "action_order_id": [7, 7, 8], "seq": [11, 12, 13], "qty": [10, 10, 30],
        "quote": [101., 102., 103.], "book": [[1], [2], [3]]})

    def materialize(*, columns=None):
        calls.append(columns)
        return frame.copy() if columns is None else frame.loc[:, list(columns)].copy()

    holder = _PostStateFrame.deferred(materialize, projection_factory=materialize)
    holder.transform(project_observable_post_frame,
        {"visible_quantities": {7: 0, 8: 20}, "removed_cancel_sequences": (12,)},
        projection_columns=("event_leg", "action_order_id", "seq", "qty"))
    projected = holder.project(("event_pos", "quote"))
    assert calls == [("event_pos", "quote", "event_leg", "action_order_id", "seq", "qty")]
    assert projected.event_pos.tolist() == [3]
    pd.testing.assert_frame_equal(projected, holder.frame[["event_pos", "quote"]], check_exact=True)
    assert holder.frame.qty.tolist() == [20]


def test_compiled_post_state_projection_equals_full_materialization():
    from algobench.event_prestate_accel import acceleration_available
    if not acceleration_available():
        pytest.skip("requires the Linux numeric replay runtime")
    from algobench.event_prestate import build_event_prestate
    from algobench.replay_options import ReplayOptions
    from algobench.event_windows import split_event_windows
    from test_event_prestate import _event
    events = pd.DataFrame([
        _event(1, "09:29:59.970", "order", order_id=1, qty=100, price_tick=99, side="B", ord_type="L"),
        _event(2, "09:29:59.980", "order", order_id=2, qty=100, price_tick=102, side="S", ord_type="L"),
        _event(3, "09:30:00.000", "order", order_id=3, qty=20, price_tick=98, side="B", ord_type="L"),
        _event(4, "09:30:01.000", "order", order_id=4, qty=20, price_tick=103, side="S", ord_type="L"),
    ])
    value = build_event_prestate(split_event_windows(events), capture_post=True,
        replay_options=ReplayOptions("szse-matching-episodes-v7", True))
    holder = value.attrs["szse_post_state_frame"]
    columns = ("ts", "event_pos", "best_bid_tick_pre", "best_ask_tick_pre",
               "best_bid_qty_pre", "best_ask_qty_pre")
    projected = holder.project(columns)
    pd.testing.assert_frame_equal(projected, holder.frame.loc[:, list(columns)], check_exact=True)
