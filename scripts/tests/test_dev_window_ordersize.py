"""深市主动委托金额-笔数原语、独立分母交叉核验与4%-6%边界对照（B_loc/K/V）可执行合成单元测试。"""
import csv
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts/tests"))
sys.path.insert(0, str(ROOT / "因子/algobench/native/d5_twoway_ledger"))

import dev_window_boundary as dwb  # noqa: E402
import dev_window_ordersize as dwo  # noqa: E402
from dev_window_inputs import signed, write  # noqa: E402
from dev_window_value import labels  # noqa: E402
from test_dev_window_whole import _make_synthetic_cache  # noqa: E402


def _trade_frame(rows):
    cols = ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "bid_id", "ask_id"]
    return pd.DataFrame(rows, columns=cols)


def _order_frame(rows):
    cols = ["seq", "channel_no", "code", "side", "order_id", "data_time"]
    return pd.DataFrame(rows, columns=cols)


def _scalar_reference_aggregate(trade_df, *, day, code):
    """简单标量循环参考实现，仅用于和向量化主实现做逐位对拍。"""
    t0 = pd.Timestamp(f"{day} 09:30:00")
    t1 = pd.Timestamp(f"{day} 09:35:00")
    order_vals, order_dirs = {}, {}
    for _, r in trade_df.iterrows():
        ts = pd.Timestamp(r["data_time"])
        if ts < t0 or ts >= t1:
            continue
        p, q = float(r["price"]), float(r["qty"])
        b, a, c = int(r["bid_id"]), int(r["ask_id"]), int(r["channel_no"])
        if p <= 0 or q <= 0 or b <= 0 or a <= 0 or b == a:
            continue
        is_buy = b > a
        act = b if is_buy else a
        d = 1.0 if is_buy else -1.0
        key = (c, act)
        if key in order_dirs:
            assert order_dirs[key] == d
            order_vals[key] += p * q
        else:
            order_dirs[key] = d
            order_vals[key] = p * q
    m = len(order_vals)
    if m < 2:
        return dict(M=m, avail=0.0)
    vals = np.array(list(order_vals.values()), dtype=np.float64)
    dirs = np.array(list(order_dirs.values()), dtype=np.float64)
    tot = float(vals.sum())
    w = vals / tot
    icnt = float(dirs.mean())
    ival = float(np.dot(dirs, w))
    return dict(
        M=m, avail=1.0, log1p_M=float(np.log1p(m)),
        Icnt=icnt, Ival=ival, D=float(ival - icnt), S=float(np.dot(dirs, w * w)),
        total_trade_val=tot,
    )


def test_multi_fill_sweep_vs_tick_count_and_exact_formulas():
    day = "2024-10-15"
    rows = [
        (101, 2011, "000001", 1000, 10.0, f"{day} 09:30:01.100", f"{day} 09:30:01.120", 500, 10),
        (102, 2011, "000001", 1000, 10.0, f"{day} 09:30:01.100", f"{day} 09:30:01.120", 500, 20),
        (103, 2011, "000001", 1000, 10.0, f"{day} 09:30:01.100", f"{day} 09:30:01.120", 500, 30),
        (104, 2011, "000001", 1000, 10.0, f"{day} 09:30:01.100", f"{day} 09:30:01.120", 500, 40),
        (105, 2011, "000001", 1000, 10.0, f"{day} 09:30:01.100", f"{day} 09:30:01.120", 500, 50),
        (106, 2011, "000001", 1000, 10.0, f"{day} 09:31:00.000", f"{day} 09:31:00.025", 60, 600),
    ]
    res = dwo.aggregate_szse_active_orders(_trade_frame(rows), day=day, code="000001")
    assert res["verified_ok"] is True
    assert res["M"] == 2 and res["valid_trade_legs"] == 6
    assert res["avail"] == 1.0
    assert abs(res["log1p_M"] - math.log(3.0)) < 1e-15
    assert abs(res["Icnt"] - 0.0) < 1e-15
    assert abs(res["Ival"] - (2.0 / 3.0)) < 1e-15
    assert abs(res["D"] - (2.0 / 3.0)) < 1e-15
    assert abs(res["S"] - (2.0 / 3.0)) < 1e-15
    assert abs(res["total_trade_val"] - 60000.0) < 1e-9
    assert res["value_conservation_error"] < 1e-9
    assert res["r_present"] == 6 and res["r_clean"] == 6 and res["r_all_clean"] is True
    assert res["r_any_anomaly"] is False and res["r_clock_certified"] is False


def test_vectorized_matches_scalar_reference_on_random_multichannel():
    rng = np.random.default_rng(20261221)
    day = "2024-10-15"
    rows = []
    seq = 1000
    # Create 250 trades across 3 channels with repeated active orders and multi-fill sweeps
    active_pool = [(int(ch), int(oid), int(dir_sign))
                   for ch in (2011, 2012, 2013)
                   for oid, dir_sign in zip(range(5000, 5040), rng.choice([-1, 1], size=40))]
    for _ in range(250):
        ch, act_id, d = active_pool[int(rng.integers(0, len(active_pool)))]
        pas_id = int(rng.integers(10, act_id - 1))
        bid_id, ask_id = (act_id, pas_id) if d > 0 else (pas_id, act_id)
        qty = int(rng.integers(1, 50) * 100)
        price = round(float(rng.uniform(5.0, 50.0)), 2)
        sec = int(rng.integers(0, 300))
        ts = pd.Timestamp(f"{day} 09:30:00") + pd.Timedelta(seconds=sec)
        seq += 1
        rows.append((seq, ch, "000001", qty, price, ts, ts + pd.Timedelta(milliseconds=15), bid_id, ask_id))
    df = _trade_frame(rows)
    vec = dwo.aggregate_szse_active_orders(df, day=day, code="000001")
    ref = _scalar_reference_aggregate(df, day=day, code="000001")
    assert vec["M"] == ref["M"] and vec["avail"] == ref["avail"] == 1.0
    for k in ("log1p_M", "Icnt", "Ival", "D", "S"):
        assert abs(vec[k] - ref[k]) < 1e-13, f"mismatch on {k}: {vec[k]} vs {ref[k]}"
    assert abs(vec["total_trade_val"] - ref["total_trade_val"]) < 1e-7


def test_equal_size_gives_zero_D_and_opposite_sign_value_vs_count():
    day = "2024-10-15"
    eq_rows = [
        (1, 2011, "000002", 1000, 10.0, f"{day} 09:30:05", f"{day} 09:30:05.01", 200, 10),
        (2, 2011, "000002", 1000, 10.0, f"{day} 09:30:06", f"{day} 09:30:06.01", 300, 20),
        (3, 2011, "000002", 1000, 10.0, f"{day} 09:30:07", f"{day} 09:30:07.01", 30, 400),
    ]
    r_eq = dwo.aggregate_szse_active_orders(_trade_frame(eq_rows), day=day, code="000002")
    assert r_eq["M"] == 3 and abs(r_eq["Icnt"] - 1.0 / 3.0) < 1e-15 and abs(r_eq["D"]) < 1e-15
    assert abs(r_eq["S"] - 1.0 / 9.0) < 1e-15

    opp_rows = [
        (1, 2011, "000002", 10000, 10.0, f"{day} 09:30:05", f"{day} 09:30:05.01", 500, 10),
        (2, 2011, "000002", 1000, 10.0, f"{day} 09:30:06", f"{day} 09:30:06.01", 20, 600),
        (3, 2011, "000002", 1000, 10.0, f"{day} 09:30:07", f"{day} 09:30:07.01", 30, 700),
        (4, 2011, "000002", 1000, 10.0, f"{day} 09:30:08", f"{day} 09:30:08.01", 40, 800),
    ]
    r_opp = dwo.aggregate_szse_active_orders(_trade_frame(opp_rows), day=day, code="000002")
    assert r_opp["M"] == 4
    assert abs(r_opp["Icnt"] - (-0.5)) < 1e-15
    assert abs(r_opp["Ival"] - (70000.0 / 130000.0)) < 1e-15
    assert abs(r_opp["D"] - (70000.0 / 130000.0 + 0.5)) < 1e-15
    assert abs(r_opp["S"] - ((100000.0 ** 2 - 3 * (10000.0 ** 2)) / (130000.0 ** 2))) < 1e-15


def test_clock_boundaries_cancels_conflicts_channels_and_fail_closed_trades():
    day = "2024-10-15"
    # Pre-09:30 and >=09:35 excluded; cancel/invalid rejected; same active_id on 2 channels distinct!
    rows = [
        (1, 2011, "000001", 500, 10.0, f"{day} 09:25:00.000", f"{day} 09:25:00.010", 100, 10),
        (2, 2011, "000001", 500, 10.0, f"{day} 09:35:00.000", f"{day} 09:35:00.010", 200, 10),
        (3, 2011, "000001", 500, 0.0, f"{day} 09:30:10.000", f"{day} 09:30:10.010", 300, 10),
        (4, 2011, "000001", 500, 10.0, f"{day} 09:30:11.000", f"{day} 09:30:11.010", 0, 310),
        (6, 2011, "000001", 500, 10.0, f"{day} 09:30:13.000", pd.NaT, 500, 10),
        (7, 2012, "000001", 500, 10.0, f"{day} 09:30:14.000", f"{day} 09:35:05.000", 10, 500),
    ]
    res = dwo.aggregate_szse_active_orders(_trade_frame(rows), day=day, code="000001")
    assert res["excluded_pre_0930"] == 1 and res["excluded_post_0935"] == 1
    assert res["rejected_cancel_or_invalid"] == 2
    assert res["r_missing"] == 1 and res["r_after_0935"] == 1
    assert res["r_any_anomaly"] is True and res["r_any_missing"] is True and res["r_any_after_0935"] is True
    assert res["r_all_clean"] is False
    assert abs(res["r_missing_val"] - 5000.0) < 1e-9 and abs(res["r_after_0935_val"] - 5000.0) < 1e-9
    assert res["M"] == 2 and res["avail"] == 1.0 and abs(res["Icnt"]) < 1e-15 and abs(res["D"]) < 1e-15

    # ID conflict (bid_id == ask_id) MUST fail closed (never silently succeed!)
    id_conf_rows = [
        (5, 2011, "000001", 500, 10.0, f"{day} 09:30:12.000", f"{day} 09:30:12.010", 320, 320),
        (6, 2011, "000001", 500, 10.0, f"{day} 09:30:13.000", f"{day} 09:30:13.010", 500, 10),
        (7, 2011, "000001", 500, 10.0, f"{day} 09:30:14.000", f"{day} 09:30:14.010", 10, 600),
    ]
    r_idc = dwo.aggregate_szse_active_orders(_trade_frame(id_conf_rows), day=day, code="000001")
    assert r_idc["id_conflicts"] == 1 and r_idc["verified_ok"] is False and r_idc["avail"] == 0.0

    # Cancel-only trades -> fail closed
    cancel_only = [
        (4, 2011, "000001", 500, 10.0, f"{day} 09:30:11.000", f"{day} 09:30:11.010", 0, 310),
    ]
    r_can = dwo.aggregate_szse_active_orders(_trade_frame(cancel_only), day=day, code="000001")
    assert r_can["rejected_cancel_or_invalid"] == 1 and r_can["verified_ok"] is False and r_can["avail"] == 0.0

    # Cross-day and cross-code trades -> fail closed
    r_xday = dwo.aggregate_szse_active_orders(
        _trade_frame([(1, 2011, "000001", 500, 10.0, "2024-10-16 09:30:10", "2024-10-16 09:30:10.01", 500, 10)]),
        day=day, code="000001",
    )
    assert r_xday["cross_day_trades"] == 1 and r_xday["verified_ok"] is False and r_xday["avail"] == 0.0

    r_xcode = dwo.aggregate_szse_active_orders(
        _trade_frame([(1, 2011, "000002", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10)]),
        day=day, code="000001",
    )
    assert r_xcode["cross_code_trades"] == 1 and r_xcode["verified_ok"] is False and r_xcode["avail"] == 0.0

    # M == 1 -> avail == 0.0 and derived primitives strictly NaN
    m1_rows = [(1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10)]
    r_m1 = dwo.aggregate_szse_active_orders(_trade_frame(m1_rows), day=day, code="000001")
    assert r_m1["M"] == 1 and r_m1["avail"] == 0.0
    assert all(np.isnan(r_m1[k]) for k in ("log1p_M", "Icnt", "Ival", "D", "S"))

    # Direction conflict on SAME (channel_no, active_id) -> fail closed
    conf_rows = [
        (1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10),
        (2, 2011, "000001", 500, 10.0, f"{day} 09:30:11", f"{day} 09:30:11.01", 10, 500),
    ]
    r_conf = dwo.aggregate_szse_active_orders(_trade_frame(conf_rows), day=day, code="000001")
    assert r_conf["direction_conflicts"] == 1 and r_conf["verified_ok"] is False and r_conf["avail"] == 0.0

    # Duplicate (channel_no, seq) -> fail closed
    dup_rows = [
        (1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10),
        (1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10),
    ]
    r_dup = dwo.aggregate_szse_active_orders(_trade_frame(dup_rows), day=day, code="000001")
    assert r_dup["duplicate_trade_seq"] == 1 and r_dup["verified_ok"] is False and r_dup["avail"] == 0.0


def test_coordinator_counterexample_and_all_crosscheck_failure_modes():
    """直接覆盖主控反例（3条有效成交配1个无关委托）及全部交叉核验边界失败模式。"""
    day = "2024-10-15"
    trades = _trade_frame([
        (1000, 2011, "000001", 1000, 10.0, f"{day} 09:30:05.000", f"{day} 09:30:05.010", 500, 100),
        (1001, 2011, "000001", 2000, 10.0, f"{day} 09:30:06.000", f"{day} 09:30:06.010", 200, 600),
        (1002, 2011, "000001", 3000, 10.0, f"{day} 09:30:07.000", f"{day} 09:30:07.010", 700, 300),
    ])
    good_orders = _order_frame([
        (100, 2011, "000001", "S", 100, f"{day} 09:20:00.000"),
        (200, 2011, "000001", "B", 200, f"{day} 09:20:01.000"),
        (300, 2011, "000001", "S", 300, f"{day} 09:20:02.000"),
        (500, 2011, "000001", "B", 500, f"{day} 09:30:05.000"),
        (600, 2011, "000001", "S", 600, f"{day} 09:30:06.000"),
        (700, 2011, "000001", "B", 700, f"{day} 09:30:07.000"),
    ])
    # 0. Clean baseline: 100% matched, independent side & time confirmed!
    r_ok = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=good_orders)
    assert r_ok["verified_ok"] is True and r_ok["avail"] == 1.0
    ox = r_ok["order_crosscheck"]
    assert ox["strict_both_verified"] is True and ox["active_fully_verified"] is True
    assert ox["legs"]["both_matched"] == 3 and ox["legs"]["neither_matched"] == 0
    assert abs(ox["value"]["both_matched"] - 60000.0) < 1e-9
    assert ox["distinct_orders"]["active"]["matched"] == 3
    assert ox["distinct_orders"]["passive"]["matched"] == 3
    assert ox["distinct_orders"]["referenced_matched"] == 6
    assert ox["mechanical"]["matched_active_seq_eq_id_legs"] == 3
    assert ox["independent_side"]["active_side_match_legs"] == 3
    assert ox["independent_causal"]["active_time_gt_passive_legs"] == 3

    # 1. COORDINATOR COUNTEREXAMPLE: 3 valid trades + 1 unrelated order -> MUST FAIL CLOSED!
    unrelated = _order_frame([(999, 2011, "000001", "B", 999, f"{day} 09:25:00.000")])
    r_ce = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=unrelated)
    assert r_ce["verified_ok"] is False and r_ce["avail"] == 0.0 and np.isnan(r_ce["Icnt"])
    ox_ce = r_ce["order_crosscheck"]
    assert ox_ce["legs"]["neither_matched"] == 3 and ox_ce["legs"]["both_matched"] == 0
    assert ox_ce["independent_side"]["active_side_verifiable_legs"] == 0
    assert ox_ce["unverifiable"]["active_legs"] == 3 and abs(ox_ce["unverifiable"]["active_val"] - 60000.0) < 1e-9
    assert ox_ce["strict_both_verified"] is False and ox_ce["active_fully_verified"] is False

    # 2. Empty order_df -> MUST FAIL CLOSED!
    empty_orders = _order_frame([])
    r_emp = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=empty_orders)
    assert r_emp["verified_ok"] is False and r_emp["avail"] == 0.0
    assert r_emp["order_crosscheck"]["unverifiable"]["reasons"]["empty_order_table"] == 3

    # 3. Single-side only (active only -> strict_both=False, active_fully=True; passive only -> BOTH False!)
    active_only = good_orders[good_orders["order_id"].isin([500, 600, 700])].copy()
    r_ao = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=active_only, require_both_sides=True)
    assert r_ao["verified_ok"] is False and r_ao["avail"] == 0.0
    assert r_ao["order_crosscheck"]["legs"]["active_only_matched"] == 3
    assert r_ao["order_crosscheck"]["strict_both_verified"] is False
    assert r_ao["order_crosscheck"]["active_fully_verified"] is True

    passive_only = good_orders[good_orders["order_id"].isin([100, 200, 300])].copy()
    r_po = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=passive_only, require_both_sides=False)
    assert r_po["verified_ok"] is False and r_po["avail"] == 0.0
    assert r_po["order_crosscheck"]["legs"]["passive_only_matched"] == 3
    assert r_po["order_crosscheck"]["active_fully_verified"] is False

    # 4. Cross-channel order -> MUST NOT match across channels, and reports cross_channel_only_hits!
    xchan_orders = good_orders.copy()
    xchan_orders["channel_no"] = 2012  # wrong channel!
    r_xc = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=xchan_orders)
    assert r_xc["verified_ok"] is False and r_xc["avail"] == 0.0
    assert r_xc["order_crosscheck"]["legs"]["neither_matched"] == 3
    assert r_xc["order_crosscheck"]["legs"]["cross_channel_only_active_hits"] == 3

    # 5. Cross-day and cross-code contamination in order_df -> MUST FAIL CLOSED!
    xday_orders = pd.concat([good_orders, _order_frame([(888, 2011, "000001", "B", 888, "2024-10-16 09:20:00")])], ignore_index=True)
    r_oxd = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=xday_orders)
    assert r_oxd["verified_ok"] is False and r_oxd["order_crosscheck"]["order_cross_day_rows"] == 1

    xcode_orders = pd.concat([good_orders, _order_frame([(888, 2011, "000002", "B", 888, f"{day} 09:20:00")])], ignore_index=True)
    r_oxc = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=xcode_orders)
    assert r_oxc["verified_ok"] is False and r_oxc["order_crosscheck"]["order_cross_code_rows"] == 1

    # 6. Duplicate (channel_no, order_id) key in order_df -> MUST NOT overwrite, blocks key & fails closed!
    dup_orders = pd.concat([
        good_orders,
        _order_frame([(500, 2011, "000001", "S", 500, f"{day} 09:30:05.000")]),
    ], ignore_index=True)
    r_dup = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=dup_orders)
    assert r_dup["verified_ok"] is False and r_dup["avail"] == 0.0
    assert r_dup["order_crosscheck"]["order_duplicate_keys"] == 1
    assert r_dup["order_crosscheck"]["legs"]["duplicate_key_blocked"] == 1

    # 7. Order seq == trade seq or > trade seq -> MUST FAIL CLOSED!
    same_seq = good_orders.copy()
    same_seq.loc[same_seq["order_id"] == 500, "seq"] = 1000  # == trade seq!
    r_ss = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=same_seq)
    assert r_ss["verified_ok"] is False and r_ss["order_crosscheck"]["independent_causal"]["active_seq_eq_trade_legs"] == 1

    late_seq = good_orders.copy()
    late_seq.loc[late_seq["order_id"] == 500, "seq"] = 1050  # > trade seq!
    r_ls = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=late_seq)
    assert r_ls["verified_ok"] is False and r_ls["order_crosscheck"]["independent_causal"]["active_seq_gt_trade_legs"] == 1

    # 8. Order data_time > trade data_time or active_time < passive_time -> MUST FAIL CLOSED!
    late_time = good_orders.copy()
    late_time.loc[late_time["order_id"] == 500, "data_time"] = f"{day} 09:30:05.500"
    r_lt = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=late_time)
    assert r_lt["verified_ok"] is False and r_lt["order_crosscheck"]["independent_causal"]["active_time_gt_trade_legs"] == 1

    rev_time = good_orders.copy()
    rev_time.loc[rev_time["order_id"] == 100, "data_time"] = f"{day} 09:30:05.000"
    rev_time.loc[rev_time["order_id"] == 500, "data_time"] = f"{day} 09:30:04.000"
    r_rt = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=rev_time)
    assert r_rt["verified_ok"] is False and r_rt["order_crosscheck"]["independent_causal"]["active_time_lt_passive_legs"] == 1

    # 9. Wrong order side or invalid side encoding -> MUST FAIL CLOSED!
    bad_side = good_orders.copy()
    bad_side.loc[bad_side["order_id"] == 500, "side"] = "S"
    r_bs = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=bad_side)
    assert r_bs["verified_ok"] is False and r_bs["order_side_mismatches"] == 1

    unk_side = good_orders.copy()
    unk_side.loc[unk_side["order_id"] == 500, "side"] = "1"
    r_us = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=unk_side)
    assert r_us["verified_ok"] is False and r_us["order_crosscheck"]["order_invalid_rows"] == 1


def _write_synthetic_ordersize_panel(folder, cache_dir, days, n_stocks=200, seed=42, ds_signal=0.0):
    rng = np.random.default_rng(seed)
    odir = folder / "days"
    odir.mkdir(parents=True, exist_ok=True)
    for di, day in enumerate(days):
        avail = (rng.random(n_stocks) > 0.08).astype(np.float64)
        m_cnt = rng.integers(2, 60, size=n_stocks).astype(np.float64)
        log1p_m = np.where(avail == 1.0, np.log1p(m_cnt), np.nan)
        icnt = np.where(avail == 1.0, rng.uniform(-1.0, 1.0, size=n_stocks), np.nan)
        with np.load(cache_dir / "days" / f"{day}.outcomes.npz", allow_pickle=False) as out:
            ret_hint = np.nan_to_num((out["exit"] / out["entry"] - 1.0) * 100.0, nan=0.0)
        d_raw = rng.uniform(-0.8, 0.8, size=n_stocks) + ds_signal * ret_hint
        s_raw = rng.uniform(-0.6, 0.6, size=n_stocks) - 0.5 * ds_signal * ret_hint
        d_val = np.where(avail == 1.0, np.clip(d_raw, -2.0, 2.0), np.nan)
        s_val = np.where(avail == 1.0, np.clip(s_raw, -1.0, 1.0), np.nan)
        r_aft = (rng.random(n_stocks) < (0.5 if di % 15 == 0 else 0.02)) & (avail == 1.0)
        r_miss = (rng.random(n_stocks) < 0.01) & (avail == 1.0)
        r_bef = np.zeros(n_stocks, dtype=bool)
        r_anom = r_aft | r_miss | r_bef
        r_cln = (avail == 1.0) & (~r_anom)
        p = odir / f"{day}.ordersize.npz"
        np.savez(
            p, avail=avail, log1p_M=log1p_m, Icnt=icnt, D=d_val, S=s_val,
            r_any_anomaly=r_anom, r_any_missing=r_miss, r_any_before_e=r_bef,
            r_any_after_0935=r_aft, r_all_clean=r_cln,
        )
        write(odir / f"{day}.ordersize.receipt.json", dict(schema=dwo.PRIMITIVE_SCHEMA, day=day, sha256=signed(p)))


def test_end_to_end_boundary_B_K_V_rclock_groups_and_causal_poisoning(tmp_path):
    cache_dir = tmp_path / "cache"
    os_dir = tmp_path / "os_panel"
    out_dir = tmp_path / "out"
    days = _make_synthetic_cache(cache_dir, n_days=88, n_stocks=200, seed=555)
    _write_synthetic_ordersize_panel(os_dir, cache_dir, days, n_stocks=200, seed=777, ds_signal=0.0)

    # 1. Verify B_loc & C_loc in ordersize match dev_window_boundary bit-for-bit!
    _, picks_b, _, _ = dwb.forecast_boundary(cache_dir, days, initial=60, step=20)
    frame_o, picks_o, geom_o, folds_o = dwo.forecast_ordersize(cache_dir, os_dir, days, initial=60, step=20)
    assert len(folds_o) == 2 and folds_o[0]["eval_days"] == 20 and folds_o[1]["eval_days"] == 8
    for t in range(60, 88):
        assert np.array_equal(picks_o[t]["B_loc"], picks_b[t]["B_loc"])
        assert np.array_equal(picks_o[t]["C_loc"], picks_b[t]["C_loc"])

    # 2. Verify K strictly ignores D and S, while V responds to D and S!
    os_dir2 = tmp_path / "os_panel_pert"
    _write_synthetic_ordersize_panel(os_dir2, cache_dir, days, n_stocks=200, seed=777, ds_signal=0.5)
    _, picks_o2, _, folds_o2 = dwo.forecast_ordersize(cache_dir, os_dir2, days, initial=60, step=20)
    assert folds_o[0]["bc_fit_sha256"] == folds_o2[0]["bc_fit_sha256"]
    assert folds_o[0]["fit_sha256"] != folds_o2[0]["fit_sha256"]
    for t in range(60, 88):
        assert np.array_equal(picks_o[t]["B_loc"], picks_o2[t]["B_loc"])
        assert np.array_equal(picks_o[t]["K"], picks_o2[t]["K"])
    assert any(not np.array_equal(picks_o[t]["V"], picks_o2[t]["V"]) for t in range(60, 88))

    # 3. Verify daily-diffs.csv exact independent recomputation AND R-clock group accounting!
    land = labels(cache_dir, days, final=True)
    full, daily = dwo.describe_ordersize_slice(frame_o, picks_o, geom_o, land, days, 60, 88, block_ranges=[(0, 20), (20, 28)])
    assert full["r_clock_certified"] is False
    for g in ("r_clean", "r_any_anomaly", "r_any_missing", "r_any_before_e", "r_any_after_0935"):
        assert g in full["paired"]["V-K"]["group_effects"]
    csv_path = out_dir / "daily-diffs.csv"
    out_dir.mkdir(parents=True, exist_ok=True)
    dwo.write_ordersize_daily_csv(csv_path, days, geom_o, daily, 60, 76)
    with csv_path.open("r", encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 28
    for k in ("V-K", "V-D4b", "K-B_loc", "B_loc-D4b", "C_loc-D4b"):
        assert abs(float(np.mean([float(r[f"diff_{k}_bp"]) for r in rows])) - full["paired"][k]["mean_bp"]) < 1e-12
        assert sum(int(r[f"changed_{k}"]) for r in rows) == full["paired"][k]["changed"]["slots"]
    # Verify R-anomaly counterfactual matches daily_diffs_csv exactly!
    r_anom_mean = float(np.mean([float(r["r_anom_delta_V-K_bp"]) for r in rows]))
    assert abs((full["paired"]["V-K"]["mean_bp"] - r_anom_mean)
               - full["counterfactual_r_anomaly_zero_same_denominator"]["V-K"]) < 1e-12

    # 4. Causal poisoning on day 60 outcomes MUST NOT alter fold 0 fit_sha256 or predictions!
    day60 = days[60]
    out60 = cache_dir / "days" / f"{day60}.outcomes.npz"
    with np.load(out60, allow_pickle=False) as d:
        poisoned = dict(d)
    poisoned["exit"] = poisoned["exit"] * 80.0
    np.savez(out60, **poisoned)
    rec = json.loads((cache_dir / "days" / f"{day60}.receipt.json").read_bytes())
    rec["outcomes"] = signed(out60)
    write(cache_dir / "days" / f"{day60}.receipt.json", rec)
    _, _, _, folds_p = dwo.forecast_ordersize(cache_dir, os_dir, days, initial=60, step=20)
    assert folds_p[0]["fit_sha256"] == folds_o[0]["fit_sha256"]
    assert folds_p[0]["prediction_sha256"] == folds_o[0]["prediction_sha256"]
    assert folds_p[1]["fit_sha256"] != folds_o[1]["fit_sha256"]


def test_query_plan_builder_and_offpeak_gate_verification(tmp_path):
    sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
    plan = dwo.build_doris_query_plan("2024-10-15", ["000001.SZ", "300001.SZ"], with_order_crosscheck=False)
    assert plan.date == "2024-10-15" and plan.tables == ("trade",)
    assert plan.codes == ("000001", "300001")
    plan2 = dwo.build_doris_query_plan("2024-10-15", ["000001", "300001"], with_order_crosscheck=True)
    assert plan2.tables == ("trade", "order")
    assert "side" in plan2.columns_by_table["trade"] and "ord_type" in plan2.columns_by_table["order"]

    # Off-peak gate helper rejects non-zero exit codes and passes 0/0!
    bad_gate = tmp_path / "bad_gate.json"
    bad_gate.write_text(json.dumps({"guard": {"exit_code": 1, "sentinel_exit_code": 0}}), encoding="utf8")
    try:
        dwo.verify_offpeak_gate_file(bad_gate)
        raise AssertionError("expected bad gate to raise")
    except (ValueError, RuntimeError):
        pass
    good_gate = tmp_path / "good_gate.json"
    good_gate.write_text(json.dumps({"run": "full", "days_present": 308, "guard": {"exit_code": 0, "sentinel_exit_code": 0}}), encoding="utf8")
    info = dwo.verify_offpeak_gate_file(good_gate)
    assert info["guard_exit_code"] == 0 and info["sentinel_exit_code"] == 0 and len(info["sha256"]) == 64


if __name__ == "__main__":
    test_multi_fill_sweep_vs_tick_count_and_exact_formulas()
    test_vectorized_matches_scalar_reference_on_random_multichannel()
    test_equal_size_gives_zero_D_and_opposite_sign_value_vs_count()
    test_clock_boundaries_cancels_conflicts_channels_and_fail_closed_trades()
    test_coordinator_counterexample_and_all_crosscheck_failure_modes()
    with tempfile.TemporaryDirectory() as td:
        test_end_to_end_boundary_B_K_V_rclock_groups_and_causal_poisoning(Path(td))
        test_query_plan_builder_and_offpeak_gate_verification(Path(td))
    print("ALL 7 ORDERSIZE V4 TESTS PASSED")
