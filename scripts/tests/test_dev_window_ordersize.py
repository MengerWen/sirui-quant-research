"""深市主动委托金额-笔数原语与4%-6%边界对照（B_loc/K/V）可执行合成单元测试。"""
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


def test_multi_fill_sweep_vs_tick_count_and_exact_formulas():
    # 1 active buy order (bid_id=500) sweeps 5 passive sells (ask_id=10..50): 5 trade rows, total val = 50000
    # 1 active sell order (ask_id=600) hits 1 passive buy (bid_id=60): 1 trade row, total val = 10000
    # => M MUST be 2 (NOT 6 raw ticks!), Icnt = 0.0, Ival = (50000-10000)/60000 = 2/3, D = 2/3,
    #    S = (50000^2 - 10000^2) / 60000^2 = 2400/3600 = 2/3!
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
    assert res["M"] == 2 and res["valid_trade_legs"] == 6
    assert res["avail"] == 1.0
    assert abs(res["log1p_M"] - math.log(3.0)) < 1e-15
    assert abs(res["Icnt"] - 0.0) < 1e-15
    assert abs(res["Ival"] - (2.0 / 3.0)) < 1e-15
    assert abs(res["D"] - (2.0 / 3.0)) < 1e-15
    assert abs(res["S"] - (2.0 / 3.0)) < 1e-15
    assert abs(res["total_trade_val"] - 60000.0) < 1e-9
    assert res["value_conservation_error"] < 1e-9
    assert res["r_present"] == 6 and res["r_missing"] == 0 and res["r_before_e"] == 0


def test_equal_size_gives_zero_D_and_opposite_sign_value_vs_count():
    day = "2024-10-15"
    # Equal size: 2 active buys (10k each) + 1 active sell (10k) => Icnt == Ival == 1/3 => D == 0!
    eq_rows = [
        (1, 2011, "000002", 1000, 10.0, f"{day} 09:30:05", f"{day} 09:30:05.01", 200, 10),
        (2, 2011, "000002", 1000, 10.0, f"{day} 09:30:06", f"{day} 09:30:06.01", 300, 20),
        (3, 2011, "000002", 1000, 10.0, f"{day} 09:30:07", f"{day} 09:30:07.01", 30, 400),
    ]
    r_eq = dwo.aggregate_szse_active_orders(_trade_frame(eq_rows), day=day, code="000002")
    assert r_eq["M"] == 3 and abs(r_eq["Icnt"] - 1.0 / 3.0) < 1e-15 and abs(r_eq["D"]) < 1e-15
    assert abs(r_eq["S"] - 1.0 / 9.0) < 1e-15

    # Opposite sign: 1 large buy (100k) vs 3 small sells (10k each) => Icnt = -0.5, Ival = +70/130 > 0, D > 0, S > 0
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


def test_clock_boundaries_cancels_conflicts_channels_and_M_lt_2():
    day = "2024-10-15"
    # Pre-09:30 (call auction) and >=09:35 excluded; cancel/invalid rejected; same active_id on 2 channels distinct!
    rows = [
        (1, 2011, "000001", 500, 10.0, f"{day} 09:25:00.000", f"{day} 09:25:00.010", 100, 10),  # pre-09:30 excluded
        (2, 2011, "000001", 500, 10.0, f"{day} 09:35:00.000", f"{day} 09:35:00.010", 200, 10),  # >=09:35 excluded
        (3, 2011, "000001", 500, 0.0, f"{day} 09:30:10.000", f"{day} 09:30:10.010", 300, 10),   # price==0 invalid
        (4, 2011, "000001", 500, 10.0, f"{day} 09:30:11.000", f"{day} 09:30:11.010", 0, 310),   # bid_id==0 cancel
        (5, 2011, "000001", 500, 10.0, f"{day} 09:30:12.000", f"{day} 09:30:12.010", 320, 320), # id conflict
        (6, 2011, "000001", 500, 10.0, f"{day} 09:30:13.000", pd.NaT, 500, 10),                 # valid ch 2011 buy
        (7, 2012, "000001", 500, 10.0, f"{day} 09:30:14.000", f"{day} 09:35:05.000", 10, 500),  # valid ch 2012 sell (same active_id 500!)
    ]
    res = dwo.aggregate_szse_active_orders(_trade_frame(rows), day=day, code="000001")
    assert res["excluded_pre_0930"] == 1 and res["excluded_post_0935"] == 1
    assert res["rejected_cancel_or_invalid"] == 2 and res["id_conflicts"] == 1
    assert res["r_missing"] == 1 and res["r_after_0935"] == 1
    assert res["M"] == 2 and res["avail"] == 1.0 and abs(res["Icnt"]) < 1e-15 and abs(res["D"]) < 1e-15

    # M == 1 -> avail == 0.0 and derived primitives strictly NaN
    m1_rows = [(1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10)]
    r_m1 = dwo.aggregate_szse_active_orders(_trade_frame(m1_rows), day=day, code="000001")
    assert r_m1["M"] == 1 and r_m1["avail"] == 0.0
    assert all(np.isnan(r_m1[k]) for k in ("log1p_M", "Icnt", "Ival", "D", "S"))

    # Direction conflict on SAME (channel_no, active_id) -> fail-closed avail == 0.0
    conf_rows = [
        (1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10),  # active 500 buy
        (2, 2011, "000001", 500, 10.0, f"{day} 09:30:11", f"{day} 09:30:11.01", 10, 500),  # active 500 sell!
    ]
    r_conf = dwo.aggregate_szse_active_orders(_trade_frame(conf_rows), day=day, code="000001")
    assert r_conf["direction_conflicts"] == 1 and r_conf["avail"] == 0.0 and np.isnan(r_conf["Icnt"])

    # Duplicate (channel_no, seq) -> fail-closed
    dup_rows = [
        (1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10),
        (1, 2011, "000001", 500, 10.0, f"{day} 09:30:10", f"{day} 09:30:10.01", 500, 10),
    ]
    r_dup = dwo.aggregate_szse_active_orders(_trade_frame(dup_rows), day=day, code="000001")
    assert r_dup["duplicate_trade_seq"] == 1 and r_dup["avail"] == 0.0


def test_order_table_crosscheck_catches_mismatch():
    day = "2024-10-15"
    trades = _trade_frame([
        (10, 2011, "000001", 1000, 10.0, f"{day} 09:30:05", f"{day} 09:30:05.01", 500, 100),
        (11, 2011, "000001", 1000, 10.0, f"{day} 09:30:06", f"{day} 09:30:06.01", 200, 600),
    ])
    good_orders = pd.DataFrame([
        (100, 2011, "000001", "S", 100),
        (200, 2011, "000001", "B", 200),
        (500, 2011, "000001", "B", 500),
        (600, 2011, "000001", "S", 600),
    ], columns=["seq", "channel_no", "code", "side", "order_id"])
    r_ok = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=good_orders)
    assert r_ok["avail"] == 1.0 and r_ok["order_seq_mismatches"] == 0 and r_ok["order_side_mismatches"] == 0

    bad_orders = good_orders.copy()
    bad_orders.loc[bad_orders["order_id"] == 500, "side"] = "S"  # wrong side!
    r_bad = dwo.aggregate_szse_active_orders(trades, day=day, code="000001", order_df=bad_orders)
    assert r_bad["order_side_mismatches"] == 1 and r_bad["avail"] == 0.0


def _write_synthetic_ordersize_panel(folder, cache_dir, days, n_stocks=200, seed=42, ds_signal=0.0):
    rng = np.random.default_rng(seed)
    odir = folder / "days"
    odir.mkdir(parents=True, exist_ok=True)
    for day in days:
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
        p = odir / f"{day}.ordersize.npz"
        np.savez(p, avail=avail, log1p_M=log1p_m, Icnt=icnt, D=d_val, S=s_val)
        write(odir / f"{day}.ordersize.receipt.json", dict(schema=dwo.PRIMITIVE_SCHEMA, day=day, sha256=signed(p)))


def test_end_to_end_boundary_B_K_V_isolation_and_causal_poisoning(tmp_path):
    cache_dir = tmp_path / "cache"
    os_dir = tmp_path / "os_panel"
    out_dir = tmp_path / "out"
    days = _make_synthetic_cache(cache_dir, n_days=88, n_stocks=200, seed=555)
    _write_synthetic_ordersize_panel(os_dir, cache_dir, days, n_stocks=200, seed=777, ds_signal=0.0)

    # 1. Verify B_loc & C_loc in ordersize match dev_window_boundary bit-for-bit!
    _, picks_b, _, folds_b = dwb.forecast_boundary(cache_dir, days, initial=60, step=20)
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

    # 3. Verify daily-diffs.csv exact independent recomputation
    land = labels(cache_dir, days, final=True)
    full, daily = dwo.describe_ordersize_slice(frame_o, picks_o, geom_o, land, days, 60, 88, block_ranges=[(0, 20), (20, 28)])
    csv_path = out_dir / "daily-diffs.csv"
    out_dir.mkdir(parents=True, exist_ok=True)
    dwo.write_ordersize_daily_csv(csv_path, days, geom_o, daily, 60, 76)
    with csv_path.open("r", encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 28
    for k in ("V-K", "V-D4b", "K-B_loc", "B_loc-D4b", "C_loc-D4b"):
        assert abs(float(np.mean([float(r[f"diff_{k}_bp"]) for r in rows])) - full["paired"][k]["mean_bp"]) < 1e-12
        assert sum(int(r[f"changed_{k}"]) for r in rows) == full["paired"][k]["changed"]["slots"]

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


def test_query_plan_builder_no_sql():
    sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
    plan = dwo.build_doris_query_plan("2024-10-15", ["000001", "000002"], with_order_crosscheck=False)
    assert plan.date == "2024-10-15" and plan.tables == ("trade",)
    assert "bid_id" in plan.columns_by_table["trade"] and "ask_id" in plan.columns_by_table["trade"]
    plan2 = dwo.build_doris_query_plan("2024-10-15", ["000001", "000002"], with_order_crosscheck=True)
    assert plan2.tables == ("trade", "order")


if __name__ == "__main__":
    test_multi_fill_sweep_vs_tick_count_and_exact_formulas()
    test_equal_size_gives_zero_D_and_opposite_sign_value_vs_count()
    test_clock_boundaries_cancels_conflicts_channels_and_M_lt_2()
    test_order_table_crosscheck_catches_mismatch()
    with tempfile.TemporaryDirectory() as td:
        test_end_to_end_boundary_B_K_V_isolation_and_causal_poisoning(Path(td))
    test_query_plan_builder_no_sql()
    print("ALL 6 ORDERSIZE TESTS PASSED")
