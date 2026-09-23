"""核验还原审计中的数量边界及全天数据用途。"""
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from audit_sse_reconstitution_reference import lifecycle_counts


def event(seq, etype, qty, *, oid=0, bid=0, ask=0, side="S", stamp="09:30:09.280"):
    return dict(seq=seq, etype=etype, qty=qty, order_id=oid, bid_id=bid, ask_id=ask,
                side=side, ts=pd.Timestamp("2024-10-09 "+stamp), channel_no=1, ord_type="L")


def test_initial_quantity_uses_only_trades_before_residual():
    events = pd.DataFrame([
        event(1, "order", 100, oid=11, side="B"),
        event(2, "order", 200, oid=12, side="B"),
        event(3, "trade", 100, bid=11, ask=20),
        event(4, "trade", 200, bid=12, ask=20),
        event(5, "order", 81600, oid=20),
        event(6, "trade", 300, bid=30, ask=20, side="B"),
    ])
    result = lifecycle_counts(events, "2024-10-09")
    assert result["initial_trade_plus_residual_qty"] == 81900
    assert result["all_day_trade_plus_residual_overcount_qty"] == 300
    assert result["initial_trade_plus_residual_orders"] == 1
    assert result["execution_only_orders_full_day"] == 1
    assert result["residual_orders_with_subsequent_trade"] == 1
    assert result["trade_legs_without_add_or_initial_active"] == 0


def test_full_day_flags_residual_published_after_factor_cutoff():
    events = pd.DataFrame([
        event(1, "order", 100, oid=10, side="B", stamp="09:34:59.990"),
        event(2, "trade", 100, bid=10, ask=20, stamp="09:34:59.999"),
        event(3, "order", 50, oid=20, stamp="09:35:00.010"),
        event(4, "cancel", 50, oid=20, stamp="09:35:00.020"),
    ])
    result = lifecycle_counts(events, "2024-10-09")
    assert result["prefix_execution_only_orders"] == 1
    assert result["prefix_execution_only_with_later_day_add"] == 1
    assert result["prefix_execution_only_with_later_day_cancel"] == 1
    assert result["execution_only_orders_full_day"] == 0
    assert result["cancel_messages_within_10ms_of_add"] == 1
    assert result["remainder_cancel_reason_identified"] is False


def test_cancel_without_native_add_is_reported():
    events = pd.DataFrame([
        event(1, "order", 100, oid=10, side="B"),
        event(2, "trade", 100, bid=10, ask=20),
        event(3, "cancel", 50, oid=20),
    ])
    result = lifecycle_counts(events, "2024-10-09")
    assert result["cancel_messages_without_any_day_add"] == 1
    assert result["execution_only_orders_with_cancel"] == 1
