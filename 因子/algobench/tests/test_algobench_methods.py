from __future__ import annotations

import pandas as pd

from algobench.bars import sample_bars
from algobench.data import build_lifecycle, extend_lifecycle
from algobench.methods.m1_ee import EEMethod
from algobench.methods.m2_kx import KXMethod
from algobench.methods.m3_ccp import CCPMethod
from algobench.methods.m4_kkst import KKSTMethod
from algobench.methods.m5_hjm import HJMMethod
from algobench.methods.m6_gb import GBMethod, make_seed_labels, train_global_gb


def synthetic_events() -> pd.DataFrame:
    rows = [
        _row(1, "09:30:00.000", "order", "B", 10000, 1000, 1),
        _row(2, "09:30:00.100", "order", "S", 10010, 1000, 2),
        _row(3, "09:30:00.200", "cancel", "", 0, 1000, 1),
        _row(4, "09:30:00.250", "order", "B", 10000, 1000, 3),
        _row(5, "09:30:00.400", "cancel", "", 0, 1000, 3),
        _row(6, "09:30:01.000", "order", "B", 10010, 1000, 4),
        _trade(7, "09:30:01.020", 4, 2, 1000, 10010),
        _row(8, "09:30:02.000", "order", "S", 10020, 1000, 5),
        _row(9, "09:30:02.200", "cancel", "", 0, 1000, 5),
        _row(10, "09:30:02.300", "order", "S", 10020, 1000, 6),
        _row(11, "09:30:02.500", "cancel", "", 0, 1000, 6),
        _row(12, "09:30:03.000", "order", "B", 9990, 2000, 7),
    ]
    ev = pd.DataFrame(rows)
    ev["ts"] = pd.to_datetime("2024-01-02 " + ev["time"])
    ev = ev.drop(columns=["time"])
    ev["phase"] = "cont"
    ev["event_pos"] = range(len(ev))
    return ev


def _row(seq, time, etype, side, price, qty, order_id):
    return {
        "channel_no": 1,
        "seq": seq,
        "time": time,
        "etype": etype,
        "code": "000001",
        "side": side,
        "price_tick": price,
        "qty": qty,
        "order_id": order_id if etype != "trade" else 0,
        "bid_id": 0,
        "ask_id": 0,
        "ord_type": "L" if etype == "order" else "",
    }


def _trade(seq, time, bid_id, ask_id, qty, price):
    row = _row(seq, time, "trade", "", price, qty, 0)
    row["bid_id"] = bid_id
    row["ask_id"] = ask_id
    return row


def test_lifecycle_extension_has_gb_columns():
    ev = synthetic_events()
    life = build_lifecycle(ev)
    assert {"bbo_diff_ticks", "depth_rank", "life_s", "end_state", "qty_scaled", "tod_bucket"}.issubset(life.columns)
    first = life[life["order_id"] == 1].iloc[0]
    assert first["end_state"] == "cancelled"
    assert first["life_s"] == 0.2


def test_units_round_price_and_expired_life_are_not_degenerate():
    rows = [
        _row(1, "09:30:00.000", "order", "B", 123400, 100, 1),
        _row(2, "09:30:00.010", "order", "S", 123500, 100, 2),
        _row(3, "09:30:01.000", "order", "B", 123450, 100, 3),
    ]
    ev = pd.DataFrame(rows)
    ev["ts"] = pd.to_datetime("2024-01-02 " + ev["time"])
    ev = ev.drop(columns=["time"])
    ev["phase"] = "cont"
    ev["event_pos"] = range(len(ev))
    life = build_lifecycle(ev)
    later = life[life["order_id"] == 3].iloc[0]
    assert later["bbo_diff_ticks"] == -0.5
    assert bool(life.loc[life["order_id"] == 3, "is_round_price"].iloc[0]) is False
    assert life.loc[life["order_id"] == 1, "life_s"].iloc[0] > 3600


def test_m1_ee_flags_fast_cancel_and_linked_order():
    ev = synthetic_events()
    life = build_lifecycle(ev)
    method = EEMethod({"fast_window_s": 1, "link_window_s": 1, "require_same_channel": True})
    flags = method.order_flags(ev, life)
    assert bool(flags.loc[flags["order_id"] == 1, "flag_ee_step1"].iloc[0])
    assert bool(flags.loc[flags["order_id"] == 3, "flag_ee_step2"].iloc[0])
    metrics = method.stock_metrics(ev, life, None, None)
    assert metrics["ee__hft_ratio"].iloc[0] > 0


def test_m2_kx_outputs_otr_and_short_cancel_rate():
    ev = synthetic_events()
    life = build_lifecycle(ev)
    bars = sample_bars(ev)
    method = KXMethod({"otr_bucket_s": 600, "short_life_thresholds_s": [1, 10], "burst_window_s": 5, "burst_min_moves": 30, "fade_window_s": 1})
    metrics = method.stock_metrics(ev, life, None, bars)
    assert metrics["kx__otr_day"].iloc[0] > 0
    assert metrics["kx__short_cancel_lt_1s"].iloc[0] > 0


def test_m3_ccp_bucket_panel_and_flags():
    ev = synthetic_events()
    life = build_lifecycle(ev)
    bars = sample_bars(ev)
    method = CCPMethod({"bucket_s": 60, "near_bbo_ticks": 10, "fast_window_s": 1, "resp_window_s": 1, "sruns_link_window_ms": 1000, "sruns_qty_tol": 0.0, "sruns_abs_qty_tol_lots": 0, "sruns_price_band_ticks": None, "sruns_require_same_channel": False, "run_min_len_msg": 2, "flick_sub_bucket_s": 1})
    bucket = method.bucket_metrics(ev, life, bars)
    assert {"ccp__mess", "ccp__can", "ccp__fleet", "ccp__ioc", "ccp__sruns_all", "ccp__sruns", "ccp__sruns_msg10", "ccp__sruns_wt", "ccp__quoteint", "ccp__flick"}.issubset(bucket.columns)
    cancelled_fast = life["end_state"].isin(["cancelled", "partial_cancelled"]) & life["life_s"].lt(1)
    assert bucket["ccp__fleet"].sum() <= cancelled_fast.sum()
    assert bucket["ccp__sresp"].sum() < bucket["ccp__mess"].sum()
    flags = method.order_flags(ev, life)
    assert "flag_ccp_sruns" in flags


def test_m3_ccp_sruns_filters_by_message_count_not_order_count():
    rows = [
        _row(1, "09:30:00.000", "order", "B", 10000, 100, 1),
        _row(2, "09:30:00.010", "cancel", "", 0, 100, 1),
        _row(3, "09:30:00.020", "order", "B", 10000, 100, 3),
        _row(4, "09:30:00.030", "cancel", "", 0, 100, 3),
        _row(5, "09:30:00.040", "order", "B", 10000, 100, 5),
        _row(6, "09:30:00.050", "cancel", "", 0, 100, 5),
    ]
    ev = pd.DataFrame(rows)
    ev["ts"] = pd.to_datetime("2024-01-02 " + ev["time"])
    ev = ev.drop(columns=["time"])
    ev["phase"] = "cont"
    ev["event_pos"] = range(len(ev))
    life = build_lifecycle(ev)
    base = {"bucket_s": 60, "near_bbo_ticks": 10, "fast_window_s": 1, "resp_window_s": 1, "sruns_link_window_ms": 1000, "sruns_qty_tol": 0.0, "sruns_abs_qty_tol_lots": 0, "sruns_price_band_ticks": None, "sruns_require_same_channel": False, "flick_sub_bucket_s": 1}
    count_in = CCPMethod({**base, "run_min_len_msg": 6}).bucket_metrics(ev, life, None)
    count_out = CCPMethod({**base, "run_min_len_msg": 7}).bucket_metrics(ev, life, None)
    assert int(count_in["ccp__sruns"].sum()) == 1
    assert int(count_out["ccp__sruns"].sum()) == 0
    assert int(count_in["ccp__sruns_all"].sum()) == 1
    assert int(count_in["ccp__sruns_wt"].sum()) == 2


def test_ccp_sresp_counts_window_responses_not_improvements():
    rows = [
        _row(1, "09:30:00.000", "order", "B", 10000, 100, 1),
        _row(2, "09:30:00.001", "order", "S", 10100, 100, 2),
        _row(3, "09:30:01.000", "order", "B", 10050, 100, 3),
        _row(4, "09:30:01.200", "order", "B", 10040, 100, 4),
        _row(5, "09:30:02.500", "order", "B", 10030, 100, 5),
    ]
    ev = pd.DataFrame(rows)
    ev["ts"] = pd.to_datetime("2024-01-02 " + ev["time"])
    ev = ev.drop(columns=["time"])
    ev["phase"] = "cont"
    ev["event_pos"] = range(len(ev))
    life = build_lifecycle(ev)
    one_second = CCPMethod({"bucket_s": 60, "near_bbo_ticks": 10, "fast_window_s": 1, "resp_window_s": 1, "sruns_link_window_ms": 1000, "run_min_len_msg": 2, "flick_sub_bucket_s": 1})
    short_window = CCPMethod({"bucket_s": 60, "near_bbo_ticks": 10, "fast_window_s": 1, "resp_window_s": 0.1, "sruns_link_window_ms": 1000, "run_min_len_msg": 2, "flick_sub_bucket_s": 1})
    assert one_second._sresp_events(ev, life)["response_kind"].tolist() == ["same_side_order"]
    assert short_window._sresp_events(ev, life).empty


def test_kx_burst_uses_event_l1_not_1s_bars():
    rows = []
    for i in range(40):
        side = "B" if i % 2 == 0 else "S"
        price = 10000 + i * 100 if side == 'B' else 20000 - i * 100
        rows.append(_row(i + 1, f"09:30:00.{i:03d}", "order", side, price, 100, i + 1))
    ev = pd.DataFrame(rows)
    ev["ts"] = pd.to_datetime("2024-01-02 " + ev["time"])
    ev = ev.drop(columns=["time"])
    ev["phase"] = "cont"
    ev["event_pos"] = range(len(ev))
    life = build_lifecycle(ev)
    method = KXMethod({"otr_bucket_s": 600, "short_life_thresholds_s": [1, 10], "burst_window_s": 5, "burst_min_moves": 5, "fade_window_s": 1})
    metrics = method.stock_metrics(ev, life, None, None)
    assert metrics["kx__burst_count"].iloc[0] == 1
    assert metrics["kx__burst_seconds"].iloc[0] > 0


def test_hjm_uses_taker_side_for_positive_effective_spread():
    ev = synthetic_events()
    life = build_lifecycle(ev)
    bars = sample_bars(ev)
    hjm = HJMMethod({"realized_spread_horizon_s": 300}).stock_metrics(ev, life, None, bars)
    assert hjm["hjm__espread_bps"].iloc[0] >= 0


def test_m4_m5_m6_smoke_outputs():
    ev = synthetic_events()
    life = build_lifecycle(ev)
    ee = EEMethod({"fast_window_s": 1, "link_window_s": 1, "require_same_channel": True}).order_flags(ev, life)
    life = life.merge(ee, on="order_id", how="left")
    bars = sample_bars(ev)
    kkst = KKSTMethod({"snipe_k_trades": 2, "resp_window_s": 1, "regression_lags_s": 3}).stock_metrics(ev, life, None, bars)
    hjm = HJMMethod({"realized_spread_horizon_s": 300}).stock_metrics(ev, life, None, bars)
    gb = GBMethod({"enabled": True, "random_state": 1, "max_leaf_nodes": 4, "positive_run_min_len": 2, "negative_life_s": 0.1, "winsor_quantile": 0.9998})
    gflags = gb.order_flags(ev, life)
    assert "kkst__aggressive_ratio_flagged" in kkst
    assert "hjm__espread_bps" in hjm
    assert {"score_gb", "gb_seed_label"}.issubset(gflags.columns)


def test_gb_negative_seed_is_not_limited_to_round_prices():
    life = pd.DataFrame(
        {
            "order_id": [1, 2, 3],
            "life_s": [200.0, 200.0, 0.2],
            "end_state": ["expired_eod", "filled", "cancelled"],
            "qty_scaled": [0.5, 0.8, 0.5],
            "is_round_price": [False, True, False],
            "flag_ee_step1": [False, False, True],
            "flag_ccp_sruns": [False, False, False],
        }
    )
    labels = make_seed_labels(life, negative_life_s=120)
    assert labels.set_index("order_id").loc[1, "gb_seed_label"] == 0
    assert labels.set_index("order_id").loc[3, "gb_seed_label"] == 1


def test_gb_grayzone_and_rules_are_informative():
    rows = []
    for i in range(60):
        cycle = i % 10
        label = 1 if cycle in {0, 1} else 0 if cycle in {8, 9} else -1
        rows.append(
            {
                "code": "000001",
                "date": "2024-01-02" if i < 30 else "2024-01-03",
                "order_id": i + 1,
                "gb_seed_label": label,
                "life_s": float(1 + cycle * 20),
                "bbo_diff_ticks": float(i % 5),
                "depth_rank": i % 3 + 1,
                "qty_scaled": 0.5 + (i % 4) * 0.1,
                "fill_ratio": 0.0 if i % 3 else 1.0,
                "is_taker": i % 5 == 0,
                "is_round_price": i % 6 == 0,
                "side": "B" if i % 2 else "S",
                "ord_type": "L",
                "end_state": "cancelled" if i % 4 == 0 else "expired_eod",
                "tod_bucket": "midday",
            }
        )
    life = pd.DataFrame(rows)
    scored, oos, rules, grayzone = train_global_gb(life, {"random_state": 1, "max_leaf_nodes": 4, "winsor_quantile": 0.9998})
    assert {"score_gb", "order_id"}.issubset(scored.columns)
    assert not oos.empty
    assert not rules.empty
    assert rules["feature_hint"].str.len().sum() > 0
    assert {"gray_quantile", "gray_calibration_bin"}.issubset(set(grayzone["diagnostic"]))
