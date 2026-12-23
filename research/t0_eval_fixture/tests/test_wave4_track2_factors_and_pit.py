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
