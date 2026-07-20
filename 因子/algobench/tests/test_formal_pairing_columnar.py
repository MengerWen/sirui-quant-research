from __future__ import annotations

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from algobench.formal_pairing import build_pair_candidates

from _formal_pairing_reference import (
    REFERENCE_COLUMNS,
    reference_build_pair_candidates,
)


DAY = "2024-01-02"


def _ts(offset_ms: int) -> pd.Timestamp:
    return pd.Timestamp(DAY) + pd.Timedelta(hours=9, minutes=30, milliseconds=offset_ms)


def _order(
    order_id: int,
    submit_seq: int,
    submit_ms: int,
    *,
    side: str = "B",
    qty: float = 100.0,
    price: float = 100.0,
    trades: list[dict[str, object]] | None = None,
    cancels: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_ms),
        "side": side,
        "ord_type": "L",
        "submit_price_tick": price,
        "submit_qty": qty,
        "trade_events": trades or [],
        "cancel_events": cancels or [],
    }


def _cancel(seq: int, time_ms: int, before: float, after: float) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": _ts(time_ms),
        "qty": before - after,
        "remaining_before": before,
        "remaining_after": after,
    }


def _prestate(cancel_seq: int, order_id: int, spread: float = 2.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "seq": cancel_seq,
                "event_leg": "cancel",
                "action_order_id": order_id,
                "spread_ticks_pre": spread,
            }
        ]
    )


def test_frozen_reference_matches_bbb9125_random_small_inputs():
    rng = np.random.default_rng(20260720)
    for _ in range(50):
        cancel_seq = 100
        cancel_ms = 10_000
        orders = [
            _order(
                1,
                10,
                1_000,
                qty=100.0,
                price=100.0,
                cancels=[_cancel(cancel_seq, cancel_ms, 100.0, 0.0)],
            )
        ]
        count = int(rng.integers(1, 9))
        for index in range(count):
            submit_seq = int(rng.integers(11, 150))
            submit_ms = int(rng.integers(1_001, 20_000))
            orders.append(
                _order(
                    index + 2,
                    submit_seq,
                    submit_ms,
                    side=str(rng.choice(["B", "S", "X"])),
                    qty=float(rng.choice([0, 25, 100, 200])),
                    price=float(rng.choice([0, 99, 100, 101])),
                )
            )
        lifecycle = pd.DataFrame(orders)
        expected = reference_build_pair_candidates(
            lifecycle,
            _prestate(cancel_seq, 1),
            max_wall_seconds=10.0,
            max_event_count=50,
        )
        actual = build_pair_candidates(
            lifecycle,
            _prestate(cancel_seq, 1),
            max_wall_seconds=10.0,
            max_event_count=50,
        )
        assert_frame_equal(actual, expected, check_like=False, check_exact=True)


def test_frozen_reference_preserves_closed_wall_and_event_boundaries():
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 103, 11_000),
            _order(3, 104, 11_001),
        ]
    )
    result = reference_build_pair_candidates(
        lifecycle,
        _prestate(100, 1),
        max_wall_seconds=1.0,
        max_event_count=2,
    )
    assert result["replacement_order_id"].tolist() == [2]
    assert tuple(result.columns) == REFERENCE_COLUMNS
