from __future__ import annotations

import numpy as np
import pytest

from research.t0_eval_fixture.experiment import settle_quote_windows
from research.t0_eval_fixture.stages234 import (
    ALL_STAGE2_FEATURES,
    IDX_2A,
    IDX_2ABC,
    MultiHorizonPanel,
    PRINCIPAL_RMB,
    barra_residualize_day,
    build_stage2_features_day,
    evaluate_stage3_triggers_and_pools,
    evaluate_stage4_capital_structures,
    fit_two_stage_oof,
)


def test_settle_quote_windows_supports_m10_horizon():
    days = ("2024-06-03", "2024-06-04")
    codes = ["000001", "000002"]
    bid_px = np.full((2, 2, 4), 9.95)
    ask_px = np.full((2, 2, 4), 10.05)
    bid_ok = np.ones((2, 2, 4), dtype=bool)
    ask_ok = np.ones((2, 2, 4), dtype=bool)
    # 000001 在 m10 跌停锁死，但在同日 morning 开板于 9.50
    bid_ok[0, 0, 1] = False
    bid_px[0, 0, 2], ask_px[0, 0, 2] = 9.45, 9.55
    adj = np.ones((2, 2))
    econ_close = np.full((2, 2), 10.0)
    lag = np.full((2, 2), 1e8)
    frames = settle_quote_windows(days, codes, bid_px, ask_px, bid_ok, ask_ok, adj, econ_close, lag, horizon="m10")
    f0 = frames["2024-06-03"].set_index("code")
    assert f0.loc["000001", "f5_buy"] and f0.loc["000001", "maturity"] == "2024-06-03"
    assert f0.loc["000001", "gross_buy_bp"] == pytest.approx(-500.0)


def test_barra_residualize_eliminates_industry_and_size_loading():
    rng = np.random.default_rng(42)
    n = 120
    log_mcap = rng.normal(10.0, 1.0, size=n)
    ind = np.array([f"IND_{i % 6}" for i in range(n)], dtype=object)
    ind_effect = np.array([20.0 * (i % 6) for i in range(n)])
    idio = rng.normal(0.0, 5.0, size=n)
    # 使特异项在样本内与市值、行业精确正交后验证完美恢复
    _, idio_clean = barra_residualize_day(idio, log_mcap, ind)
    y = 15.0 + 8.0 * log_mcap + ind_effect + idio_clean
    ind_mean, resid = barra_residualize_day(y, log_mcap, ind)
    assert np.allclose(resid, idio_clean, atol=1e-8)
    assert np.isfinite(ind_mean).all()


def test_build_stage2_features_day_finite_and_causal():
    n = 16
    raw_x = np.full((n, 10), 0.25)
    raw_x[:, 0] = 0.6
    raw_x[:, 1] = 0.2
    entry_q = dict(
        window_seconds=np.full(n, 60.0),
        snapshot_count=np.full(n, 20.0),
        max_gap_seconds=np.full(n, 3.0),
        bid_mean=np.full(n, 9.98),
        ask_mean=np.full(n, 10.02),
        bid_notional_mean=np.linspace(1e5, 8e5, n),
        ask_notional_mean=np.linspace(8e5, 1e5, n),
        window_turnover=np.full(n, 2e6),
        minute_traded_rows=np.ones(n),
        minute_vwap=np.full(n, 10.01),
    )
    l1_day = dict(
        lag_amount=np.full(n, 2e8),
        lag_mcap=np.full(n, 5e9),
        open=np.full(n, 10.05),
        prev_close=np.full(n, 9.90),
        limit_up=np.full(n, 10.89),
        limit_down=np.full(n, 8.91),
        prev_1d_ret_bp=np.linspace(-150, 150, n),
        prev_5d_ret_bp=np.linspace(-300, 300, n),
        prev_5d_vol_bp=np.full(n, 120.0),
        prev_intraday_bp=np.linspace(-80, 80, n),
        prev_upper_shadow_bp=np.full(n, 30.0),
    )
    ind = np.array([f"I{i % 4}" for i in range(n)], dtype=object)
    pools = np.array([("300", "500", "1000", "2000")[i % 4] for i in range(n)], dtype=object)
    fut = {"IF": 25.0, "IC": 40.0, "IM": 55.0}
    feat = build_stage2_features_day(raw_x, (0, 1), entry_q, l1_day, ind, pools, fut)
    assert feat.shape == (n, len(ALL_STAGE2_FEATURES))
    assert np.isfinite(feat).all()
    assert np.allclose(feat[:, 7], 0.4)


def test_two_stage_oof_recovers_orthogonal_stage2_alpha_and_blocks_future_maturity():
    rng = np.random.default_rng(7)
    months = ["2024-03", "2024-04", "2024-05", "2024-06", "2024-07", "2024-08", "2024-09"]
    days = [f"{m}-{d:02d}" for m in months for d in (3, 10, 17, 24)]
    rows_per_day = 40
    dates = np.repeat(days, rows_per_day).astype(str)
    maturity = dates.copy()
    n = len(dates)
    z_old = rng.normal(0.0, 1.0, size=(n, 12))
    z_new = rng.normal(0.0, 1.0, size=(n, len(ALL_STAGE2_FEATURES)))
    true_net = 15.0 * z_old[:, 0] + 25.0 * z_new[:, 0] + rng.normal(0.0, 3.0, size=n)

    params = dict(
        objective="regression", learning_rate=0.1, num_leaves=7, max_depth=3,
        min_data_in_leaf=15, max_bin=31, seed=11, deterministic=True,
        force_col_wise=True, verbosity=-1, num_threads=1,
    )
    base, comb, imp = fit_two_stage_oof(
        dates, maturity, z_old, z_new, true_net,
        params, 30, params, 25, {"2A": IDX_2A, "2ABC": IDX_2ABC}, warmup_blocks=2,
    )
    oof = dates >= "2024-07-01"
    mse_base = float(np.mean((true_net[oof] - base[oof]) ** 2))
    mse_s2 = float(np.mean((true_net[oof] - comb["2A"][oof]) ** 2))
    assert mse_s2 < mse_base * 0.65
    assert imp["2A"]["a_quote_cov"] > 0.5

    # 篡改未来收益成熟日验证严格因果：尚未平仓的跨月样本不得进入当月模型
    mat_future = maturity.copy()
    poison_mask = (dates >= "2024-06-01") & (dates < "2024-07-01")
    mat_future[poison_mask] = "2024-08-24"
    poisoned_net = true_net.copy()
    poisoned_net[poison_mask] = -9999.0
    base_clean_jul = base[(dates >= "2024-07-01") & (dates < "2024-08-01")]
    # 将 2024-06 全部标记为 2024-08 成熟后，2024-07 折的预测完全不受 -9999 污染
    base_p, _, _ = fit_two_stage_oof(
        dates, mat_future, z_old, z_new, poisoned_net,
        params, 30, params, 25, {}, warmup_blocks=2,
    )
    # 与直接删去 2024-06 未成熟行的 2024-07 预测逐值一致
    keep_pre = ~poison_mask
    base_ref, _, _ = fit_two_stage_oof(
        dates[keep_pre], maturity[keep_pre], z_old[keep_pre], z_new[keep_pre], true_net[keep_pre],
        params, 30, params, 25, {}, warmup_blocks=2,
    )
    jul_p = base_p[(dates >= "2024-07-01") & (dates < "2024-08-01")]
    jul_ref = base_ref[(dates[keep_pre] >= "2024-07-01") & (dates[keep_pre] < "2024-08-01")]
    assert np.allclose(jul_p, jul_ref)
    assert not np.allclose(base_clean_jul, jul_p)


def test_stage3_and_stage4_capital_conservation():
    days = tuple(f"2024-{m:02d}-{d:02d}" for m in (7, 8, 9) for d in (3, 10, 17, 24))
    n_per_day = 20
    dates = np.repeat(days, n_per_day).astype(str)
    n = len(dates)
    pools = np.tile(["300", "500", "1000", "2000", "other"], n // 5).astype(str)
    h_dict = dict(
        gross_buy=np.full(n, 28.0),
        gross_sell=np.full(n, 24.0),
        spread_buy=np.full(n, 4.0),
        spread_sell=np.full(n, 4.0),
        maturity=dates,
        f5_buy=np.zeros(n, dtype=bool),
        f5_sell=np.zeros(n, dtype=bool),
    )
    panel = MultiHorizonPanel(
        days=days,
        oof_days=days,
        dates=dates,
        pools=pools,
        raw=np.zeros((n, 4)),
        stage2_x=np.zeros((n, len(ALL_STAGE2_FEATURES))),
        m10_state=np.zeros((n, 12)),
        horizons={"m10": h_dict, "morning": h_dict, "close": h_dict},
        lag_amount=np.full(n, 3e8),
        entry_turnover=np.full(n, 4e6),
        stock_open_to_close_ret={d: np.full(n_per_day, 0.001) for d in days},
        futures_daily_ret={k: np.full(len(days), 0.0012) for k in ("IF", "IC", "IM")},
    )
    pb = np.tile(np.linspace(-10.0, 25.0, n_per_day), len(days))
    ps = np.tile(np.linspace(22.0, -12.0, n_per_day), len(days))
    p_cont = np.full(n, 3.0)
    s3, streams = evaluate_stage3_triggers_and_pools(panel, pb, ps, p_cont, p_cont, pb, ps)
    assert s3["triggers"]["hurdle_10bp"]["weighted_trade_net_bp"]["mean"] > 10.0
    assert set(s3["index_pools"]) == {
        "csi300", "csi500", "csi1000", "csi2000", "csi1800_300_500_1000", "full_high_liq"
    }

    s4 = evaluate_stage4_capital_structures(
        streams, panel.futures_daily_ret, np.full(len(days), 0.001)
    )
    assert s4["principal_rmb"] == PRINCIPAL_RMB
    c02 = s4["scheme_a_cash_account"]["cash_02pct"]
    c20 = s4["scheme_a_cash_account"]["cash_20pct"]
    assert c02["bidir_recycled_annual_alpha_pct"] > c02["buy_only_annual_alpha_pct"]
    assert c20["buy_only_annual_alpha_pct"] >= c02["buy_only_annual_alpha_pct"]
    b70 = s4["scheme_b_futures_overlay"]["phys_70_fut_30_M1000"]
    assert b70["total_index_beta_pct"] == 100.0
    assert b70["pure_t0_annual_alpha_pct"] > c02["buy_only_annual_alpha_pct"]


def test_normalize_prior_l1_frame_derives_missing_ohlc_and_float_shares():
    import io
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    from research.t0_eval_fixture.stages234 import _normalize_prior_l1_frame

    cols = ["date", "code", "prev_close", "open", "close", "high", "low",
            "limit_up", "limit_down", "total_turnover", "circulation_a"]
    df_in = pd.DataFrame({
        "date": ["2023-12-29", "2023-12-29", "2024-01-02"],
        "code": ["600000", "000001", "600000"],
        "market": ["XSHG", "XSHE", "XSHG"],
        "prev_close": [6.58, 9.60, 6.62],
        "open": [6.60, 9.62, 6.63],
        "close": [6.62, 9.65, 6.60],
        "limit_up": [7.24, 10.56, 7.28],
        "limit_down": [5.92, 8.64, 5.96],
        "total_turnover": [1.986e8, 7.5e8, 2.1e8],
        "volume": [3.0e7, 7.8e7, 3.1e7],
        "turnover_rate": [0.15, 0.40, 0.16],
    })
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(df_in, preserve_index=False), buf)
    out = _normalize_prior_l1_frame(buf.getvalue(), cols)
    assert len(out) == 1
    row = out.iloc[0]
    assert row["code"] == "600000" and row["date_s"] == "2023-12-29"
    assert row["high"] == pytest.approx(6.62)
    assert row["low"] == pytest.approx(6.60)
    assert row["circulation_a"] == pytest.approx(2.0e10)


def test_pava_causal_calibration_and_greedy_priority_allocation():
    from research.t0_eval_fixture.stages234 import (
        _greedy_fill_day,
        calibrate_causal_pava_oof,
        pava_nondecreasing,
    )

    curve = pava_nondecreasing(np.array([-15.0, 8.0, 2.0, 24.0]), np.array([10.0, 10.0, 10.0, 10.0]))
    assert np.all(np.diff(curve) >= -1e-12)
    assert curve[1] == pytest.approx(5.0) and curve[2] == pytest.approx(5.0)

    # 验证因果校准：尚未成熟的 2024-06 样本不得污染 2024-07 校准曲线
    days_pre = [f"2024-05-{d:02d}" for d in (6, 13, 20, 27)] + [f"2024-06-{d:02d}" for d in (3, 10, 17, 24)]
    days_oof = [f"2024-07-{d:02d}" for d in (3, 10)]
    all_d = days_pre + days_oof
    n_per = 60
    dates = np.repeat(all_d, n_per).astype(str)
    maturity = dates.copy()
    raw_s = np.tile(np.linspace(-2.0, 2.0, n_per), len(all_d))
    real_net = 20.0 * raw_s

    cal_clean = calibrate_causal_pava_oof(dates, maturity, raw_s, real_net, n_bins=10, min_history_rows=100)
    oof_mask = dates >= "2024-07-01"
    assert cal_clean[oof_mask][-1] > 20.0 and cal_clean[oof_mask][0] < -20.0

    mat_poison = maturity.copy()
    jun = (dates >= "2024-06-01") & (dates < "2024-07-01")
    mat_poison[jun] = "2024-08-15"
    net_poison = real_net.copy()
    net_poison[jun] = -99999.0
    cal_poison = calibrate_causal_pava_oof(dates, mat_poison, raw_s, net_poison, n_bins=10, min_history_rows=100)
    keep = ~jun
    cal_ref = calibrate_causal_pava_oof(dates[keep], maturity[keep], raw_s[keep], real_net[keep], n_bins=10, min_history_rows=100)
    assert np.allclose(cal_poison[oof_mask], cal_ref[dates[keep] >= "2024-07-01"])

    # 验证贪心优先分配严格优于全池均摊稀释
    scores = np.array([5.0, 30.0, 18.0])
    caps = np.array([500_000.0, 500_000.0, 500_000.0])
    net_bp = np.array([4.0, 32.0, 16.0])
    notional, real_pnl, ex_pnl, f5_not, n_act = _greedy_fill_day(
        scores, caps, net_bp, net_bp, np.array([False, True, False]), 750_000.0
    )
    assert notional == pytest.approx(750_000.0) and n_act == 2
    assert f5_not == pytest.approx(500_000.0)
    assert real_pnl == pytest.approx(500_000.0 * 32e-4 + 250_000.0 * 16e-4)


