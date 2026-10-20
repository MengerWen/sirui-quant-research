from __future__ import annotations

import pandas as pd
import pytest

from algobench.replay_options import ReplayOptions

from algobench.event_prestate import build_event_prestate
from algobench.event_windows import split_event_windows
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_lifecycle import (
    FORMAL_LIFECYCLE_COLUMNS,
    build_formal_lifecycle,
    build_pair_lifecycle,
    write_formal_lifecycle,
)


DAY = "2024-01-02"
CODE = "000001"
CHANNEL = 2014


def _event(
    seq: int,
    time: str,
    etype: str,
    *,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
    vendor_aggressor_side_raw: object = pd.NA,
    vendor_cancel_side_raw: object = pd.NA,
) -> dict[str, object]:
    return {
        "channel_no": CHANNEL,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {time}"),
        "etype": etype,
        "code": CODE,
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
        "vendor_aggressor_side_raw": vendor_aggressor_side_raw,
        "vendor_cancel_side_raw": vendor_cancel_side_raw,
    }


def _synthetic_windows():
    events = pd.DataFrame(
        [
            # Context exists only to recover the action-before book.
            _event(1, "09:29:59.998", "order", order_id=901, qty=100, price_tick=99, side="B", ord_type="L"),
            _event(2, "09:29:59.999", "order", order_id=900, qty=100, price_tick=101, side="S", ord_type="L"),
            # Partial fill followed by cancellation.
            _event(10, "09:30:00.000", "order", order_id=1, qty=100, price_tick=101, side="B", ord_type="L"),
            _event(11, "09:30:00.010", "trade", bid_id=1, ask_id=900, qty=40, price_tick=101),
            _event(12, "09:30:00.020", "cancel", order_id=1, qty=60),
            # Two partial cancellations, each applied to the prior remaining.
            _event(20, "09:31:00.000", "order", order_id=2, qty=100, price_tick=102, side="S", ord_type="L"),
            _event(21, "09:31:00.010", "cancel", order_id=2, qty=30),
            _event(22, "09:31:00.020", "cancel", order_id=2, qty=70),
            # Still live at the hard observation endpoint.
            _event(90, "10:29:59.999", "order", order_id=3, qty=50, price_tick=90, side="B", ord_type="L"),
            # Unclipped over-reduction.
            _event(40, "09:32:00.000", "order", order_id=4, qty=50, price_tick=110, side="S", ord_type="L"),
            _event(41, "09:32:00.010", "cancel", order_id=4, qty=60),
            # One side of the trade is missing: never infer the other side as maker.
            _event(50, "09:33:00.000", "order", order_id=5, qty=20, price_tick=101, side="B", ord_type="L"),
            _event(51, "09:33:00.010", "trade", bid_id=5, ask_id=999, qty=10, price_tick=101),
            # A child event after physical termination is retained as an error.
            _event(60, "09:34:00.000", "order", order_id=6, qty=10, price_tick=101, side="B", ord_type="L"),
            _event(61, "09:34:00.010", "trade", bid_id=6, ask_id=900, qty=10, price_tick=101),
            _event(62, "09:34:00.020", "cancel", order_id=6, qty=1),
            # Later submit_seq points to the bid, but its price contradicts the pre-BBO.
            _event(70, "09:35:00.000", "order", order_id=7, qty=10, price_tick=90, side="B", ord_type="L"),
            _event(71, "09:35:00.010", "trade", bid_id=7, ask_id=900, qty=10, price_tick=101),
            # Market order: price zero is not treated as a real price.
            _event(80, "09:36:00.000", "order", order_id=8, qty=10, price_tick=0, side="B", ord_type="M"),
            _event(81, "09:36:00.010", "trade", bid_id=8, ask_id=900, qty=10, price_tick=101),
            # Exactly 10:30 is forbidden and must not change order 3.
            _event(100, "10:30:00.000", "cancel", order_id=3, qty=50),
        ]
    )
    return split_event_windows(events)


def _diagnostic_prestate(windows):
    """异常账本使用显式原版本前态，不签发原生回放认证。"""
    return build_event_prestate(windows, replay_options=ReplayOptions())


def _diagnostic_lifecycle(windows):
    return build_formal_lifecycle(windows, event_prestate=_diagnostic_prestate(windows))


def test_native_prestate_rejects_incomplete_diagnostic_source():
    with pytest.raises(ValueError, match='unknown order references'):
        build_event_prestate(_synthetic_windows())


def _by_id(lifecycle: pd.DataFrame, order_id: int) -> pd.Series:
    return lifecycle.loc[lifecycle["order_id"].eq(order_id)].iloc[0]


def test_phase_projection_preserves_full_ledger_quality_and_anomalies():
    from algobench.formal_lifecycle import build_cancel_phase_lifecycle
    windows = _synthetic_windows()
    full = _diagnostic_lifecycle(windows)
    phase = build_cancel_phase_lifecycle(windows)
    expected = full[list(phase.columns)].sort_values("order_id").reset_index(drop=True)
    observed = phase.sort_values("order_id").reset_index(drop=True)
    pd.testing.assert_frame_equal(observed, expected)


def test_open3m_lifecycle_ends_at_0933_and_ignores_later_children() -> None:
    open3m = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    events = pd.DataFrame(
        [
            _event(1, "09:29:59.999", "order", order_id=900, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(2, "09:32:59.999", "order", order_id=3, qty=50, price_tick=100, side="B", ord_type="L"),
            _event(3, "09:33:00.000", "cancel", order_id=3, qty=50),
            _event(4, "09:44:00.000", "order", order_id=4, qty=1, price_tick=1, side="B", ord_type="L"),
        ]
    )

    lifecycle = build_formal_lifecycle(split_event_windows(events, window_spec=open3m))

    assert lifecycle["order_id"].tolist() == [3]
    row = lifecycle.iloc[0]
    assert row["live_qty"] == 50
    assert row["end_state"] == "live_at_0933"
    assert row["terminal_reason"] == "observation_end_0933"
    assert row["terminal_ts"] == pd.Timestamp(f"{DAY} 09:33:00")
    assert lifecycle.attrs["window"] == "win_0930_0933"
    assert lifecycle.attrs["child_event_window_spec_hash"] == open3m.spec_hash


def test_formal_lifecycle_emits_only_evidence_orders_and_required_schema():
    lifecycle = _diagnostic_lifecycle(_synthetic_windows())

    assert tuple(lifecycle.columns) == FORMAL_LIFECYCLE_COLUMNS
    assert lifecycle["order_id"].tolist() == [1, 2, 4, 5, 6, 7, 8, 3]
    assert 900 not in set(lifecycle["order_id"])
    assert lifecycle["date"].unique().tolist() == [DAY]
    assert lifecycle["code"].unique().tolist() == [CODE]
    assert lifecycle["channel_no"].unique().tolist() == [CHANNEL]


def test_pair_lifecycle_preserves_every_pair_consumed_value():
    windows = _synthetic_windows()
    full = _diagnostic_lifecycle(windows)
    projected = build_pair_lifecycle(
        windows,
        event_prestate=_diagnostic_prestate(windows),
    )

    scalar_columns = [
        "date",
        "code",
        "channel_no",
        "order_id",
        "submit_seq",
        "submit_ts",
        "side",
        "ord_type",
        "submit_price_tick",
        "submit_qty",
        "pre_best_bid_tick",
        "pre_best_ask_tick",
        "effective_price_tick_pre",
        "amount_reference_price_tick_pre",
    ]
    pd.testing.assert_frame_equal(
        full[scalar_columns], projected[scalar_columns], check_exact=True
    )
    for expected, actual in zip(full.trade_events, projected.trade_events):
        assert actual == [
            {"seq": event["seq"], "qty": event["qty"]} for event in expected
        ]
    for expected, actual in zip(full.cancel_events, projected.cancel_events):
        assert actual == [
            {
                key: event[key]
                for key in (
                    "seq",
                    "ts",
                    "qty",
                    "remaining_before",
                    "remaining_after",
                )
            }
            for event in expected
        ]
    assert projected.attrs["lifecycle_projection"] == "pair_candidate_v1"


def test_partial_fill_then_cancel_has_ordered_children_and_true_terminal_event():
    row = _by_id(_diagnostic_lifecycle(_synthetic_windows()), 1)

    assert row["submit_seq"] == 10
    assert row["submit_qty"] == 100
    assert row["trade_events"] == [
        {
            "seq": 11,
            "ts": pd.Timestamp(f"{DAY} 09:30:00.010"),
            "qty": 40,
            "price_tick": 101,
            "side_role": "bid",
            "counterparty_order_id": 900,
            "remaining_before": 100,
            "remaining_after": 60,
            "formal_aggressor_determined": True,
            "formal_aggressor_order_id": 1,
            "formal_aggressor_side": "B",
            "formal_aggressor_reason": "consistent_submit_bbo_ord_type_seq",
            "vendor_aggressor_side_raw": None,
            "vendor_agrees_formal": "vendor_missing",
        }
    ]
    assert row["cancel_events"] == [
        {
            "seq": 12,
            "ts": pd.Timestamp(f"{DAY} 09:30:00.020"),
            "qty": 60,
            "remaining_before": 60,
            "remaining_after": 0,
            "vendor_cancel_side_raw": None,
        }
    ]
    assert row["first_trade_seq"] == row["last_trade_seq"] == 11
    assert row["first_cancel_seq"] == row["last_cancel_seq"] == 12
    assert row["traded_qty"] == 40
    assert row["cancelled_qty"] == 60
    assert row["live_qty"] == 0
    assert row["fill_ratio"] == 0.4
    assert row["cancel_ratio"] == 0.6
    assert row["terminal_seq"] == 12
    assert row["terminal_ts"] == pd.Timestamp(f"{DAY} 09:30:00.020")
    assert row["terminal_reason"] == "last_cancel"
    assert row["end_state"] == "partial_cancelled"
    assert bool(row["conservation_ok"])
    assert bool(row["ref_complete"])
    assert row["anomaly_reasons"] == []
    assert bool(row["observable_for_lifecycle"])


def test_repeated_partial_cancels_use_the_current_remaining():
    row = _by_id(_diagnostic_lifecycle(_synthetic_windows()), 2)

    assert [(event["remaining_before"], event["remaining_after"]) for event in row["cancel_events"]] == [
        (100, 70),
        (70, 0),
    ]
    assert row["first_cancel_seq"] == 21
    assert row["last_cancel_seq"] == 22
    assert row["cancelled_qty"] == 100
    assert row["end_state"] == "unfilled_cancelled"


def test_live_order_stops_at_1030_and_never_consumes_future_forbidden():
    row = _by_id(_diagnostic_lifecycle(_synthetic_windows()), 3)

    assert row["cancel_events"] == []
    assert row["live_qty"] == 50
    assert pd.isna(row["terminal_seq"])
    assert row["terminal_ts"] == pd.Timestamp(f"{DAY} 10:30:00")
    assert row["terminal_reason"] == "observation_end_1030"
    assert row["end_state"] == "live_at_1030"


def test_over_reduction_and_duplicate_terminal_are_never_clipped_or_observable():
    lifecycle = _diagnostic_lifecycle(_synthetic_windows())
    over = _by_id(lifecycle, 4)
    duplicate = _by_id(lifecycle, 6)

    assert over["cancel_events"][0]["remaining_after"] == -10
    assert over["live_qty"] == -10
    assert over["cancel_ratio"] == 1.2
    assert not bool(over["conservation_ok"])
    assert "over_reduction:cancel:seq=41" in over["anomaly_reasons"]
    assert "negative_remaining:cancel:seq=41" in over["anomaly_reasons"]
    assert not bool(over["observable_for_lifecycle"])

    assert duplicate["trade_events"][0]["remaining_after"] == 0
    assert duplicate["cancel_events"][0]["remaining_before"] == 0
    assert duplicate["cancel_events"][0]["remaining_after"] == -1
    assert "duplicate_terminal:cancel:seq=62" in duplicate["anomaly_reasons"]
    assert not bool(duplicate["observable_for_lifecycle"])


def test_formal_aggressor_is_undetermined_on_missing_refs_or_conflict():
    lifecycle = _diagnostic_lifecycle(_synthetic_windows())
    missing = _by_id(lifecycle, 5)
    conflict = _by_id(lifecycle, 7)
    market = _by_id(lifecycle, 8)

    assert not bool(missing["ref_complete"])
    assert "missing_order_ref:trade:ask_id=999:seq=51" in missing["anomaly_reasons"]
    missing_trade = missing["trade_events"][0]
    assert not missing_trade["formal_aggressor_determined"]
    assert missing_trade["formal_aggressor_order_id"] is None
    assert missing_trade["formal_aggressor_reason"] == "missing_order_reference"

    conflict_trade = conflict["trade_events"][0]
    assert not conflict_trade["formal_aggressor_determined"]
    assert conflict_trade["formal_aggressor_order_id"] is None
    assert conflict_trade["formal_aggressor_reason"] == "conflict_non_marketable_limit"

    market_trade = market["trade_events"][0]
    assert market["ord_type"] == "M"
    assert market["submit_price_tick"] == 0
    assert market["amount_reference_price_tick_pre"] == 101
    assert market["amount_reference_reason_pre"] == "opponent_bbo"
    assert bool(market["count_eligible_pre"])
    assert bool(market["qty_eligible_pre"])
    assert bool(market["amount_eligible_pre"])
    assert market_trade["formal_aggressor_determined"]
    assert market_trade["formal_aggressor_order_id"] == 8


def test_vendor_aggressor_cross_validation_emits_all_five_states():
    events = pd.DataFrame(
        [
            _event(1, "09:29:59.998", "order", order_id=901, qty=100, price_tick=99, side="B", ord_type="L"),
            _event(2, "09:29:59.999", "order", order_id=900, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(10, "09:30:00.000", "order", order_id=10, qty=1, price_tick=101, side="B", ord_type="L"),
            _event(11, "09:30:00.001", "trade", bid_id=10, ask_id=900, qty=1, price_tick=101, vendor_aggressor_side_raw="B"),
            _event(20, "09:30:01.000", "order", order_id=20, qty=1, price_tick=101, side="B", ord_type="L"),
            _event(21, "09:30:01.001", "trade", bid_id=20, ask_id=900, qty=1, price_tick=101, vendor_aggressor_side_raw="S"),
            _event(30, "09:30:02.000", "order", order_id=30, qty=1, price_tick=101, side="B", ord_type="L"),
            _event(31, "09:30:02.001", "trade", bid_id=30, ask_id=900, qty=1, price_tick=101, vendor_aggressor_side_raw="N"),
            _event(40, "09:30:03.000", "order", order_id=40, qty=1, price_tick=90, side="B", ord_type="L"),
            _event(41, "09:30:03.001", "trade", bid_id=40, ask_id=900, qty=1, price_tick=101, vendor_aggressor_side_raw="B"),
            _event(50, "09:30:04.000", "order", order_id=50, qty=1, price_tick=101, side="B", ord_type="L"),
            _event(51, "09:30:04.001", "trade", bid_id=50, ask_id=900, qty=1, price_tick=101),
        ]
    )

    lifecycle = _diagnostic_lifecycle(split_event_windows(events))
    states = {
        order_id: _by_id(lifecycle, order_id)["trade_events"][0]["vendor_agrees_formal"]
        for order_id in (10, 20, 30, 40, 50)
    }

    assert states == {
        10: "agree",
        20: "disagree",
        30: "vendor_n",
        40: "formal_undetermined",
        50: "vendor_missing",
    }


def test_cross_side_mismatch_is_recorded_and_excluded_from_observable_orders():
    events = pd.DataFrame(
        [
            _event(10, "09:30:00.000", "order", order_id=10, qty=100, price_tick=100, side="B", ord_type="L"),
            _event(11, "09:30:00.001", "cancel", order_id=10, qty=100, vendor_cancel_side_raw="S"),
        ]
    )

    row = _by_id(build_formal_lifecycle(split_event_windows(events)), 10)

    assert row["cancel_events"][0]["vendor_cancel_side_raw"] == "S"
    assert "cross_side_mismatch:cancel:vendor_side=S:order_side=B:seq=11" in row[
        "anomaly_reasons"
    ]
    assert not bool(row["observable_for_lifecycle"])


def test_formal_lifecycle_writer_uses_new_window_directory(tmp_path):
    lifecycle = _diagnostic_lifecycle(_synthetic_windows())

    path = write_formal_lifecycle(lifecycle, tmp_path, config_hash="test-hash")

    assert "win_0930_1030" in path.parts
    assert path == (
        tmp_path
        / "lifecycle"
        / "win_0930_1030"
        / f"code={CODE}"
        / f"date={DAY}"
        / "lifecycle.parquet"
    )
    restored = pd.read_parquet(path)
    assert restored["order_id"].tolist() == lifecycle["order_id"].tolist()
    assert path.with_name(f"{path.name}.meta.json").exists()
