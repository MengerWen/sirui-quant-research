"""波次 4 轨 2 双端单元测试：10 因子合成派发/逼空辨识力、因果不变性、425/117 截断一致、W4-P12 分层仅去克隆及 W4-P11 7 重 PIT 断言。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    CausalLeakageError,
    assert_causal_invariance,
    compute_clean_label,
)
from research.t0_eval_fixture.track_c_xshe import (
    CLOCK_NS,
    FROZEN_DEV_CATALOG_SHA256,
    FROZEN_EVAL_KERNEL_SHA256,
    FROZEN_WAVE_SPEC_SCHEMA_SHA256,
    FUTURES_1M_DELIVERY_LAG_NS,
    GRID_18_INDICES,
    assert_frozen_identities,
)
from research.t0_eval_fixture.wave2_c_bridge_exporter import write_parquet_zstd
from research.t0_eval_fixture.wave3_factor_factory import (
    OOF_FIRST_DATE,
    UNLOCK_NS_AUCTION_0925,
    UNLOCK_NS_OPEN5M_0935_PLUS5S,
    UNLOCK_NS_PREV_DAY,
    WARMUP_CUTOFF_DATE,
    WAVE3_EVAL_HORIZONS,
    WarmupLabelFirewallError,
)
from research.t0_eval_fixture.wave4_sell_regime_factors import (
    W4_ALL_10_FACTOR_COLUMNS,
    W4_DAILY_COLUMN_UNLOCK_NS_MAP,
    W4_DAILY_FEATURE_COLUMNS,
    W4_MINUTE_ALL_FEATURE_COLUMNS,
    W4_WARMUP_LEDGER_SCHEMA,
    _materialize_wangly_130col_bounded,
    _shard_year_exceeds_max_date,
    _verify_exported_w4_sidecar_dir,
    apply_wave4_feature_availability_gate,
    build_wave4_column_unlock_manifest,
    build_w4_daily_priors_table,
    compute_day_w4_minute_features_arrays,
    compute_prior_20d_5m_turnover_quantiles_day,
    compute_rolling_5m_amt_matrix,
    compute_w4_daily_factors,
    screen_wave4_warmup_asymmetric_stratified,
    write_parquet_bss_zstd,
)
from research.t0_eval_fixture.wave3_bridge_exporter import load_wangly_130col_priors
from research.t0_eval_fixture.wenjie_s3_sse340_and_barra17_connector import (
    BARRA_17_STYLE_COLS,
    CROSS_MARKET_FUTURES_BUFFER_NS,
    PITContractError,
    SSE340_DEFAULT_UNLOCK_CLOCK_NS,
    WenjieS3SSE340Barra17Connector,
    assert_barra_pit_t_minus_1_trading_day,
    assert_causal_cross_sectional_standardization,
    assert_feature_columns_whitelist_and_blacklist,
    assert_minute_bar_causality,
    assert_pit_constituent_st_and_nullable_halted,
    assert_sse340_column_unlock_gate,
    pit_merge_asof_same_day,
    standardize_cross_section_pit,
)
from algobench.ml.contracts import ContractError


def _warmup_bdays(n: int = 35) -> list[str]:
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-02", WARMUP_CUTOFF_DATE)][:n]


def _make_w4_synthetic_day(n_sub: int = 20, seed: int = 20261224, market: str = "XSHE") -> dict:
    rng = np.random.default_rng(seed)
    prefix = "00" if market == "XSHE" else "60"
    codes = [f"{prefix}{1000 + i:04d}" for i in range(n_sub)]
    base_px = np.linspace(10.0, 40.0, n_sub)
    steps = rng.normal(0.0, 0.0016, size=(n_sub, 240))
    close_1m = base_px[:, None] * np.cumprod(1.0 + steps, axis=1)
    open_1m = np.empty_like(close_1m)
    open_1m[:, 0] = base_px
    open_1m[:, 1:] = close_1m[:, :-1]
    high_1m = np.maximum(open_1m, close_1m) * (1.0 + rng.uniform(0.0002, 0.0020, size=(n_sub, 240)))
    low_1m = np.minimum(open_1m, close_1m) * (1.0 - rng.uniform(0.0002, 0.0020, size=(n_sub, 240)))
    vol_1m = rng.uniform(8_000.0, 60_000.0, size=(n_sub, 240))
    amt_1m = vol_1m * close_1m
    l1_open = base_px.copy()
    l1_prev_close = base_px * 0.995
    l1_lu = l1_prev_close * 1.10
    l1_ld = l1_prev_close * 0.90
    lag_amount = rng.uniform(8e7, 5e8, size=n_sub)
    ind_codes = np.array([i % 4 for i in range(n_sub)], dtype=np.int32)
    pool_idx = np.array([i % 4 for i in range(n_sub)], dtype=np.int32)
    tail_beta_asym = rng.uniform(-0.6, 0.6, size=n_sub)
    fut_1m = rng.normal(0.0, 6.0, size=(3, 240))
    p_idx = np.full((n_sub, 3), -1, dtype=np.int32)
    p_w = np.zeros((n_sub, 3), dtype=np.float32)
    for i in range(n_sub):
        cands = [j for j in range(n_sub) if ind_codes[j] != ind_codes[i]][:3]
        p_idx[i, : len(cands)] = cands
        p_w[i, : len(cands)] = 1.0 / len(cands)
    return dict(
        day_str="2024-06-03",
        codes=codes,
        open_1m=open_1m,
        close_1m=close_1m,
        low_1m=low_1m,
        high_1m=high_1m,
        vol_1m=vol_1m,
        amt_1m=amt_1m,
        l1_open=l1_open,
        l1_prev_close=l1_prev_close,
        l1_limit_up=l1_lu,
        l1_limit_down=l1_ld,
        lag_amount=lag_amount,
        ind_codes=ind_codes,
        pool_idx=pool_idx,
        tail_beta_asym=tail_beta_asym,
        fut_ret_1m_bp=fut_1m,
        concept_peer_idx=p_idx,
        concept_peer_weights=p_w,
    )


def test_frozen_sha256_and_ast_zero_raw_parquet():
    ids = assert_frozen_identities(enforce_book_sha=False)
    assert ids["eval_kernel_sha256"] == FROZEN_EVAL_KERNEL_SHA256
    assert ids["dev_catalog_sha256"] == FROZEN_DEV_CATALOG_SHA256
    assert ids["wave_spec_schema_sha256"] == FROZEN_WAVE_SPEC_SCHEMA_SHA256

    pkg_root = Path(__file__).resolve().parents[1]
    assert scan_ast_raw_parquet_violations(pkg_root) == []
    cli_path = pkg_root.parents[1] / "scripts" / "run_wave4_track2_factors.py"
    assert scan_source_for_raw_parquet_violations(
        cli_path.read_text(encoding="utf-8"), rel_path="scripts/run_wave4_track2_factors.py"
    ) == []


def test_distribution_vs_squeeze_discrimination_and_lunch_isolation():
    inp = _make_w4_synthetic_day(n_sub=12, seed=7)
    # 股 0：涨停前缩量惜售逼空（D_- 高危）— 逼近涨停、成交缩量、上影线小
    # 股 1：高位巨量派发滞涨 — 同样逼近涨停、巨量成交、长上影线收在低位、多次冲高回落
    pc0 = 20.0
    lu0 = 22.0
    for j in (0, 1):
        inp["l1_prev_close"][j] = pc0
        inp["l1_limit_up"][j] = lu0
        inp["l1_limit_down"][j] = 18.0
        inp["l1_open"][j] = 21.3
        inp["lag_amount"][j] = 2.0e8
        inp["ind_codes"][j] = 0

    # 股 0 稳步缩量推高至 21.85（距涨停 < 1%）
    ramp = np.linspace(21.30, 21.88, 240)
    inp["close_1m"][0] = ramp
    inp["open_1m"][0] = ramp - 0.01
    inp["high_1m"][0] = ramp + 0.005
    inp["low_1m"][0] = ramp - 0.015
    inp["vol_1m"][0] = 2_000.0
    inp["amt_1m"][0] = 2_000.0 * ramp

    # 股 1 同样在 21.85 附近但巨量、长上影线、收低、反复冲高不破
    inp["open_1m"][1] = 21.82
    inp["close_1m"][1] = 21.74 + np.where(np.arange(240) % 2 == 0, 0.01, -0.01)
    inp["high_1m"][1] = 21.95
    inp["low_1m"][1] = 21.70
    inp["high_1m"][1, 10] = 21.97  # 建立前高
    inp["vol_1m"][1] = 80_000.0
    inp["amt_1m"][1] = 80_000.0 * 21.85

    # 同行业股 2..4 逼近涨停，检验 LOO 广度 > 0
    for j in (2, 3):
        inp["l1_prev_close"][j] = 10.0
        inp["l1_limit_up"][j] = 11.0
        inp["close_1m"][j] = 10.88
        inp["ind_codes"][j] = 0

    tbl, diag = compute_day_w4_minute_features_arrays(**inp)
    assert diag["lunch_non_null_count"] == 0
    n_sub = len(inp["codes"])
    mi = 40
    s1 = tbl["w4_s1_price_vol_elasticity_5m"].to_numpy().reshape(n_sub, 240)[:, mi]
    s3 = tbl["w4_s3_turnover_20d_qtl_near_limit_up"].to_numpy().reshape(n_sub, 240)[:, mi]
    s4 = tbl["w4_s4_vol_weighted_upper_wick_close_loc"].to_numpy().reshape(n_sub, 240)[:, mi]
    s5 = tbl["w4_s5_intraday_high_retest_fail_count"].to_numpy().reshape(n_sub, 240)[:, mi]
    s7 = tbl["w4_s7_concept_and_market_limit_up_breadth_loo"].to_numpy().reshape(n_sub, 240)[:, mi]

    assert s1[0] > s1[1]   # 惜售逼空价格成交弹性高于巨量滞涨派发
    assert s3[0] < s3[1]   # 惜售逼空换手分位低于巨量派发
    assert s4[1] > s4[0]   # 巨量派发上影线拒绝率与收低度高于惜售逼空
    assert s5[1] > s5[0]   # 巨量派发冲高不破失败次数高于单边稳推
    assert s7[0] > 0.25    # 同行业多股逼近涨停，LOO 广度显著为正

    # 午休隔离篡改测试：极端篡改 11:00..11:30 价格不得影响 13:01..13:05 及 s10 的 13:01..13:16
    inp_p = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp.items()}
    inp_p["close_1m"][:, 90:120] *= 2.5
    inp_p["high_1m"][:, 90:120] *= 2.5
    inp_p["low_1m"][:, 90:120] *= 2.5
    tbl_p, diag_p = compute_day_w4_minute_features_arrays(**inp_p)
    assert diag_p["lunch_non_null_count"] == 0
    for col in ("w4_s1_price_vol_elasticity_5m", "w4_s2_signed_tick_vol_x_dist_limit_up", "w4_s3_turnover_20d_qtl_near_limit_up", "w4_s4_vol_weighted_upper_wick_close_loc"):
        va = tbl[col].to_numpy().reshape(n_sub, 240)[:, 120:125]
        assert not np.any(np.isfinite(va))
    assert not np.any(np.isfinite(tbl["w4_s10_vol_of_vol_dispersion_x_tail_beta"].to_numpy().reshape(n_sub, 240)[:, 120:136]))


def test_causal_invariance_futures_lag1_and_unlock_gate():
    inp = _make_w4_synthetic_day(n_sub=12, seed=91)
    n_sub = len(inp["codes"])
    avail_ns = CLOCK_NS.copy()

    def _predictor(data, cut_ns: int) -> np.ndarray:
        ts = data["available_at_ns"]
        o = np.full((n_sub, 240), np.nan)
        c = np.full((n_sub, 240), np.nan)
        lo = np.full((n_sub, 240), np.nan)
        hi = np.full((n_sub, 240), np.nan)
        vl = np.zeros((n_sub, 240))
        am = np.zeros((n_sub, 240))
        f1 = np.zeros((3, 240))
        keep = np.flatnonzero(ts <= cut_ns)
        for pi in keep.tolist():
            m = int(data["minute_idx"][pi])
            o[:, m] = data["open_mat"][pi]
            c[:, m] = data["close_mat"][pi]
            lo[:, m] = data["low_mat"][pi]
            hi[:, m] = data["high_mat"][pi]
            vl[:, m] = data["vol_mat"][pi]
            am[:, m] = data["amt_mat"][pi]
            if int(data["fut_avail_ns"][pi]) <= cut_ns:
                f1[:, m] = data["fut_mat"][pi]
        m_cut = int(np.max(data["minute_idx"][keep]))
        tbl, _ = compute_day_w4_minute_features_arrays(
            **{**inp, "open_1m": o, "close_1m": c, "low_1m": lo, "high_1m": hi, "vol_1m": vl, "amt_1m": am, "fut_ret_1m_bp": f1}
        )
        return np.column_stack([
            np.nan_to_num(tbl[col].to_numpy().reshape(n_sub, 240)[:, m_cut], nan=0.0)
            for col in W4_MINUTE_ALL_FEATURE_COLUMNS
        ])

    md = {
        "available_at_ns": avail_ns,
        "fut_avail_ns": avail_ns + FUTURES_1M_DELIVERY_LAG_NS,
        "minute_idx": np.arange(240, dtype=np.int64),
        "_probe": inp["close_1m"][0].copy(),
        "open_mat": inp["open_1m"].T.copy(),
        "close_mat": inp["close_1m"].T.copy(),
        "low_mat": inp["low_1m"].T.copy(),
        "high_mat": inp["high_1m"].T.copy(),
        "vol_mat": inp["vol_1m"].T.copy(),
        "amt_mat": inp["amt_1m"].T.copy(),
        "fut_mat": inp["fut_ret_1m_bp"].T.copy(),
    }
    for cut_m in (25, 80, 150, 224):
        res = assert_causal_invariance(
            _predictor, md, int(CLOCK_NS[cut_m]), time_col="available_at_ns",
            value_cols=["_probe", "open_mat", "close_mat", "low_mat", "high_mat", "vol_mat", "amt_mat", "fut_mat"],
            run_builtin_poison_negative_control=True,
        )
        assert res["max_abs_diff_truncation"] == 0.0
        assert res["max_abs_diff_perturbation"] == 0.0
        assert res["poison_1tick_negative_control_caught"] is True

    # w4_s10 期指 +5s 缓冲验证：篡改 mi=25 期指不影响 row 25；篡改 mi=24 必影响 row 25
    tbl_base, _ = compute_day_w4_minute_features_arrays(**inp)
    inp_same = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp.items()}
    inp_same["fut_ret_1m_bp"][:, 25] = 450.0
    tbl_same, _ = compute_day_w4_minute_features_arrays(**inp_same)
    inp_prev = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp.items()}
    inp_prev["fut_ret_1m_bp"][:, 24] = 450.0
    tbl_prev, _ = compute_day_w4_minute_features_arrays(**inp_prev)

    col10 = "w4_s10_vol_of_vol_dispersion_x_tail_beta"
    np.testing.assert_array_equal(
        tbl_base[col10].to_numpy().reshape(n_sub, 240)[:, 25],
        tbl_same[col10].to_numpy().reshape(n_sub, 240)[:, 25],
    )
    assert not np.allclose(
        tbl_base[col10].to_numpy().reshape(n_sub, 240)[:, 25],
        tbl_prev[col10].to_numpy().reshape(n_sub, 240)[:, 25],
        equal_nan=True,
    )

    # 3 级解锁时钟门禁：09:29:59, 09:31:00, 09:35:00, 09:35:05
    dec = np.array([34_199_000_000_000, 34_260_000_000_000, 34_500_000_000_000, 34_505_000_000_000], dtype=np.int64)
    gated, _ = apply_wave4_feature_availability_gate(
        {
            "w4_s9_d130_large_order_net_buy_asymmetry": np.ones(4),
            "w4_s6_limit_streak_prev_limit_gap_state": np.ones(4),
            "w4_s8_t1_gain_overhang_x_gap_exhaustion": np.ones(4),
        },
        dec,
        decision_mode="grid",
    )
    assert W4_DAILY_COLUMN_UNLOCK_NS_MAP["w4_s9_d130_large_order_net_buy_asymmetry"] == UNLOCK_NS_PREV_DAY
    assert W4_DAILY_COLUMN_UNLOCK_NS_MAP["w4_s6_limit_streak_prev_limit_gap_state"] == UNLOCK_NS_AUCTION_0925
    assert W4_DAILY_COLUMN_UNLOCK_NS_MAP["w4_s8_t1_gain_overhang_x_gap_exhaustion"] == UNLOCK_NS_OPEN5M_0935_PLUS5S
    assert np.all(np.isfinite(gated["w4_s9_d130_large_order_net_buy_asymmetry"]))
    assert np.isnan(gated["w4_s6_limit_streak_prev_limit_gap_state"][0]) and np.all(np.isfinite(gated["w4_s6_limit_streak_prev_limit_gap_state"][1:]))
    assert np.all(np.isnan(gated["w4_s8_t1_gain_overhang_x_gap_exhaustion"][:3])) and np.isfinite(gated["w4_s8_t1_gain_overhang_x_gap_exhaustion"][3])

    with pytest.raises(CausalLeakageError):
        apply_wave4_feature_availability_gate(
            {"w4_s10_vol_of_vol_dispersion_x_tail_beta": np.array([1.0])},
            np.array([34_800_000_000_000], dtype=np.int64),
            minute_bar_end_ns=np.array([34_800_000_000_000], dtype=np.int64),
            minute_fut_avail_ns=np.array([34_860_000_000_001], dtype=np.int64),
        )


def test_truncation_invariance_35d_vs_25d_and_sidecar_roundtrip(tmp_path: Path):
    rng = np.random.default_rng(333)
    n_days, n_codes = 35, 10
    hist_ret = rng.normal(0.0, 0.015, size=(n_days, n_codes))
    hist_pc = np.full((n_days, n_codes), 15.0)
    hist_cl = hist_pc * (1.0 + hist_ret)
    hist_hi = hist_cl * 1.01
    hist_lu = hist_pc * 1.10
    hist_vol = rng.uniform(1e5, 5e5, size=(n_days, n_codes))
    val = np.ones((n_days, n_codes), dtype=bool)
    mkt_ret = np.mean(hist_ret, axis=1)
    beta_20 = np.ones((n_days, n_codes), dtype=np.float32)
    act = np.ones((n_days, n_codes), dtype=bool)
    act[:25, 9] = False
    open5m = rng.uniform(1e6, 5e6, size=(n_days, n_codes))
    d130_raw = {"VAR-ACTIVITY-GRAIN-001-01": rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32)}
    d130_comp = {"w3_d130_tplusone_gainmass_0935": rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32)}

    d_full, tb_full = compute_w4_daily_factors(
        hist_close=hist_cl, hist_high=hist_hi, hist_limit_up=hist_lu, hist_prev_close=hist_pc,
        hist_volume=hist_vol, hist_ret_dec=hist_ret, valid_trade_h=val, mkt_ret_h=mkt_ret,
        dev_hi=list(range(n_days)), l1_open=hist_pc * 1.005, l1_prev_close=hist_pc, l1_limit_up=hist_lu,
        lag_amount=hist_vol * hist_pc, beta_20d_mkt=beta_20, active_mask_2d=act, amt_open5m=open5m,
        d130_raw_stock=d130_raw, d130_composites=d130_comp,
    )
    d_cut, tb_cut = compute_w4_daily_factors(
        hist_close=hist_cl[:25], hist_high=hist_hi[:25], hist_limit_up=hist_lu[:25], hist_prev_close=hist_pc[:25],
        hist_volume=hist_vol[:25], hist_ret_dec=hist_ret[:25], valid_trade_h=val[:25], mkt_ret_h=mkt_ret[:25],
        dev_hi=list(range(25)), l1_open=(hist_pc * 1.005)[:25], l1_prev_close=hist_pc[:25], l1_limit_up=hist_lu[:25],
        lag_amount=(hist_vol * hist_pc)[:25], beta_20d_mkt=beta_20[:25], active_mask_2d=act[:25], amt_open5m=open5m[:25],
        d130_raw_stock={"VAR-ACTIVITY-GRAIN-001-01": d130_raw["VAR-ACTIVITY-GRAIN-001-01"][:25]},
        d130_composites={"w3_d130_tplusone_gainmass_0935": d130_comp["w3_d130_tplusone_gainmass_0935"][:25]},
    )
    for col in W4_DAILY_FEATURE_COLUMNS:
        np.testing.assert_array_equal(d_full[col][:25], d_cut[col])
    np.testing.assert_array_equal(tb_full[:25], tb_cut)

    # 侧车 BSS+Zstd9 回读验真
    inp = _make_w4_synthetic_day(n_sub=10, seed=55)
    d_str = "2024-06-03"
    mf_tbl, _ = compute_day_w4_minute_features_arrays(**inp, output_minute_indices=GRID_18_INDICES)
    write_parquet_bss_zstd(mf_tbl, tmp_path / "minute_features_w4_xshe" / f"{d_str}.parquet")
    dp_tbl, _ = build_w4_daily_priors_table(
        days=[d_str], all_codes=inp["codes"],
        day_active_code_indices=[np.arange(10, dtype=np.int32)],
        feature_matrices={c: np.zeros((1, 10), dtype=np.float32) for c in W4_DAILY_FEATURE_COLUMNS},
    )
    write_parquet_zstd(dp_tbl, tmp_path / "daily_priors_w4_xshe.parquet")
    v = _verify_exported_w4_sidecar_dir(tmp_path, "XSHE", [d_str], [d_str])
    assert v["grid18_cutoffs_verified"] is True
    assert v["lunch_isolation_verified"] is True
    assert v["primary_key_unique_verified"] is True

    # qtl_20d 分位数在无未来信息下严格在 [0, 1]
    amt5 = compute_rolling_5m_amt_matrix(inp["amt_1m"])
    q = compute_prior_20d_5m_turnover_quantiles_day(amt5, np.stack([amt5 * 0.8] * 8, axis=0), inp["lag_amount"])
    fin_q = q[np.isfinite(q)]
    assert len(fin_q) > 0 and float(fin_q.min()) >= 0.0 and float(fin_q.max()) <= 1.0

    # 清单零证券代码校验
    man = build_wave4_column_unlock_manifest(git_revision="testsha")
    assert len(man["columns"]) == 10
    assert_zero_security_codes(man)


def test_w4_p12_asymmetric_stratified_clone_only_no_hard_prune():
    days = _warmup_bdays(30)
    rng = np.random.default_rng(1234)
    n_s = 60
    dates_arr = np.repeat(days, n_s)
    n = len(dates_arr)
    slots_arr = np.full(n, "grid_05")
    dec_ns = np.full(n, int(CLOCK_NS[20]), dtype=np.int64)
    strata = np.array(["5pct_st" if i % 6 == 0 else ("20pct_chinext" if i % 3 == 0 else "10pct_main") for i in range(n)], dtype=object)

    sig_main = rng.normal(0.0, 1.0, size=n)
    sig_clone = 0.97 * sig_main + 0.15 * rng.normal(0.0, 1.0, size=n)
    sig_band = 0.82 * sig_main + 0.57 * rng.normal(0.0, 1.0, size=n)
    sig_weak_regime = rng.normal(0.0, 1.0, size=n)  # 纯噪声弱因子，绝不能被硬淘汰！

    e_mid = np.full(n, 20.0)
    buy_y = {}
    sell_y = {}
    for h in WAVE3_EVAL_HORIZONS:
        ret = 15.0 * sig_main + rng.normal(0.0, 10.0, size=n)
        out_m = e_mid * (1.0 + ret * 1e-4)
        buy_y[h] = compute_clean_label(dates=dates_arr, entry_bid1=e_mid - 0.01, entry_ask1=e_mid + 0.01, exit_bid1=out_m - 0.01, exit_ask1=out_m + 0.01, side="buy", slot_keys=slots_arr).residual_bp
        sell_y[h] = compute_clean_label(dates=dates_arr, entry_bid1=e_mid - 0.01, entry_ask1=e_mid + 0.01, exit_bid1=out_m - 0.01, exit_ask1=out_m + 0.01, side="sell", slot_keys=slots_arr).residual_bp

    dm = (sig_main + rng.normal(0.0, 0.5, size=n)) > 1.5
    dp = (-sig_main + rng.normal(0.0, 0.5, size=n)) > 1.5

    # 越界 OOF 日期必拒
    bad_d = dates_arr.copy()
    bad_d[-1] = OOF_FIRST_DATE
    with pytest.raises(WarmupLabelFirewallError):
        screen_wave4_warmup_asymmetric_stratified(
            market="XSHE", dates=bad_d, slot_keys=slots_arr, decision_at_ns=dec_ns,
            board_strata_labels=strata, candidate_factors={"a": sig_main},
            buy_residual_bp_by_horizon=buy_y, sell_residual_bp_by_horizon=sell_y,
            d_minus_limit_up_15m=dm, d_plus_limit_down_15m=dp,
            arrival_half_spread_bp=np.full(n, 5.0),
        )

    led = screen_wave4_warmup_asymmetric_stratified(
        market="XSHE", dates=dates_arr, slot_keys=slots_arr, decision_at_ns=dec_ns,
        board_strata_labels=strata,
        candidate_factors={
            "sig_main": sig_main,
            "sig_clone": sig_clone,
            "sig_band": sig_band,
            "sig_weak_regime": sig_weak_regime,
        },
        buy_residual_bp_by_horizon=buy_y, sell_residual_bp_by_horizon=sell_y,
        d_minus_limit_up_15m=dm, d_plus_limit_down_15m=dp,
        arrival_half_spread_bp=np.full(n, 5.0),
    )
    assert led["schema"] == W4_WARMUP_LEDGER_SCHEMA
    assert led["oof_label_days_touched"] == 0
    assert led["clone_only_policy"]["hard_pruning_non_clones"] is False
    assert set(led["board_strata"].keys()) == {"5pct_st", "10pct_main", "20pct_chinext"}
    assert "sig_clone" in {r["factor_name"] for r in led["rejected_clones"]}
    assert "sig_band" in led["retained_non_clone_factors"]
    assert "sig_weak_regime" in led["retained_non_clone_factors"]
    assert len(led["correlated_pair_metadata"]) >= 1
    assert led["factors"]["sig_main"]["d_minus_limit_up_hazard_15m"]["auc_unsigned"] > 0.70
    assert led["factors"]["sig_main"]["d_plus_limit_down_hazard_15m"]["auc_unsigned"] > 0.70
    assert_zero_security_codes(led)


def test_w4_p11_all_seven_pit_assertions_and_connector_e2e(tmp_path: Path):
    cal = ["2024-05-30", "2024-05-31", "2024-06-03", "2024-06-04"]

    # ① Barra17 与申万行业 <= T-1 交易日（拦周末自然日越界与未补零代码）
    assert assert_barra_pit_t_minus_1_trading_day(
        ["2024-06-03"], ["2024-05-31"], cal, industry_snapshot_dates=["2024-05-31"], codes=["600001"]
    )["passed"]
    with pytest.raises((PITContractError, CausalLeakageError, ContractError)):
        assert_barra_pit_t_minus_1_trading_day(["2024-06-03"], ["2024-06-02"], cal)  # 周日越过周五 T-1！
    with pytest.raises(PITContractError):
        assert_barra_pit_t_minus_1_trading_day(["2024-06-03"], ["2024-06-03"], cal)
    with pytest.raises(PITContractError):
        assert_barra_pit_t_minus_1_trading_day(["2024-06-03"], ["2024-05-31"], cal, industry_snapshot_dates=["2024-06-01"])
    with pytest.raises(PITContractError):
        assert_barra_pit_t_minus_1_trading_day(["2024-06-03"], ["2024-05-31"], cal, codes=["600001.XSHG"])

    # ② SSE340 逐列默认锁定 09:35:05
    dec = np.array([34_500_000_000_000, 34_505_000_000_000], dtype=np.int64)
    g2, _ = assert_sse340_column_unlock_gate(
        {"sse_unknown_col": np.array([1.0, 2.0]), "sse_t1_col": np.array([3.0, 4.0])},
        dec,
        audited_unlock_manifest={"sse_t1_col": UNLOCK_NS_PREV_DAY},
    )
    assert np.isnan(g2["sse_unknown_col"][0]) and np.isfinite(g2["sse_unknown_col"][1])
    assert np.all(np.isfinite(g2["sse_t1_col"]))
    with pytest.raises(PITContractError):
        assert_sse340_column_unlock_gate({"sse_unknown_col": np.array([1.0, 2.0])}, dec, assert_pre_masked=True)
    with pytest.raises(PITContractError):
        assert_sse340_column_unlock_gate(
            {"sse_open5m_foo": np.array([1.0, 2.0])}, dec, audited_unlock_manifest={"sse_open5m_foo": UNLOCK_NS_PREV_DAY}
        )

    # ③ 白名单 + 黑名单双重拦截
    assert assert_feature_columns_whitelist_and_blacklist(["f1", "f2"], whitelist={"f1", "f2"})["passed"]
    for bad_col in ("raw_return", "short_return", "mid_return", "no_long", "no_short", "selection_eligible", "my_label", "fwd_5m", "target_bp"):
        with pytest.raises(PITContractError):
            assert_feature_columns_whitelist_and_blacklist([bad_col], whitelist={bad_col})
    with pytest.raises(PITContractError):
        assert_feature_columns_whitelist_and_blacklist(["unlisted_col"], whitelist={"f1"})

    # ④ 分钟 bar <= decision_at_ns（跨市场期指 +5s 缓冲）
    assert assert_minute_bar_causality(34_800_000_000_000, 34_800_000_000_000)["passed"]
    with pytest.raises(PITContractError):
        assert_minute_bar_causality(34_801_000_000_000, 34_800_000_000_000)
    assert assert_minute_bar_causality(
        34_800_000_000_000, 34_800_000_000_000 + CROSS_MARKET_FUTURES_BUFFER_NS, is_cross_market_futures=True
    )["passed"]
    with pytest.raises(PITContractError):
        assert_minute_bar_causality(34_800_000_000_000, 34_804_000_000_000, is_cross_market_futures=True)

    # ⑤ 成分股/ST <= T-1 且 halted nullable bool fail-closed
    hc, hk, _ = assert_pit_constituent_st_and_nullable_halted(
        ["2024-06-03", "2024-06-03"], cal,
        constituent_snapshot_dates=["2024-05-31", "2024-05-31"],
        st_snapshot_dates=["2024-05-31", "2024-05-31"],
        halted=[False, True],
    )
    assert hk.all() and hc.tolist() == [False, True]
    with pytest.raises(PITContractError):
        assert_pit_constituent_st_and_nullable_halted(
            ["2024-06-03"], cal, constituent_snapshot_dates=["2024-05-31"], st_snapshot_dates=["2024-05-31"], halted=[None], fail_closed_mode="raise"
        )
    hc_ex, hk_ex, _ = assert_pit_constituent_st_and_nullable_halted(
        ["2024-06-03", "2024-06-03"], cal,
        constituent_snapshot_dates=["2024-05-31", "2024-05-31"],
        st_snapshot_dates=["2024-05-31", "2024-05-31"],
        halted=[False, pd.NA],
        fail_closed_mode="exclude",
    )
    assert hc_ex[1] is np.bool_(True) and hk_ex[1] is np.bool_(False)
    with pytest.raises(PITContractError):
        assert_pit_constituent_st_and_nullable_halted(
            ["2024-06-03"], cal, constituent_snapshot_dates=["2024-06-03"], st_snapshot_dates=["2024-05-31"], halted=[False]
        )

    # ⑥ 截面标准化限同截面或 < fold_boundary
    z_ok, _ = standardize_cross_section_pit(
        [1.0, 2.0, 3.0], dates=["2024-06-03"] * 3, decision_at_ns=[34_800_000_000_000] * 3, mode="same_timestamp"
    )
    assert np.isclose(float(np.mean(z_ok)), 0.0, atol=1e-9)
    with pytest.raises(PITContractError):
        assert_causal_cross_sectional_standardization(
            section_dates=["2024-06-03", "2024-06-03"],
            section_timestamps_ns=[34_800_000_000_000, 34_800_000_000_000],
            fit_dates=["2024-06-03", "2024-06-04"],
            fit_timestamps_ns=[34_800_000_000_000, 34_800_000_000_000],
        )
    with pytest.raises(PITContractError):
        assert_causal_cross_sectional_standardization(
            section_dates=["2024-06-03"], section_timestamps_ns=[34_800_000_000_000],
            fit_dates=["2024-06-03"], fit_timestamps_ns=[34_800_000_000_000],
            fold_boundary_date="2024-06-03",
        )

    # ⑦ merge_asof 强制 backward、显式正 tolerance_ns 与同日 ('date', 'code')
    left_df = pd.DataFrame({
        "date": ["2024-06-03", "2024-06-04"],
        "code": ["600001", "600001"],
        "decision_at_ns": [34_505_000_000_000, 34_505_000_000_000],
    })
    right_df = pd.DataFrame({
        "date": ["2024-06-03", "2024-06-03"],
        "code": ["600001", "600001"],
        "bar_end_ns": [34_500_000_000_000, 34_560_000_000_000],
        "sse_feat": [1.5, 9.9],
    })
    mg, a7 = pit_merge_asof_same_day(
        left_df, right_df, left_time_col="decision_at_ns", right_time_col="bar_end_ns", tolerance_ns=60_000_000_000
    )
    assert mg.loc[mg["date"] == "2024-06-03", "sse_feat"].iloc[0] == 1.5
    # 次日 2024-06-04 绝不允许跨日前向填充前一日数据
    assert pd.isna(mg.loc[mg["date"] == "2024-06-04", "sse_feat"].iloc[0])
    assert a7["matched_rows"] == 1
    with pytest.raises(PITContractError):
        pit_merge_asof_same_day(left_df, right_df, left_time_col="decision_at_ns", right_time_col="bar_end_ns", tolerance_ns=60_000_000_000, direction="forward")
    with pytest.raises(PITContractError):
        pit_merge_asof_same_day(left_df, right_df, left_time_col="decision_at_ns", right_time_col="bar_end_ns", tolerance_ns=0)
    with pytest.raises(PITContractError):
        pit_merge_asof_same_day(left_df, right_df, left_time_col="decision_at_ns", right_time_col="bar_end_ns", tolerance_ns=60_000_000_000, by=("code",))

    # 连接器合成夹具端到端闭环（零 SQL、零 wenjie）
    b_dir = tmp_path / "barra_exposure"
    r_dir = tmp_path / "daily_ref" / "stock"
    b_data = {
        "date": ["2024-05-31"] * 3,
        "code": ["600001", "600002", "600003"],
        "market": ["XSHG"] * 3,
        **{c: [float(i + 1) * 0.1 for i in range(3)] for c in BARRA_17_STYLE_COLS},
    }
    write_parquet_zstd(pa.table(b_data), b_dir / "2024-05.parquet")
    write_parquet_zstd(
        pa.table({
            "date": ["2024-05-31"] * 3,
            "code": ["600001", "600002", "600003"],
            "market": ["XSHG"] * 3,
            "industry": ["银行", "计算机", "银行"],
            "is_suspended": [False, False, False],
        }),
        r_dir / "2024-05.parquet",
    )
    sse_p = tmp_path / "sse340_2024-06-03.parquet"
    write_parquet_zstd(
        pa.table({
            "date": ["2024-06-03"] * 3,
            "code": ["600001", "600002", "600003"],
            "bar_end_ns": [34_500_000_000_000] * 3,
            "sse_c001": [0.5, -0.5, 1.0],
        }),
        sse_p,
    )
    conn = WenjieS3SSE340Barra17Connector(trading_calendar=cal, barra_root=tmp_path)
    barra_df, _ = conn.load_barra17_and_sw_industry(target_dates=["2024-06-03"], market="XSHG")
    sse_df, _ = conn.load_sse340_day(
        day_str="2024-06-03", panel_path=sse_p, sse340_columns=["sse_c001"],
        decision_at_ns=SSE340_DEFAULT_UNLOCK_CLOCK_NS,
    )
    ev_df = pd.DataFrame({
        "date": ["2024-06-03"] * 3,
        "code": ["600001", "600002", "600003"],
        "decision_at_ns": [SSE340_DEFAULT_UNLOCK_CLOCK_NS] * 3,
    })
    joined, rec = conn.build_pit_feature_frame(
        left_events=ev_df, barra_df=barra_df, sse340_df=sse_df, feature_whitelist=["sse_c001"]
    )
    assert len(joined) == 3 and rec["passed"] is True and rec["database_queries"] == 0
    assert_zero_security_codes(rec)


def test_warmup_130col_bounded_skips_future_year_shards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """回归：预热期有界物化必须在拉取前跳过 2025 分片，仅截断 2024 分片至 <= 2024-06-28。"""
    import hashlib
    import sys
    import types

    assert _shard_year_exceeds_max_date("stocks/szse-2025.parquet", "2024-06-28") is True
    assert _shard_year_exceeds_max_date("stocks/szse-2024.parquet", "2024-06-28") is False
    assert _shard_year_exceeds_max_date("stocks/szse_2025_part0.parquet", "2024-06-28") is True
    assert _shard_year_exceeds_max_date("stocks/szse-2025.parquet", "2025-09-30") is False
    assert _shard_year_exceeds_max_date("stocks/no_year_tag.parquet", "2024-06-28") is False

    # 构造 2024（含预热前后日期）与 2025 Parquet 字节
    p24 = tmp_path / "src_2024.parquet"
    p25 = tmp_path / "src_2025.parquet"
    codes = ["001001", "001002", "001003"]
    write_parquet_zstd(
        pa.table({
            "date": ["2024-06-27"] * 3 + ["2024-06-28"] * 3 + ["2024-07-01"] * 3,
            "code": codes * 3,
            "fc__grain_001_01__mkt_szse": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 9.1, 9.2, 9.3],
        }),
        p24,
    )
    write_parquet_zstd(
        pa.table({
            "date": ["2025-01-02"] * 3,
            "code": codes,
            "fc__grain_001_01__mkt_szse": [8.1, 8.2, 8.3],
        }),
        p25,
    )
    b24 = p24.read_bytes()
    b25 = p25.read_bytes()
    sha24 = hashlib.sha256(b24).hexdigest()
    sha256_25 = hashlib.sha256(b25).hexdigest()

    vid = "VAR-ACTIVITY-GRAIN-001-01"
    fake_inv = types.ModuleType("szse344_d24_inventory")
    fake_inv.metadata = lambda: {
        "candidates": [{
            "variant_id": vid,
            "family_id": "FAM-ACTIVITY-GRAIN-001",
            "scope": "stock",
            "type": "continuous",
            "column": "fc__grain_001_01",
            "aliases": {"szse": "fc__grain_001_01__mkt_szse"},
        }]
    }
    fake_inv.signed_sources = lambda inv, include_test=False, market="szse": {
        vid: {
            "owner": "wangly",
            "objects": [
                {"path": "stocks/szse-2024.parquet", "sha256": sha24},
                {"path": "stocks/szse-2025.parquet", "sha256": sha256_25},
            ],
        }
    }
    monkeypatch.setitem(sys.modules, "szse344_d24_inventory", fake_inv)

    read_paths: list[str] = []

    def _fake_reader(rec: dict) -> bytes:
        read_paths.append(rec["path"])
        if "2025" in rec["path"]:
            raise AssertionError("不得下载 2025 分片")
        return b24

    out_dir = tmp_path / "sealed_warmup"
    d130_man = _materialize_wangly_130col_bounded(
        "XSHE",
        out_dir,
        max_date=WARMUP_CUTOFF_DATE,
        selected_stock_vids=(vid,),
        byte_reader=_fake_reader,
    )
    assert read_paths == ["stocks/szse-2024.parquet"]
    assert d130_man["max_date"] == WARMUP_CUTOFF_DATE
    assert d130_man["variant_count"] == 1
    assert d130_man["slice_count"] == 1
    s0 = d130_man["slices"]["s00_stock"]
    assert s0["max_date"] == WARMUP_CUTOFF_DATE
    assert s0["rows"] == 6

    # 缓存命中时不再调用 byte_reader
    read_paths.clear()
    d130_cached = _materialize_wangly_130col_bounded(
        "XSHE",
        out_dir,
        max_date=WARMUP_CUTOFF_DATE,
        selected_stock_vids=(vid,),
        byte_reader=_fake_reader,
    )
    assert read_paths == []
    assert d130_cached["slices"] == d130_man["slices"]

    # DevSealedCatalog(max_date='2024-06-28') 经 load_wangly_130col_priors 完整读回
    cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    _, raw_v, diag = load_wangly_130col_priors(
        market="XSHE",
        days=["2024-06-27", "2024-06-28"],
        all_codes=codes,
        ind_by_day={"2024-06-27": {}, "2024-06-28": {}},
        stock_vol_daily_bp=np.full((2, 3), 150.0, dtype=np.float32),
        beta_20d_mat=np.ones((2, 3), dtype=np.float32),
        d130_manifest=d130_man,
        catalog=cat,
        return_stock_raw_variants=True,
        selected_stock_vids={vid},
        load_market_and_industry=False,
    )
    assert diag["loaded_continuous_variants"] == 1
    assert vid in raw_v and np.isfinite(raw_v[vid]).all()


def test_historical_prior_standardize_fail_closed_no_fallback_leak(tmp_path: Path) -> None:
    """P0 回归：historical_prior 严禁在目标折无历史样本时静默回退到测试折统计量。"""
    # 负向 1：目标日期全部 >= fold_boundary_date 且无独立 fit_values -> 必抛 PITContractError
    with pytest.raises(PITContractError):
        standardize_cross_section_pit(
            [100.0, 200.0, 300.0],
            dates=["2024-07-01", "2024-07-02", "2024-07-03"],
            decision_at_ns=[34_800_000_000_000] * 3,
            mode="historical_prior",
            fit_dates=["2024-06-26", "2024-06-27", "2024-06-28"],
            fold_boundary_date="2024-07-01",
        )

    # 负向 2：目标序列内早于边界的有效样本仅 1 条 (< min_valid=2) 且无独立 fit_values -> 必抛 PITContractError
    with pytest.raises(PITContractError):
        standardize_cross_section_pit(
            [10.0, 200.0, 300.0],
            dates=["2024-06-28", "2024-07-01", "2024-07-02"],
            decision_at_ns=[34_800_000_000_000] * 3,
            mode="historical_prior",
            fit_dates=["2024-06-28"],
            fold_boundary_date="2024-07-01",
            min_valid=2,
        )

    # 负向 3：显式 fit_values 但 fit_dates 越过折边界 -> 必抛 PITContractError
    with pytest.raises(PITContractError):
        standardize_cross_section_pit(
            [100.0, 200.0],
            dates=["2024-07-01", "2024-07-02"],
            decision_at_ns=[34_800_000_000_000] * 2,
            mode="historical_prior",
            fit_dates=["2024-06-28", "2024-07-01"],
            fit_values=[10.0, 20.0],
            fold_boundary_date="2024-07-01",
        )

    # 负向 4：fit_values 长度不匹配或有效值不足 min_valid -> 必抛 PITContractError
    with pytest.raises(PITContractError):
        standardize_cross_section_pit(
            [100.0, 200.0],
            dates=["2024-07-01", "2024-07-02"],
            decision_at_ns=[34_800_000_000_000] * 2,
            mode="historical_prior",
            fit_dates=["2024-06-27", "2024-06-28"],
            fit_values=[10.0],
            fold_boundary_date="2024-07-01",
        )
    with pytest.raises(PITContractError):
        standardize_cross_section_pit(
            [100.0, 200.0],
            dates=["2024-07-01", "2024-07-02"],
            decision_at_ns=[34_800_000_000_000] * 2,
            mode="historical_prior",
            fit_dates=["2024-06-27", "2024-06-28"],
            fit_values=[10.0, np.nan],
            fold_boundary_date="2024-07-01",
            min_valid=2,
        )

    # 正向 1：显式独立 fit_values 严格只用 < fold_boundary_date 统计量变换测试集，篡改测试集末行零外溢
    fit_vals = np.array([10.0, 20.0, 30.0], dtype=np.float64)
    mu_exp = float(np.mean(fit_vals))
    sd_exp = float(np.std(fit_vals))
    vals_a = np.array([100.0, 200.0, 300.0], dtype=np.float64)
    vals_b = np.array([100.0, 200.0, 9999.0], dtype=np.float64)
    out_a, rec_a = standardize_cross_section_pit(
        vals_a,
        dates=["2024-07-01", "2024-07-02", "2024-07-03"],
        decision_at_ns=[34_800_000_000_000] * 3,
        mode="historical_prior",
        fit_dates=["2024-06-26", "2024-06-27", "2024-06-28"],
        fit_values=fit_vals,
        fold_boundary_date="2024-07-01",
    )
    out_b, rec_b = standardize_cross_section_pit(
        vals_b,
        dates=["2024-07-01", "2024-07-02", "2024-07-03"],
        decision_at_ns=[34_800_000_000_000] * 3,
        mode="historical_prior",
        fit_dates=["2024-06-26", "2024-06-27", "2024-06-28"],
        fit_values=fit_vals,
        fold_boundary_date="2024-07-01",
    )
    np.testing.assert_allclose(out_a, (vals_a - mu_exp) / sd_exp, rtol=0.0, atol=1e-12)
    np.testing.assert_array_equal(out_a[:-1], out_b[:-1])
    assert rec_a["fit_source"] == "explicit_fit_values"
    assert rec_a["fit_mean"] == pytest.approx(mu_exp, abs=1e-12)
    assert rec_b["fit_std"] == pytest.approx(sd_exp, abs=1e-12)

    # 正向 2：混合边界前 (>=2) 与边界后样本，篡改边界后行不影响统计量或边界前输出
    m_a, mrec_a = standardize_cross_section_pit(
        [10.0, 20.0, 30.0, 100.0],
        dates=["2024-06-26", "2024-06-27", "2024-06-28", "2024-07-01"],
        decision_at_ns=[34_800_000_000_000] * 4,
        mode="historical_prior",
        fit_dates=["2024-06-26", "2024-06-27", "2024-06-28"],
        fold_boundary_date="2024-07-01",
    )
    m_b, mrec_b = standardize_cross_section_pit(
        [10.0, 20.0, 30.0, 99999.0],
        dates=["2024-06-26", "2024-06-27", "2024-06-28", "2024-07-01"],
        decision_at_ns=[34_800_000_000_000] * 4,
        mode="historical_prior",
        fit_dates=["2024-06-26", "2024-06-27", "2024-06-28"],
        fold_boundary_date="2024-07-01",
    )
    np.testing.assert_array_equal(m_a[:-1], m_b[:-1])
    assert mrec_a["fit_source"] == "in_series_pre_boundary_rows"
    assert mrec_a["fit_mean"] == pytest.approx(mrec_b["fit_mean"], abs=1e-12)
    assert mrec_a["fit_std"] == pytest.approx(mrec_b["fit_std"], abs=1e-12)

    # 负向 5：build_pit_feature_frame 传 fold_boundary_date 但无独立 historical_fit_values -> 必抛 PITContractError
    cal = ["2024-05-30", "2024-05-31", "2024-06-03", "2024-06-04"]
    b_dir = tmp_path / "barra_exposure"
    r_dir = tmp_path / "daily_ref" / "stock"
    write_parquet_zstd(
        pa.table({
            "date": ["2024-05-31"] * 3,
            "code": ["600001", "600002", "600003"],
            "market": ["XSHG"] * 3,
            **{c: [0.1, 0.2, 0.3] for c in BARRA_17_STYLE_COLS},
        }),
        b_dir / "2024-05.parquet",
    )
    write_parquet_zstd(
        pa.table({
            "date": ["2024-05-31"] * 3,
            "code": ["600001", "600002", "600003"],
            "market": ["XSHG"] * 3,
            "industry": ["银行", "计算机", "银行"],
            "is_suspended": [False, False, False],
        }),
        r_dir / "2024-05.parquet",
    )
    sse_p = tmp_path / "sse340_2024-06-03.parquet"
    write_parquet_zstd(
        pa.table({
            "date": ["2024-06-03"] * 3,
            "code": ["600001", "600002", "600003"],
            "bar_end_ns": [34_500_000_000_000] * 3,
            "sse_c001": [0.5, -0.5, 1.0],
        }),
        sse_p,
    )
    conn = WenjieS3SSE340Barra17Connector(trading_calendar=cal, barra_root=tmp_path)
    barra_df, _ = conn.load_barra17_and_sw_industry(target_dates=["2024-06-03"], market="XSHG")
    sse_df, _ = conn.load_sse340_day(
        day_str="2024-06-03", panel_path=sse_p, sse340_columns=["sse_c001"],
        decision_at_ns=SSE340_DEFAULT_UNLOCK_CLOCK_NS,
    )
    ev_df = pd.DataFrame({
        "date": ["2024-06-03"] * 3,
        "code": ["600001", "600002", "600003"],
        "decision_at_ns": [SSE340_DEFAULT_UNLOCK_CLOCK_NS] * 3,
    })
    with pytest.raises(PITContractError):
        conn.build_pit_feature_frame(
            left_events=ev_df, barra_df=barra_df, sse340_df=sse_df,
            feature_whitelist=["sse_c001"], fold_boundary_date="2024-06-03",
        )
    joined_ok, rec_ok = conn.build_pit_feature_frame(
        left_events=ev_df, barra_df=barra_df, sse340_df=sse_df,
        feature_whitelist=["sse_c001"], fold_boundary_date="2024-06-03",
        historical_fit_values=[1.0, 2.0, 3.0],
        historical_fit_dates=["2024-05-30", "2024-05-30", "2024-05-31"],
    )
    assert len(joined_ok) == 3 and rec_ok["assertions"]["W4_P11_6"]["fit_source"] == "explicit_fit_values"


def test_c_runtime_pre_import_env_pyarrow_cap_and_safe_mp_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 CLI 导入前线程封顶、PyArrow 限核、16 核预算校验及禁用 fork 上下文。"""
    import ast
    import os
    from research.t0_eval_fixture import track_c_xshe as tc_mod
    from research.t0_eval_fixture import wave4_sell_regime_factors as w4_mod

    cli_path = Path(__file__).resolve().parents[3] / "scripts" / "run_wave4_track2_factors.py"
    tree = ast.parse(cli_path.read_text(encoding="utf-8"))
    env_dict_line = None
    env_loop_line = None
    first_heavy_import_line = None
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "_PRE_IMPORT_THREAD_ENV":
            env_dict_line = node.lineno
            vals = ast.literal_eval(node.value)
            assert vals["OMP_WAIT_POLICY"] == "PASSIVE"
            assert vals["GOMP_SPINCOUNT"] == "0"
            assert vals["OPENBLAS_NUM_THREADS"] == "1"
            assert vals["MKL_NUM_THREADS"] == "1"
            assert vals["NUMEXPR_NUM_THREADS"] == "1"
            assert vals["VECLIB_MAXIMUM_THREADS"] == "1"
        elif isinstance(node, ast.For) and env_loop_line is None:
            env_loop_line = node.lineno
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and first_heavy_import_line is None:
            mod_names = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
            )
            if any(m.startswith(("numpy", "pyarrow", "scipy", "research.")) for m in mod_names):
                first_heavy_import_line = node.lineno
    assert env_dict_line is not None and env_loop_line is not None and first_heavy_import_line is not None
    assert env_dict_line < env_loop_line < first_heavy_import_line

    cfg = w4_mod.configure_w4_runtime_threads(workers=4, threads_per_worker=1, pyarrow_io_threads=1)
    assert pa.cpu_count() == 1
    assert pa.io_thread_count() == 1
    assert cfg["pyarrow_cpu_count"] == 1
    assert cfg["pyarrow_io_thread_count"] == 1
    assert os.environ["OMP_WAIT_POLICY"] == "PASSIVE"
    assert os.environ["GOMP_SPINCOUNT"] == "0"
    assert os.environ["OPENBLAS_NUM_THREADS"] == "1"
    assert os.environ["MKL_NUM_THREADS"] == "1"
    assert os.environ["NUMEXPR_NUM_THREADS"] == "1"
    assert os.environ["VECLIB_MAXIMUM_THREADS"] == "1"

    for bad_w, bad_t in ((5, 4), (17, 1), (0, 1), (True, 1)):
        with pytest.raises(ValueError):
            w4_mod.validate_w4_core_budget(bad_w, bad_t)

    ctx = w4_mod.get_safe_mp_context()
    assert ctx.get_start_method() in ("forkserver", "spawn")
    assert tc_mod._get_safe_mp_context().get_start_method() in ("forkserver", "spawn")

    preload_calls: list[list[str]] = []

    class _FakeForkserverCtx:
        def get_start_method(self) -> str:
            return "forkserver"

        def set_forkserver_preload(self, modnames: list[str]) -> None:
            preload_calls.append(list(modnames))

    monkeypatch.setattr(w4_mod.mp, "get_context", lambda m: _FakeForkserverCtx() if m == "forkserver" else None)
    fake_ctx = w4_mod.get_safe_mp_context(platform_name="linux", available_methods=("fork", "forkserver", "spawn"))
    assert fake_ctx.get_start_method() == "forkserver"
    assert preload_calls == [[]]


def test_w4_minute_sidecar_export_workers_equivalence_and_shm_cleanup(tmp_path: Path) -> None:
    """验证 workers=1 与 workers=2 导出逐字节一致，且结束后 _G_W4_EXP 为空、零 SharedMemory 残留。"""
    import hashlib
    from multiprocessing import shared_memory
    from research.t0_eval_fixture import wave4_sell_regime_factors as w4_mod

    n_days, n_sub = 4, 12
    days = [f"2024-06-0{3 + i}" for i in range(n_days)]
    day_inputs = [_make_w4_synthetic_day(n_sub=n_sub, seed=800 + i) for i in range(n_days)]
    all_codes = tuple(day_inputs[0]["codes"])
    c_sub = np.arange(n_sub, dtype=np.int32)
    extra_arrays = {
        "open": np.stack([d["open_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "close": np.stack([d["close_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "low": np.stack([d["low_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "high": np.stack([d["high_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "vol": np.stack([d["vol_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "amt": np.stack([d["amt_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "l1_open": np.stack([d["l1_open"] for d in day_inputs], axis=0),
        "l1_prev_close": np.stack([d["l1_prev_close"] for d in day_inputs], axis=0),
        "l1_limit_up": np.stack([d["l1_limit_up"] for d in day_inputs], axis=0),
        "l1_limit_down": np.stack([d["l1_limit_down"] for d in day_inputs], axis=0),
        "lag_amount": np.stack([d["lag_amount"] for d in day_inputs], axis=0),
        "ind_code_idx": np.stack([d["ind_codes"] for d in day_inputs], axis=0),
        "pool_idx": np.stack([d["pool_idx"] for d in day_inputs], axis=0),
        "tail_beta_asym": np.stack([d["tail_beta_asym"] for d in day_inputs], axis=0),
        "fut_ret_1m_bp": np.stack([d["fut_ret_1m_bp"] for d in day_inputs], axis=0),
    }
    exp_tasks = [
        (i, days[i], c_sub, day_inputs[i]["concept_peer_idx"], day_inputs[i]["concept_peer_weights"])
        for i in range(n_days)
    ]

    for bad_w in (0, 15, True):
        with pytest.raises(ValueError):
            w4_mod.export_w4_minute_sidecar_days(
                all_codes=all_codes,
                exp_tasks=exp_tasks,
                stage_dir=tmp_path / "bad_st",
                final_mf_dir=tmp_path / "bad_out",
                extra_arrays=extra_arrays,
                export_workers=bad_w,
            )

    names_1: list[str] = []
    names_2: list[str] = []
    out_1 = tmp_path / "w1"
    out_2 = tmp_path / "w2"
    diags_1 = w4_mod.export_w4_minute_sidecar_days(
        all_codes=all_codes,
        exp_tasks=exp_tasks,
        stage_dir=tmp_path / "st1",
        final_mf_dir=out_1,
        extra_arrays=extra_arrays,
        export_workers=1,
        created_shm_names_out=names_1,
    )
    assert w4_mod._G_W4_EXP == {}

    diags_2 = w4_mod.export_w4_minute_sidecar_days(
        all_codes=all_codes,
        exp_tasks=exp_tasks,
        stage_dir=tmp_path / "st2",
        final_mf_dir=out_2,
        extra_arrays=extra_arrays,
        export_workers=2,
        created_shm_names_out=names_2,
    )
    assert w4_mod._G_W4_EXP == {}
    assert len(diags_1) == n_days and len(diags_2) == n_days

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    for d_str in days:
        p1 = out_1 / f"{d_str}.parquet"
        p2 = out_2 / f"{d_str}.parquet"
        b1, b2 = p1.read_bytes(), p2.read_bytes()
        assert hashlib.sha256(b1).hexdigest() == hashlib.sha256(b2).hexdigest()
        df1 = cat.read_parquet(p1).to_pandas()
        df2 = cat.read_parquet(p2).to_pandas()
        pd.testing.assert_frame_equal(df1, df2, check_exact=True)

    assert len(names_1) == len(extra_arrays) and len(names_2) == len(extra_arrays)
    for nm in names_1 + names_2:
        with pytest.raises(FileNotFoundError):
            s = shared_memory.SharedMemory(name=nm, create=False)
            s.close()


def test_pair_residual_section_cache_exact_equivalence_and_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证截面 QR/rankdata 缓存与独立未缓存计算误差 < 1e-12 且显著减少重复调用。"""
    import math
    from scipy.stats import rankdata as sp_rankdata
    from research.t0_eval_fixture.factor_factory import _build_orthogonal_basis, _daily_hac_stats_ex_ante, _orthogonalize_section
    from research.t0_eval_fixture.wave3_factor_factory import benjamini_hochberg_fdr
    from research.t0_eval_fixture import wave4_sell_regime_factors as w4_mod

    days = _warmup_bdays(24)
    rng = np.random.default_rng(2026)
    n_s = 40
    dates_arr = np.repeat(days, n_s)
    n = len(dates_arr)
    slots_arr = np.array([f"grid_{i % 2:02d}" for i in range(n)], dtype=object)
    dec_ns = np.full(n, int(CLOCK_NS[20]), dtype=np.int64)
    strata = np.array(["10pct_main" if i % 2 == 0 else "20pct_chinext" for i in range(n)], dtype=object)
    base_mat = rng.normal(0.0, 1.0, size=(n, 4))

    s0 = rng.normal(0.0, 1.0, size=n)
    s1 = 0.80 * s0 + 0.60 * rng.normal(0.0, 1.0, size=n)
    s2 = 0.78 * s0 + 0.62 * rng.normal(0.0, 1.0, size=n)
    s3 = 0.76 * s0 + 0.65 * rng.normal(0.0, 1.0, size=n)
    s1[::17] = np.nan
    s2[::23] = np.nan

    e_mid = np.full(n, 20.0)
    buy_y: dict[str, np.ndarray] = {}
    sell_y: dict[str, np.ndarray] = {}
    for h in WAVE3_EVAL_HORIZONS:
        ret = 12.0 * s0 + 5.0 * s1 - 3.0 * s2 + rng.normal(0.0, 8.0, size=n)
        ret = np.where(np.isfinite(ret), ret, 0.0)
        out_m = e_mid * (1.0 + ret * 1e-4)
        buy_y[h] = compute_clean_label(dates=dates_arr, entry_bid1=e_mid - 0.01, entry_ask1=e_mid + 0.01, exit_bid1=out_m - 0.01, exit_ask1=out_m + 0.01, side="buy", slot_keys=slots_arr).residual_bp
        sell_y[h] = compute_clean_label(dates=dates_arr, entry_bid1=e_mid - 0.01, entry_ask1=e_mid + 0.01, exit_bid1=out_m - 0.01, exit_ask1=out_m + 0.01, side="sell", slot_keys=slots_arr).residual_bp
    dm = (s0 + rng.normal(0.0, 0.6, size=n)) > 1.5
    dp = (-s0 + rng.normal(0.0, 0.6, size=n)) > 1.5
    cands = {"s0": s0, "s1": s1, "s2": s2, "s3": s3}

    # 统计缓存路径下 _build_orthogonal_basis 与 rankdata 调用次数
    counts_cached = {"qr": 0, "rank": 0}
    orig_qr = w4_mod._build_orthogonal_basis
    orig_rank = w4_mod.rankdata

    def _spy_qr(*a, **kw):
        counts_cached["qr"] += 1
        return orig_qr(*a, **kw)

    def _spy_rank(*a, **kw):
        counts_cached["rank"] += 1
        return orig_rank(*a, **kw)

    monkeypatch.setattr(w4_mod, "_build_orthogonal_basis", _spy_qr)
    monkeypatch.setattr(w4_mod, "rankdata", _spy_rank)

    led = screen_wave4_warmup_asymmetric_stratified(
        market="XSHE", dates=dates_arr, slot_keys=slots_arr, decision_at_ns=dec_ns,
        board_strata_labels=strata, candidate_factors=cands,
        buy_residual_bp_by_horizon=buy_y, sell_residual_bp_by_horizon=sell_y,
        d_minus_limit_up_15m=dm, d_plus_limit_down_15m=dp,
        arrival_half_spread_bp=np.full(n, 5.0),
        base_factors=base_mat,
    )
    assert len(led["correlated_pair_metadata"]) >= 2

    # 独立未缓存参考实现逐对复算并断言误差 < 1e-12
    checked_days = sorted(set(dates_arr.tolist()))
    day_to_i = {d: i for i, d in enumerate(checked_days)}
    n_days = len(checked_days)
    d_code = np.array([day_to_i[d] for d in dates_arr.tolist()], dtype=np.int32)
    uniq_slots, s_inv = np.unique(slots_arr, return_inverse=True)
    n_slots = max(1, len(uniq_slots))
    sec_key = d_code.astype(np.int64) * n_slots + s_inv.astype(np.int64)
    order = np.argsort(sec_key, kind="stable")
    sk_s = sec_key[order]
    ch = np.flatnonzero(sk_s[1:] != sk_s[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    sections = [(int(sk_s[st] // n_slots), order[st:sp]) for st, sp in zip(np.r_[0, ch].tolist(), np.r_[ch, n].tolist())]

    def _ref_pair(c_arr: np.ndarray, n_arr: np.ndarray, y_arr: np.ndarray) -> dict[str, float]:
        day_ic = np.zeros(n_days, dtype=np.float64)
        day_cnt = np.zeros(n_days, dtype=np.int64)
        betas: list[float] = []
        for d_idx, idx in sections:
            if len(idx) < 10:
                continue
            cs, ns = c_arr[idx], n_arr[idx]
            ok = np.isfinite(cs) & np.isfinite(ns)
            nv = int(ok.sum())
            if nv < 10:
                continue
            fc, fn = cs[ok], ns[ok]
            xc = fc - float(np.mean(fc))
            xn = fn - float(np.mean(fn))
            den = float(np.dot(xn, xn))
            if den <= 1e-12:
                continue
            beta = float(np.dot(xc, xn) / den)
            xr = xc - beta * xn
            if float(np.std(xr)) <= 1e-12:
                continue
            betas.append(beta)
            q_b = orig_qr(base_mat[idx][ok], nv)
            xo = _orthogonalize_section(xr, None, basis_q=q_b)
            rx = sp_rankdata(xo, method="average")
            ry = sp_rankdata(y_arr[idx][ok], method="average")
            if float(np.std(rx)) <= 1e-12 or float(np.std(ry)) <= 1e-12:
                continue
            ric = float(np.corrcoef(rx, ry)[0, 1])
            if math.isfinite(ric):
                day_ic[d_idx] += ric
                day_cnt[d_idx] += 1
        act = day_cnt > 0
        _, t_v, p_v = _daily_hac_stats_ex_ante(day_ic[act] / day_cnt[act], lag=5)
        return {"beta": float(np.mean(betas)), "t": float(t_v), "p": float(p_v)}

    pair_counts_uncached = {"qr": 0, "rank": 0}
    monkeypatch.setattr(w4_mod, "_build_orthogonal_basis", lambda *a, **kw: (pair_counts_uncached.__setitem__("qr", pair_counts_uncached["qr"] + 1) or orig_qr(*a, **kw)))
    monkeypatch.setattr(w4_mod, "rankdata", lambda *a, **kw: (pair_counts_uncached.__setitem__("rank", pair_counts_uncached["rank"] + 1) or orig_rank(*a, **kw)))

    ref_p_buy: list[float] = []
    ref_p_sell: list[float] = []
    for rec in led["correlated_pair_metadata"]:
        cn, nn = rec["candidate_factor"], rec["nearest_retained_factor"]
        rb_ref = _ref_pair(cands[cn], cands[nn], buy_y["15m"])
        rs_ref = _ref_pair(cands[cn], cands[nn], sell_y["15m"])
        rb_unc = w4_mod._eval_pair_residual(cands[cn], cands[nn], None, None, sections, n_days, buy_y["15m"], base_mat)
        rs_unc = w4_mod._eval_pair_residual(cands[cn], cands[nn], None, None, sections, n_days, sell_y["15m"], base_mat)
        assert abs(rec["ols_beta_mean_buy"] - round(rb_ref["beta"], 4)) < 1e-12
        assert abs(rec["t_resid_buy"] - round(rb_ref["t"], 4)) < 1e-12
        assert abs(rec["t_resid_sell"] - round(rs_ref["t"], 4)) < 1e-12
        assert abs(rec["p_resid_buy"] - rb_ref["p"]) < 1e-12
        assert abs(rec["p_resid_sell"] - rs_ref["p"]) < 1e-12
        assert abs(rec["p_resid_buy"] - rb_unc["resid_p"]) < 1e-12
        assert abs(rec["p_resid_sell"] - rs_unc["resid_p"]) < 1e-12
        ref_p_buy.append(rb_ref["p"])
        ref_p_sell.append(rs_ref["p"])

    ref_qb = benjamini_hochberg_fdr(ref_p_buy)
    ref_qs = benjamini_hochberg_fdr(ref_p_sell)
    for rec, qb_v, qs_v in zip(led["correlated_pair_metadata"], ref_qb.tolist(), ref_qs.tolist()):
        assert abs(rec["q_resid_buy"] - round(float(qb_v), 8)) < 1e-12
        assert abs(rec["q_resid_sell"] - round(float(qs_v), 8)) < 1e-12

    # 独立统计缓存版 vs 未缓存版对配对循环本身的调用次数：缓存必须严格更少
    monkeypatch.setattr(w4_mod, "_build_orthogonal_basis", orig_qr)
    monkeypatch.setattr(w4_mod, "rankdata", orig_rank)
    cached_pair_cnt = {"qr": 0, "rank": 0}
    monkeypatch.setattr(w4_mod, "_build_orthogonal_basis", lambda *a, **kw: (cached_pair_cnt.__setitem__("qr", cached_pair_cnt["qr"] + 1) or orig_qr(*a, **kw)))
    monkeypatch.setattr(w4_mod, "rankdata", lambda *a, **kw: (cached_pair_cnt.__setitem__("rank", cached_pair_cnt["rank"] + 1) or orig_rank(*a, **kw)))
    q_c: dict = {}
    yb_c: dict = {}
    ys_c: dict = {}
    for rec in led["correlated_pair_metadata"]:
        cn, nn = rec["candidate_factor"], rec["nearest_retained_factor"]
        rx_c: dict = {}
        w4_mod._eval_pair_residual(cands[cn], cands[nn], None, None, sections, n_days, buy_y["15m"], base_mat, sec_q_cache=q_c, sec_yr_cache=yb_c, sec_rx_cache=rx_c)
        w4_mod._eval_pair_residual(cands[cn], cands[nn], None, None, sections, n_days, sell_y["15m"], base_mat, sec_q_cache=q_c, sec_yr_cache=ys_c, sec_rx_cache=rx_c)
    assert cached_pair_cnt["qr"] < pair_counts_uncached["qr"]
    assert cached_pair_cnt["rank"] < pair_counts_uncached["rank"]
    assert counts_cached["qr"] > 0 and counts_cached["rank"] > 0


def test_memory_ceiling_gate_cgroup_priority_fallback_and_pilot_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 cgroup memory.peak 优先级、VmHWM 回退、超限 fail-closed 及 pilot_gate passed 布尔合取。"""
    import types
    from research.t0_eval_fixture import wave4_sell_regime_factors as w4_mod

    cg_root = tmp_path / "cgroup"
    scope_dir = cg_root / "test.scope"
    scope_dir.mkdir(parents=True)
    proc_cg = tmp_path / "proc_cgroup"
    proc_cg.write_text("0::/test.scope\n", encoding="utf-8")
    (scope_dir / "memory.peak").write_text(str(2 * 1024 ** 3) + "\n", encoding="utf-8")

    # cgroup memory.peak 优先于 VmHWM
    obs_cg, src_cg = w4_mod._read_observed_peak_memory_gib(
        vm_hwm_mb=512.0, proc_cgroup_path=proc_cg, cgroup_root=cg_root
    )
    assert src_cg == "cgroup_memory_peak"
    assert obs_cg == pytest.approx(2.0, abs=1e-6)

    # 缺失 memory.peak 时回退 VmHWM
    (scope_dir / "memory.peak").unlink()
    obs_fb, src_fb = w4_mod._read_observed_peak_memory_gib(
        vm_hwm_mb=1536.0, proc_cgroup_path=proc_cg, cgroup_root=cg_root
    )
    assert src_fb == "proc_vm_hwm"
    assert obs_fb == pytest.approx(1.5, abs=1e-6)

    g_ok = w4_mod.evaluate_w4_memory_gate(
        mode="pilot_gate", n_days=16, full_days=425, memory_ceiling_gib=65.0, observed_peak_gib=1.5
    )
    assert g_ok["projected_full_memory_gib"] == pytest.approx(39.84375, abs=1e-5)
    assert g_ok["memory_gate_passed"] is True

    g_fail = w4_mod.evaluate_w4_memory_gate(
        mode="pilot_gate", n_days=16, full_days=425, memory_ceiling_gib=65.0, observed_peak_gib=3.0
    )
    assert g_fail["projected_full_memory_gib"] == pytest.approx(79.6875, abs=1e-5)
    assert g_fail["memory_gate_passed"] is False

    g_unavail = w4_mod.evaluate_w4_memory_gate(
        mode="pilot_gate", n_days=16, full_days=425, memory_ceiling_gib=65.0, observed_peak_gib=None, use_live_probe=False
    )
    assert g_unavail["memory_gate_passed"] is False

    # 端到端断言 memory_gate_passed == False 会把 pilot_gate summary["passed"] 拉为 False
    fake_days = tuple(f"2024-06-{i + 1:02d}" for i in range(16))
    fake_state = {
        "all_codes": ("001001",),
        "day_active_codes": [np.array([0], dtype=np.int32) for _ in fake_days],
        "daily_w4": {c: np.zeros((len(fake_days), 1), dtype=np.float32) for c in W4_DAILY_FEATURE_COLUMNS},
        "core_shms": {},
        "open_1m": np.ones((len(fake_days), 1, 240), dtype=np.float32),
        "close_1m": np.ones((len(fake_days), 1, 240), dtype=np.float32),
        "low_1m": np.ones((len(fake_days), 1, 240), dtype=np.float32),
        "high_1m": np.ones((len(fake_days), 1, 240), dtype=np.float32),
        "vol_1m": np.ones((len(fake_days), 1, 240), dtype=np.float32),
        "amt_1m": np.ones((len(fake_days), 1, 240), dtype=np.float32),
        "l1_open": np.ones((len(fake_days), 1), dtype=np.float64),
        "l1_prev_close": np.ones((len(fake_days), 1), dtype=np.float64),
        "l1_limit_up": np.full((len(fake_days), 1), 1.1, dtype=np.float64),
        "l1_limit_down": np.full((len(fake_days), 1), 0.9, dtype=np.float64),
        "lag_amount": np.full((len(fake_days), 1), 1e7, dtype=np.float64),
        "ind_code_idx": np.zeros((len(fake_days), 1), dtype=np.int32),
        "pool_idx": np.zeros((len(fake_days), 1), dtype=np.int32),
        "tail_beta_asym": np.zeros((len(fake_days), 1), dtype=np.float32),
        "fut_ret_1m": np.zeros((len(fake_days), 3, 240), dtype=np.float64),
        "resid_ret_h": np.zeros((len(fake_days), 1), dtype=np.float32),
        "valid_trade_h": np.ones((len(fake_days), 1), dtype=bool),
        "dev_hi": list(range(len(fake_days))),
        "d130_diag": {"stub": True},
    }
    monkeypatch.setattr(w4_mod, "assert_frozen_identities", lambda *a, **kw: {"stub": "ok"})
    monkeypatch.setattr(w4_mod, "scan_ast_raw_parquet_violations", lambda *a, **kw: [])
    monkeypatch.setattr(w4_mod, "_open_native_collection", lambda *a, **kw: types.SimpleNamespace(dates=fake_days))
    monkeypatch.setattr(w4_mod, "calendar", lambda d: tuple(d))
    monkeypatch.setattr(w4_mod, "_select_pilot_gate_days", lambda d: tuple(d))
    monkeypatch.setattr(w4_mod, "_prepare_w4_market_state", lambda *a, **kw: fake_state)
    monkeypatch.setattr(w4_mod, "compute_causal_concept_peer_weights_day", lambda *a, **kw: (np.full((1, 1), -1, dtype=np.int32), np.zeros((1, 1), dtype=np.float32)))
    monkeypatch.setattr(w4_mod, "export_w4_minute_sidecar_days", lambda **kw: [
        {
            "date": d_str, "rows": 18, "bytes": 100, "sha256": "0" * 64,
            "lunch_non_null_count": 0, "relative_path": f"minute_features_w4_xshe/{d_str}.parquet",
            "col_stats": {c: {"non_null": 18} for c in W4_MINUTE_ALL_FEATURE_COLUMNS},
        }
        for d_str in fake_days
    ])
    monkeypatch.setattr(w4_mod, "_verify_exported_w4_sidecar_dir", lambda *a, **kw: {
        "schema_and_types_matched": True,
        "grid18_cutoffs_verified": True,
        "lunch_isolation_verified": True,
        "primary_key_unique_verified": True,
    })

    req = {"book_json_path": str(tmp_path / "book.json"), "enforce_frozen_book_sha": False, "speed_gate_ceiling_seconds": 1e6, "memory_ceiling_gib": 65.0}
    state_ok = dict(fake_state)
    state_ok["core_shms"] = {}
    monkeypatch.setattr(w4_mod, "_prepare_w4_market_state", lambda *a, **kw: state_ok)
    monkeypatch.setattr(w4_mod, "evaluate_w4_memory_gate", lambda **kw: g_ok)
    s_ok = w4_mod.export_wave4_pure_causal_sidecar_market(
        market="XSHE", request=req, out_dir=tmp_path / "exp_ok", mode="pilot_gate", scratch_root=tmp_path / "sc_ok", export_workers=1
    )
    assert s_ok["passed"] is True
    assert s_ok["runtime_profile"]["memory_gate_passed"] is True
    assert "open_1m" not in state_ok

    state_fail = dict(fake_state)
    state_fail["core_shms"] = {}
    monkeypatch.setattr(w4_mod, "_prepare_w4_market_state", lambda *a, **kw: state_fail)
    monkeypatch.setattr(w4_mod, "evaluate_w4_memory_gate", lambda **kw: g_fail)
    s_fail = w4_mod.export_wave4_pure_causal_sidecar_market(
        market="XSHE", request=req, out_dir=tmp_path / "exp_fail", mode="pilot_gate", scratch_root=tmp_path / "sc_fail", export_workers=1
    )
    assert s_fail["passed"] is False
    assert s_fail["runtime_profile"]["memory_gate_passed"] is False
    assert s_fail["runtime_profile"]["projected_full_memory_gib"] == pytest.approx(79.6875, abs=1e-5)
    assert "open_1m" not in state_fail


def test_cont236_indices_exclude_lunch_and_closing_auction_and_roundtrip_sorted_bss_zstd9(tmp_path: Path) -> None:
    """验证 cont236 严格包含 236 根连续竞价 bar（剔除午休与收盘竞价）、无损 BSS+zstd9 回读及 (code, minute_idx) 排序。"""
    import hashlib
    import pyarrow.parquet as pq
    from research.t0_eval_fixture import wave4_sell_regime_factors as w4_mod

    assert w4_mod.CONT_AUCTION_236_INDICES == tuple(range(236))
    assert len(w4_mod.CONT_AUCTION_236_LABELS) == 236
    assert w4_mod.CONT_AUCTION_236_LABELS[0] == "09:31"
    assert w4_mod.CONT_AUCTION_236_LABELS[119] == "11:30"
    assert w4_mod.CONT_AUCTION_236_LABELS[120] == "13:01"
    assert w4_mod.CONT_AUCTION_236_LABELS[235] == "14:56"
    for lbl in w4_mod.CONT_AUCTION_236_LABELS:
        hh, mm = (int(x) for x in lbl.split(":"))
        mins = hh * 60 + mm
        assert not (690 < mins <= 780), f"午休 bar 泄漏: {lbl}"
        assert mins < 897, f"收盘竞价 bar 泄漏: {lbl}"

    assert w4_mod.resolve_w4_cutoffs("grid18") == ("grid18", GRID_18_INDICES)
    assert w4_mod.resolve_w4_cutoffs("CONT236") == ("cont236", w4_mod.CONT_AUCTION_236_INDICES)
    with pytest.raises(ValueError):
        w4_mod.resolve_w4_cutoffs("bad_mode")

    # 污染收盘竞价 236..239 不得影响 0..235 输出
    inp = _make_w4_synthetic_day(n_sub=10, seed=2026)
    inp_poison = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp.items()}
    inp_poison["close_1m"][:, 236:] *= 10.0
    inp_poison["high_1m"][:, 236:] *= 10.0
    inp_poison["low_1m"][:, 236:] *= 0.1
    inp_poison["vol_1m"][:, 236:] *= 100.0
    inp_poison["amt_1m"][:, 236:] *= 100.0
    inp_poison["fut_ret_1m_bp"][:, 236:] = 999.0

    tbl_base, diag_base = compute_day_w4_minute_features_arrays(
        **inp, output_minute_indices=w4_mod.CONT_AUCTION_236_INDICES
    )
    tbl_poison, _ = compute_day_w4_minute_features_arrays(
        **inp_poison, output_minute_indices=w4_mod.CONT_AUCTION_236_INDICES
    )
    assert diag_base["cutoffs"] == 236
    assert diag_base["rows"] == 10 * 236
    assert diag_base["lunch_non_null_count"] == 0
    for col in W4_MINUTE_ALL_FEATURE_COLUMNS:
        np.testing.assert_array_equal(tbl_base[col].to_numpy(), tbl_poison[col].to_numpy())

    # 拒绝乱序或重复 minute_idx
    with pytest.raises(ValueError, match="严格升序"):
        compute_day_w4_minute_features_arrays(**inp, output_minute_indices=(1, 0))

    # BSS + Zstd-9 写出并校验 Parquet 编码元数据及无损 float32 往返
    d_str = "2024-06-03"
    ok_dir = tmp_path / "ok_cont236"
    mf_path = ok_dir / "minute_features_w4_xshe" / f"{d_str}.parquet"
    write_parquet_bss_zstd(tbl_base, mf_path, compression_level=9)

    rg0 = pq.read_metadata(mf_path).row_group(0)
    names = tbl_base.schema.names
    for col in W4_MINUTE_ALL_FEATURE_COLUMNS:
        col_meta = rg0.column(names.index(col))
        assert col_meta.compression == "ZSTD"
        assert "BYTE_STREAM_SPLIT" in tuple(str(e) for e in col_meta.encodings)

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    readback = cat.read_parquet(mf_path, partition_date=d_str, date_col="date")
    for col in W4_MINUTE_ALL_FEATURE_COLUMNS:
        np.testing.assert_array_equal(
            readback[col].to_numpy().view(np.uint32),
            tbl_base[col].to_numpy().view(np.uint32),
        )
    rb_codes = np.asarray(readback["code"].to_pylist(), dtype=object)
    rb_mins = readback["minute_idx"].to_numpy()
    assert np.all((rb_codes[1:] > rb_codes[:-1]) | ((rb_codes[1:] == rb_codes[:-1]) & (rb_mins[1:] > rb_mins[:-1])))

    dp_tbl, _ = build_w4_daily_priors_table(
        days=[d_str],
        all_codes=inp["codes"],
        day_active_code_indices=[np.arange(10, dtype=np.int32)],
        feature_matrices={c: np.zeros((1, 10), dtype=np.float32) for c in W4_DAILY_FEATURE_COLUMNS},
    )
    write_parquet_zstd(dp_tbl, ok_dir / "daily_priors_w4_xshe.parquet")
    ver = _verify_exported_w4_sidecar_dir(ok_dir, "XSHE", [d_str], [d_str], cutoffs="cont236")
    assert ver["cont236_cutoffs_verified"] is True
    assert ver["bars_per_stock_day"] == 236
    assert ver["lunch_bar_count"] == 0
    assert ver["closing_auction_bar_count"] == 0
    assert ver["sort_order_verified"] is True

    # 负向 1：注入收盘竞价 minute_idx=236 必须 fail-closed
    bad_auc = tmp_path / "bad_auc"
    write_parquet_zstd(dp_tbl, bad_auc / "daily_priors_w4_xshe.parquet")
    extra_row = pa.table({
        "date": pa.array([d_str], type=pa.string()),
        "code": pa.array([inp["codes"][-1]], type=pa.string()),
        "minute_idx": pa.array([236], type=pa.uint8()),
        "bar_end_ns": pa.array([int(CLOCK_NS[236])], type=pa.int64()),
        "fut_avail_ns": pa.array([int(CLOCK_NS[236] + FUTURES_1M_DELIVERY_LAG_NS)], type=pa.int64()),
        **{c: pa.array([np.float32(0.0)], type=pa.float32()) for c in W4_MINUTE_ALL_FEATURE_COLUMNS},
    })
    write_parquet_bss_zstd(
        pa.concat_tables([tbl_base, extra_row]),
        bad_auc / "minute_features_w4_xshe" / f"{d_str}.parquet",
    )
    with pytest.raises(RuntimeError):
        _verify_exported_w4_sidecar_dir(bad_auc, "XSHE", [d_str], [d_str], cutoffs="cont236")

    # 负向 2：打乱 (code, minute_idx) 排序必须 fail-closed
    bad_sort = tmp_path / "bad_sort"
    write_parquet_zstd(dp_tbl, bad_sort / "daily_priors_w4_xshe.parquet")
    rev_tbl = tbl_base.take(pa.array(np.arange(len(tbl_base) - 1, -1, -1)))
    write_parquet_bss_zstd(rev_tbl, bad_sort / "minute_features_w4_xshe" / f"{d_str}.parquet")
    with pytest.raises(RuntimeError, match="升序"):
        _verify_exported_w4_sidecar_dir(bad_sort, "XSHE", [d_str], [d_str], cutoffs="cont236")

    # workers=1 vs workers=2 在 cont236 下逐字节一致且零 SHM 残留
    day_inputs = [_make_w4_synthetic_day(n_sub=8, seed=900 + i) for i in range(2)]
    all_codes = tuple(day_inputs[0]["codes"])
    c_sub = np.arange(8, dtype=np.int32)
    extra_arrays = {
        "open": np.stack([d["open_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "close": np.stack([d["close_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "low": np.stack([d["low_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "high": np.stack([d["high_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "vol": np.stack([d["vol_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "amt": np.stack([d["amt_1m"].astype(np.float32) for d in day_inputs], axis=0),
        "l1_open": np.stack([d["l1_open"] for d in day_inputs], axis=0),
        "l1_prev_close": np.stack([d["l1_prev_close"] for d in day_inputs], axis=0),
        "l1_limit_up": np.stack([d["l1_limit_up"] for d in day_inputs], axis=0),
        "l1_limit_down": np.stack([d["l1_limit_down"] for d in day_inputs], axis=0),
        "lag_amount": np.stack([d["lag_amount"] for d in day_inputs], axis=0),
        "ind_code_idx": np.stack([d["ind_codes"] for d in day_inputs], axis=0),
        "pool_idx": np.stack([d["pool_idx"] for d in day_inputs], axis=0),
        "tail_beta_asym": np.stack([d["tail_beta_asym"] for d in day_inputs], axis=0),
        "fut_ret_1m_bp": np.stack([d["fut_ret_1m_bp"] for d in day_inputs], axis=0),
    }
    exp_tasks = [
        (i, f"2024-06-0{3 + i}", c_sub, day_inputs[i]["concept_peer_idx"], day_inputs[i]["concept_peer_weights"])
        for i in range(2)
    ]
    w4_mod.export_w4_minute_sidecar_days(
        all_codes=all_codes, exp_tasks=exp_tasks, stage_dir=tmp_path / "cs1", final_mf_dir=tmp_path / "co1",
        extra_arrays=extra_arrays, export_workers=1, output_minute_indices=w4_mod.CONT_AUCTION_236_INDICES,
    )
    w4_mod.export_w4_minute_sidecar_days(
        all_codes=all_codes, exp_tasks=exp_tasks, stage_dir=tmp_path / "cs2", final_mf_dir=tmp_path / "co2",
        extra_arrays=extra_arrays, export_workers=2, output_minute_indices=w4_mod.CONT_AUCTION_236_INDICES,
    )
    for i in range(2):
        fn = f"2024-06-0{3 + i}.parquet"
        assert hashlib.sha256((tmp_path / "co1" / fn).read_bytes()).hexdigest() == hashlib.sha256(
            (tmp_path / "co2" / fn).read_bytes()
        ).hexdigest()

    man = build_wave4_column_unlock_manifest(git_revision="testsha", cutoffs="cont236")
    assert man["minute_sidecar_grid"]["persisted_cutoffs"] == "CONT_AUCTION_236_INDICES"
    assert man["minute_sidecar_grid"]["persisted_cutoff_count"] == 236
    assert man["minute_sidecar_grid"]["persisted_cutoffs_mode"] == "cont236"
    assert man["columns"]["w4_s1_price_vol_elasticity_5m"]["granularity"] == "minute_cont236_from_240m"
    assert_zero_security_codes(man)


def test_evaluate_w4_memory_gate_two_point_empirical_slope() -> None:
    """验证两点实测斜率外推及与单点外推的向后兼容。"""
    from research.t0_eval_fixture import wave4_sell_regime_factors as w4_mod

    g_pass = w4_mod.evaluate_w4_memory_gate(
        mode="pilot_gate",
        n_days=32,
        full_days=425,
        memory_ceiling_gib=65.0,
        observed_peak_gib=4.6,
        second_observed_peak_gib=3.8,
        second_n_days=16,
    )
    # slope = 0.8 / 16 = 0.05 GiB/day => 4.6 + 0.05 * (425 - 32) = 24.25 GiB
    assert g_pass["extrapolation_method"] == "two_point_empirical_slope"
    assert g_pass["marginal_gib_per_day"] == pytest.approx(0.05, abs=1e-6)
    assert g_pass["projected_full_memory_gib"] == pytest.approx(24.25, abs=1e-5)
    assert g_pass["memory_gate_passed"] is True

    g_fail = w4_mod.evaluate_w4_memory_gate(
        mode="pilot_gate",
        n_days=32,
        full_days=425,
        memory_ceiling_gib=65.0,
        observed_peak_gib=8.0,
        second_observed_peak_gib=4.0,
        second_n_days=16,
    )
    # slope = 0.25 GiB/day => 8.0 + 0.25 * 393 = 106.25 GiB
    assert g_fail["projected_full_memory_gib"] == pytest.approx(106.25, abs=1e-5)
    assert g_fail["memory_gate_passed"] is False

    g_single = w4_mod.evaluate_w4_memory_gate(
        mode="pilot_gate", n_days=16, full_days=425, memory_ceiling_gib=65.0, observed_peak_gib=1.5
    )
    assert g_single["extrapolation_method"] == "single_point_linear"
    assert g_single["marginal_gib_per_day"] is None

    with pytest.raises(ValueError):
        w4_mod.evaluate_w4_memory_gate(
            mode="pilot_gate", n_days=16, observed_peak_gib=2.0, second_n_days=16
        )
    with pytest.raises(ValueError):
        w4_mod.evaluate_w4_memory_gate(
            mode="pilot_gate", n_days=16, observed_peak_gib=2.0, second_observed_peak_gib=2.0, second_n_days=16
        )


def test_pilot_gate_local_tmp_storage_admission_zero_s3_delta_and_warmup_reuse(tmp_path: Path) -> None:
    """验证非 hdd-store /tmp 输出将 wangly S3 增量记 0 并校验 2x+16GiB，及只读复用预热期账本门禁。"""
    import importlib.util
    import json

    cli_path = Path(__file__).resolve().parents[3] / "scripts" / "run_wave4_track2_factors.py"
    spec = importlib.util.spec_from_file_location("run_wave4_track2_factors", cli_path)
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    gib = 1024 ** 3
    proj_10g = 10 * gib

    # 非 hdd-store /tmp 路径：S3 增量必须为 0，校验当前 S3 < 70% 与 /tmp >= 2x + 16 GiB
    ok_tmp = cli.evaluate_pilot_storage_gate(
        out_path=Path("/tmp/wangly-t0fp-w4-track2-240m/published/t0fp-wave4/run"),
        s3_before_bytes=349_640_524_838,
        proj_bytes_total=proj_10g,
        tmp_free_bytes=40 * gib,
    )
    assert ok_tmp["out_is_hdd_store"] is False
    assert ok_tmp["wangly_s3_delta_bytes"] == 0
    assert ok_tmp["projected_s3_after_bytes"] == 349_640_524_838
    assert ok_tmp["s3_under_70pct"] is True
    assert ok_tmp["tmp_required_bytes"] == 36 * gib
    assert ok_tmp["tmp_space_ok"] is True

    # /tmp 空间不足 2x + 16 GiB 必拒
    bad_tmp = cli.evaluate_pilot_storage_gate(
        out_path=Path("/tmp/wangly-t0fp-w4-track2-240m/published/t0fp-wave4/run"),
        s3_before_bytes=349_640_524_838,
        proj_bytes_total=proj_10g,
        tmp_free_bytes=35 * gib,
    )
    assert bad_tmp["tmp_space_ok"] is False

    # S3 当前 >= 70% 必拒
    bad_s3 = cli.evaluate_pilot_storage_gate(
        out_path=Path("/tmp/wangly-t0fp-w4-track2-240m/published/t0fp-wave4/run"),
        s3_before_bytes=350_000_000_000,
        proj_bytes_total=proj_10g,
        tmp_free_bytes=100 * gib,
    )
    assert bad_s3["s3_under_70pct"] is False

    # hdd-store 路径保持原 S3 增量判定语义
    hdd_gate = cli.evaluate_pilot_storage_gate(
        out_path=Path("/home/wangly/hdd-store/outputs/sirui/published/t0fp-wave4/run"),
        s3_before_bytes=349_640_524_838,
        proj_bytes_total=proj_10g,
        tmp_free_bytes=None,
    )
    assert hdd_gate["out_is_hdd_store"] is True
    assert hdd_gate["wangly_s3_delta_bytes"] == proj_10g
    assert hdd_gate["s3_under_70pct"] is False
    assert hdd_gate["tmp_space_ok"] is True

    # 预热期账本只读校验复用
    led_ok = {
        "schema": W4_WARMUP_LEDGER_SCHEMA,
        "market": "XSHE",
        "oof_label_days_touched": 0,
        "database_queries": 0,
        "warmup_days": 117,
        "max_label_eval_date": WARMUP_CUTOFF_DATE,
        "retained_non_clone_factors": [],
        "rejected_clones": [],
    }
    lp = tmp_path / "factor_screen_ledger_w4_xshe_warmup.json"
    lp.write_text(json.dumps(led_ok, sort_keys=True), encoding="utf-8")
    doc, raw_b, sha_h = cli.load_and_verify_reused_warmup_ledger(tmp_path, "XSHE")
    assert doc["warmup_days"] == 117 and len(sha_h) == 64 and raw_b == lp.read_bytes()

    led_bad = dict(led_ok, oof_label_days_touched=1)
    lp.write_text(json.dumps(led_bad, sort_keys=True), encoding="utf-8")
    with pytest.raises(ValueError, match="oof_label_days_touched"):
        cli.load_and_verify_reused_warmup_ledger(tmp_path, "XSHE")

