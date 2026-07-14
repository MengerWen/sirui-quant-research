from __future__ import annotations

import pandas as pd
import pytest

from algobench.attention import ATTENTION_FACTOR_COLUMNS, build_attention_stock_day
from algobench.config import load_config


@pytest.fixture(scope="module")
def cfg():
    return load_config("configs/attention13_m202507.yaml")


def _event(
    seq: int,
    seconds: float,
    etype: str,
    *,
    side: str = "",
    price_tick: int = 0,
    qty: int = 100,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    channel_no: int = 1,
    ord_type: str = "",
) -> dict[str, object]:
    return {
        "channel_no": channel_no,
        "seq": seq,
        "ts": pd.Timestamp("2024-01-02 09:30:00") + pd.to_timedelta(seconds, unit="s"),
        "etype": etype,
        "code": "000001",
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
        "phase": "cont",
    }


def attention_events() -> pd.DataFrame:
    rows = [
        _event(1, 0.00, "order", side="B", price_tick=100000, order_id=1, ord_type="L"),
        _event(2, 0.30, "cancel", qty=100, order_id=1),
        _event(3, 0.60, "order", side="B", price_tick=100000, order_id=2, ord_type="L"),
        _event(4, 0.80, "cancel", qty=100, order_id=2),
        _event(5, 0.90, "order", side="B", price_tick=100000, order_id=3, ord_type="L"),
        _event(6, 1.10, "cancel", qty=100, order_id=3),
        _event(7, 1.20, "order", side="B", price_tick=100000, order_id=4, ord_type="L"),
        _event(8, 1.40, "cancel", qty=100, order_id=4),
        _event(9, 4.00, "order", side="S", price_tick=101000, qty=200, order_id=5, ord_type="L"),
        _event(10, 5.50, "cancel", qty=200, order_id=5),
        _event(11, 7.00, "order", side="S", price_tick=101000, qty=300, order_id=6, ord_type="L"),
        _event(12, 8.00, "order", side="B", price_tick=0, qty=150, order_id=7, ord_type="M"),
        _event(13, 8.01, "trade", price_tick=100500, qty=150, bid_id=7, ask_id=6),
    ]
    return pd.DataFrame(rows)


def test_attention_shares_trace_sets_and_market_order_amount(cfg):
    result = build_attention_stock_day(attention_events(), code="000001", date="2024-01-02", cfg=cfg)
    row = result.row.iloc[0]
    assert row["factor_status"] == "ok"
    assert row["order_count"] == 7
    assert row["amount_weight_coverage"] == pytest.approx(1.0)
    assert 0 <= row["attn__ee_count_share"] <= 1
    assert 0 <= row["attn__core_union_qty_share"] <= 1
    assert row["attn__core_union_count_share"] >= row["attn__ee_count_share"]
    assert row["attn__core_union_count_share"] >= row["attn__sruns_count_share"]
    assert row["attn__ee_count_share"] >= row["attn__fast_cancel_1s_count_share"]
    assert bool(result.order_flags["flag_ee"].any())
    assert bool(result.order_flags["flag_ccp_sruns"].any())
    assert bool((result.order_flags["flag_ee"] & result.order_flags["flag_ccp_sruns"]).any())


def test_lifecycle_masks_cover_registered_windows_and_taker(cfg):
    result = build_attention_stock_day(attention_events(), code="000001", date="2024-01-02", cfg=cfg)
    flags = result.order_flags.set_index("order_id")

    assert bool(flags.loc[1, "flag_fast_cancel_500ms"])
    assert bool(flags.loc[1, "flag_fast_cancel_1s"])
    assert bool(flags.loc[1, "flag_fast_cancel_2s"])
    assert bool(flags.loc[1, "flag_fast_cancel_10s"])
    assert bool(flags.loc[1, "flag_cancel_any"])

    assert not bool(flags.loc[5, "flag_fast_cancel_500ms"])
    assert not bool(flags.loc[5, "flag_fast_cancel_1s"])
    assert bool(flags.loc[5, "flag_fast_cancel_2s"])
    assert bool(flags.loc[5, "flag_fast_cancel_10s"])
    assert bool(flags.loc[5, "flag_cancel_any"])

    for trace in (
        "fast_cancel_500ms",
        "fast_cancel_1s",
        "fast_cancel_2s",
        "fast_cancel_10s",
        "cancel_any",
    ):
        assert not bool(flags.loc[6, f"flag_{trace}"])
    assert bool(flags.loc[7, "flag_taker"])


def test_all_registered_shares_obey_bounds_and_nested_relations_per_weight(cfg):
    result = build_attention_stock_day(attention_events(), code="000001", date="2024-01-02", cfg=cfg)
    row = result.row.iloc[0]

    shares = row[list(ATTENTION_FACTOR_COLUMNS)].astype(float)
    assert len(shares) == 27
    assert shares.dropna().between(0.0, 1.0, inclusive="both").all()
    for weight in ("count", "qty", "amount"):
        values = [
            row[f"attn__fast_cancel_500ms_{weight}_share"],
            row[f"attn__fast_cancel_1s_{weight}_share"],
            row[f"attn__fast_cancel_2s_{weight}_share"],
            row[f"attn__fast_cancel_10s_{weight}_share"],
            row[f"attn__cancel_any_{weight}_share"],
        ]
        assert values == sorted(values)
        assert row[f"attn__fast_cancel_1s_{weight}_share"] <= row[f"attn__ee_{weight}_share"]
        assert row[f"attn__core_union_{weight}_share"] >= row[f"attn__ee_{weight}_share"]
        assert row[f"attn__core_union_{weight}_share"] >= row[f"attn__sruns_{weight}_share"]

    for trace in (
        "ee",
        "fast_cancel_500ms",
        "fast_cancel_1s",
        "fast_cancel_2s",
        "fast_cancel_10s",
        "cancel_any",
        "taker",
        "sruns",
        "core_union",
    ):
        assert row[f"{trace}_order_count"] == int(result.order_flags[f"flag_{trace}"].sum())


def test_successful_zero_hits_are_zero_not_missing(cfg):
    events = pd.DataFrame(
        [_event(1, 0.0, "order", side="B", price_tick=100000, order_id=1, ord_type="L")]
    )
    row = build_attention_stock_day(events, code="000001", date="2024-01-02", cfg=cfg).row.iloc[0]
    assert row["factor_status"] == "ok"
    assert (row[list(ATTENTION_FACTOR_COLUMNS)].astype(float) == 0.0).all()


def test_empty_and_technical_failure_are_never_zero_filled(cfg):
    empty = build_attention_stock_day(pd.DataFrame(), code="000001", date="2024-01-02", cfg=cfg).row.iloc[0]
    assert empty["factor_status"] == "empty"
    assert empty[list(ATTENTION_FACTOR_COLUMNS)].isna().all()

    broken = build_attention_stock_day(
        pd.DataFrame({"ts": [pd.Timestamp("2024-01-02 09:30:00")]}),
        code="000001",
        date="2024-01-02",
        cfg=cfg,
    ).row.iloc[0]
    assert broken["factor_status"] == "error"
    assert "missing required columns" in broken["factor_error"]
    assert broken[list(ATTENTION_FACTOR_COLUMNS)].isna().all()
