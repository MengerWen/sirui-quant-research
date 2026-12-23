"""轨道 C (`track_c_xshe.py`) 全量单元测试与 12 条硬验收断言回归套。"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.ml.baseline_fill_rules import MINUTE, SECOND

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    materialize_truncated_parquet_slice,
    scan_ast_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    AsymmetricBaselineError,
    BookDepthTable,
    CausalLeakageError,
    SignalEvent,
    assert_causal_invariance,
    assert_individual_vol_scaling,
    compute_stock_ex_ante_vol_bp,
    evaluate_dual_anchor,
    restore_stock_net_edge_bp,
)
from research.t0_eval_fixture.factor_factory import (
    FactorScreenLedger,
    admit_orthogonal_factors_ex_ante,
    centered_uniform_ranks_by_sections,
    evaluate_orthogonal_factor_batch,
    fit_nested_cv_ridge_on_admitted,
)
from research.t0_eval_fixture.terrain import CLOCK, CUTOFF, POOLS
from research.t0_eval_fixture.track_c_xshe import (
    ALPHA_22_FEATURES,
    ALPHA_22_MASK_GROUP,
    BASE_42_FEATURES,
    BUCKET_SLOT_KEYS,
    CAUSAL_CHECK_CUTOFFS,
    CLOCK_NS,
    G2_EXPECTED_28_COLS,
    GRID_18_INDICES,
    GRID_18_LABELS,
    HAZARD_COND_LOSS_FLOOR_BP,
    HAZARD_MAX_PROB_CONSERVATION_ERR,
    HAZARD_NEW_4_FEATURES,
    HORIZON_KEYS,
    IDX_0931,
    IDX_0935,
    IDX_1120,
    IDX_1301,
    IDX_1435,
    IDX_1445,
    IDX_1450,
    IDX_1456,
    IS_EXACT_L2_CUTOFF_240,
    LABEL_TO_MIN_IDX,
    MAX_WAKEUPS_PER_STOCK_DAY,
    N_GRID_SLOTS,
    PRIMARY_HORIZON,
    SECTOR_LEADER_3M_ALPHA_IDX,
    TODAY_0935_ONLY_ALPHA_INDICES,
    TRACK_C_26_FEATURES,
    CleanLabelFoldIndex,
    LoadedTrackCMarketTensors,
    Stage0HalfSpreadTable,
    _CompactCleanLabel,
    _compute_board_clean_labels_shm,
    _compute_board_ranks_and_daily_sufficient_stats,
    _eval_orth_linear_pred_chunked,
    _fold_ex_ante_admit_and_ridge_from_stats,
    _folds_from_sorted_day_idx,
    apply_tick_half_spread_floor,
    assert_frozen_identities,
    build_board_section_layout,
    build_day_causal_market_bundle_track_c,
    build_track_c_paired_delta_and_attribution,
    calibrate_split_regime_pava_z,
    compute_stock_ex_ante_vol_grid_and_wake,
    exit_minute_for_horizon,
    extract_track_c_day_candidates_fast,
    extract_track_c_slot_features_from_causal_bundle,
    fit_board_arm_c0_c1_oof,
    fit_predict_hazard_fold_causal,
    load_g2_28col_composites,
    materialize_g2_28col_dev_sealed_slices,
    precompute_f5_cross_day_tables,
    resolve_entry_vectors,
    resolve_exit_and_f5_vectors,
    resolve_same_timestamp_buy_sell_conflict,
    run_three_day_causal_invariance_suite_track_c,
)
from research.t0_eval_fixture.wave_spec_schema import WaveSpec


def _make_synthetic_spread_table() -> Stage0HalfSpreadTable:
    cutoffs_ns = [int(CLOCK_NS[m]) for m in GRID_18_INDICES]
    arr = np.full((2, len(POOLS), len(cutoffs_ns)), 8.35, dtype=np.float64)
    arr[1, :, :] = 10.5
    return Stage0HalfSpreadTable(cutoffs_ns, arr)


def _make_synthetic_tensors(
    *,
    n_days: int = 8,
    n_codes: int = 24,
    seed: int = 20261223,
    force_l2_flow_z: float = 0.0,
) -> LoadedTrackCMarketTensors:
    rng = np.random.default_rng(seed)
    days = tuple(f"2024-07-{d + 1:02d}" for d in range(n_days))
    codes = tuple([f"00{1000 + i:04d}" for i in range(n_codes // 2)] + [f"30{1000 + i:04d}" for i in range(n_codes - n_codes // 2)])
    is_chinext = np.array([c.startswith("30") for c in codes], dtype=bool)

    base_px = np.linspace(4.0, 40.0, n_codes)
    l1_prev_close = np.tile(base_px, (n_days, 1))
    l1_open = l1_prev_close * (1.0 + rng.normal(0.0, 0.008, size=(n_days, n_codes)))
    l1_limit_up = np.round(l1_prev_close * np.where(is_chinext, 1.20, 1.10), 2)
    l1_limit_down = np.round(l1_prev_close * np.where(is_chinext, 0.80, 0.90), 2)
    l1_volume = np.full((n_days, n_codes), 2_000_000.0)

    steps = rng.normal(0.0, 0.0012, size=(n_days, n_codes, 240))
    close_1m = (l1_open[:, :, None] * np.exp(np.cumsum(steps, axis=2))).astype(np.float32)
    close_1m = np.clip(close_1m, l1_limit_down[:, :, None] * 1.01, l1_limit_up[:, :, None] * 0.99).astype(np.float32)
    low_1m = (close_1m * 0.999).astype(np.float32)
    high_1m = (close_1m * 1.001).astype(np.float32)
    vol_1m = rng.uniform(5_000.0, 20_000.0, size=(n_days, n_codes, 240)).astype(np.float32)
    amt_1m = (vol_1m * close_1m).astype(np.float32)

    l2_inc = rng.integers(10, 200, size=(n_days, n_codes, 88, 4), dtype=np.int32)
    szse344_by_day = {
        d: (np.arange(n_codes, dtype=np.int32), np.empty((0, 0), dtype=np.float32))
        for d in days
    }
    adj = np.ones((n_days, n_codes), dtype=np.float64)
    econ_close = close_1m[:, :, -1].astype(np.float64)
    lag_amount = np.full((n_days, n_codes), 5e7, dtype=np.float64)
    lag_mcap = np.tile(np.linspace(2e9, 5e10, n_codes), (n_days, 1))
    ind_code_idx = np.tile(np.arange(n_codes, dtype=np.int32) % 3, (n_days, 1))
    pool_idx = np.tile(np.arange(n_codes, dtype=np.int32) % len(POOLS), (n_days, 1))

    mu20 = np.full((n_days, n_codes, 240), 1e5, dtype=np.float32)
    sd20 = np.full((n_days, n_codes, 240), 5e4, dtype=np.float32)
    z_t2o = rng.normal(0.0, 1.0, size=(n_days, n_codes, 88)).astype(np.float32)
    z_c2o = rng.normal(0.0, 1.0, size=(n_days, n_codes, 88)).astype(np.float32)
    z_f1s = rng.normal(0.0, 1.0, size=(n_days, n_codes, 88)).astype(np.float32)
    z_flow = np.full((n_days, n_codes, 88), force_l2_flow_z, dtype=np.float32)

    f5_tbls = precompute_f5_cross_day_tables(low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close)

    return LoadedTrackCMarketTensors(
        days=days,
        oof_days=days,
        codes=codes,
        is_chinext=is_chinext,
        close_1m=close_1m,
        low_1m=low_1m,
        high_1m=high_1m,
        vol_1m=vol_1m,
        amt_1m=amt_1m,
        l2_inc=l2_inc,
        szse344_by_day=szse344_by_day,
        g2_auction_imb=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        g2_auction_rev=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        g2_prev_closeauc=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        g2_tplusone_gainmass=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        szse344_dir_taker=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        szse344_dir_cph=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        szse344_trait20d=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        szse344_surprise=rng.normal(0.0, 0.3, size=(n_days, n_codes)).astype(np.float32),
        l1_open=l1_open,
        l1_prev_close=l1_prev_close,
        l1_limit_up=l1_limit_up,
        l1_limit_down=l1_limit_down,
        l1_volume=l1_volume,
        adj=adj,
        econ_close=econ_close,
        lag_amount=lag_amount,
        lag_mcap=lag_mcap,
        prev_1d_ret_bp=rng.normal(0.0, 100.0, size=(n_days, n_codes)),
        prev_5d_ret_bp=rng.normal(0.0, 250.0, size=(n_days, n_codes)),
        prev_5d_vol_bp=rng.uniform(50.0, 300.0, size=(n_days, n_codes)),
        prev_intraday_bp=rng.normal(0.0, 100.0, size=(n_days, n_codes)),
        ex_ante_fut_beta=np.ones((n_days, n_codes), dtype=np.float32),
        ind_code_idx=ind_code_idx,
        ind_vocab=("IND_A", "IND_B", "IND_C"),
        pool_idx=pool_idx,
        fut_ret_1m_bp=rng.normal(0.0, 8.0, size=(n_days, 3, 240)),
        fut_ret_3m_bp=rng.normal(0.0, 15.0, size=(n_days, 3, 240)),
        fut_ret_5m_bp=rng.normal(0.0, 20.0, size=(n_days, 3, 240)),
        fut_open_ret_0935_bp=rng.normal(0.0, 20.0, size=(n_days, 3)),
        fut_settle_ret_0935_bp=rng.normal(0.0, 30.0, size=(n_days, 3)),
        mu20_amt_1m=mu20,
        sd20_amt_1m=sd20,
        l2_z_t2o=z_t2o,
        l2_z_c2o=z_c2o,
        l2_z_f1s=z_f1s,
        l2_z_flow=z_flow,
        base20_amihud_15m=np.full((n_days, n_codes, 240), 1e-4, dtype=np.float32),
        grid18_vol20_15m_bp=np.tile(np.linspace(25.0, 150.0, n_codes)[None, :, None], (n_days, 1, N_GRID_SLOTS)).astype(np.float32),
        next_f5_sell_day=f5_tbls[0],
        next_f5_sell_clk_ns=f5_tbls[1],
        next_f5_sell_vwap_adj=f5_tbls[2],
        next_f5_buy_day=f5_tbls[3],
        next_f5_buy_clk_ns=f5_tbls[4],
        next_f5_buy_vwap_adj=f5_tbls[5],
        terminal_mark_adj=f5_tbls[6],
        same_day_f5_sell_min=f5_tbls[7],
        same_day_f5_buy_min=f5_tbls[8],
    )


def test_frozen_identities_and_ast_zero_raw_parquet() -> None:
    ids = assert_frozen_identities(enforce_book_sha=False)
    assert len(ids["eval_kernel_sha256"]) == 64
    assert len(ids["dev_catalog_sha256"]) == 64
    assert len(ids["wave_spec_schema_sha256"]) == 64
    pkg_dir = Path(__file__).resolve().parents[1]
    assert scan_ast_raw_parquet_violations(pkg_dir) == []
    assert len(TRACK_C_26_FEATURES) == 26
    assert len(GRID_18_LABELS) == 18


def test_exit_minute_18_cutoffs_including_1445_1450_and_caps() -> None:
    assert exit_minute_for_horizon(IDX_1445, "15m") == IDX_1456
    assert exit_minute_for_horizon(IDX_1450, "15m") == IDX_1456
    assert exit_minute_for_horizon(IDX_1450, "3m") == IDX_1450 + 3
    assert exit_minute_for_horizon(IDX_1450, "5m") == IDX_1450 + 5
    assert exit_minute_for_horizon(IDX_1450, "30m") == IDX_1456
    assert exit_minute_for_horizon(IDX_1450, "session_end") == IDX_1456

    for m in GRID_18_INDICES:
        for h in HORIZON_KEYS:
            m_out = exit_minute_for_horizon(m, h)
            assert m + 1 < m_out <= IDX_1456

    with pytest.raises(ValueError):
        exit_minute_for_horizon(IDX_1120 + 2, "15m")
    with pytest.raises(ValueError):
        exit_minute_for_horizon(IDX_1450 + 2, "15m")


def test_tick_size_half_spread_floor_low_price_vs_high_price() -> None:
    hs = np.array([8.35, 8.35, 8.35])
    px = np.array([3.0, 10.0, 50.0])
    eff = apply_tick_half_spread_floor(hs, px)
    assert np.isclose(eff[0], 50.0 / 3.0)
    assert np.isclose(eff[1], 8.35)
    assert np.isclose(eff[2], 8.35)


def test_same_timestamp_buy_sell_conflict_resolution_3bp_margin() -> None:
    b = np.array([12.0, 8.0, 10.0, 5.0, -2.0, 6.0])
    s = np.array([8.0, 12.0, 8.0, -1.0, 7.0, 3.0])
    b_out, s_out, stats = resolve_same_timestamp_buy_sell_conflict(b, s, min_margin_bp=3.0)
    assert stats["raw_both_positive_count"] == 4
    assert stats["kept_buy_count"] == 2
    assert stats["kept_sell_count"] == 1
    assert stats["dropped_both_count"] == 1
    assert stats["remaining_conflicts"] == 0
    assert b_out[0] == 12.0 and np.isnan(s_out[0])
    assert np.isnan(b_out[1]) and s_out[1] == 12.0
    assert np.isnan(b_out[2]) and np.isnan(s_out[2])
    assert b_out[3] == 5.0 and s_out[3] == -1.0
    assert b_out[4] == -2.0 and s_out[4] == 7.0
    assert b_out[5] == 6.0 and np.isnan(s_out[5])


def test_l2_wakeup_exact_cutoff_arrival_only_and_max_12_cap() -> None:
    tensors = _make_synthetic_tensors(n_days=2, n_codes=12, force_l2_flow_z=5.0)
    # 设成交额方差极大以关闭 rq1m turnover 唤醒，仅允许 L2 流量唤醒
    tensors.sd20_amt_1m[:] = 1e12
    spread_table = _make_synthetic_spread_table()
    day_out = extract_track_c_day_candidates_fast(tensors, spread_table, 0, np.zeros(len(tensors.codes)))
    for b_str in ("00", "300"):
        part = day_out[b_str]
        w_mask = part["is_wake"]
        assert np.any(w_mask), f"板 {b_str} 应产生 L2 唤醒事件"
        w_mins = part["m_in"][w_mask]
        # 所有 L2 唤醒分钟必须严格落在 CLOCK[m] == CUTOFF[k] 新包到达分钟上
        assert bool(np.all(IS_EXACT_L2_CUTOFF_240[w_mins]))
        # 单股单日唤醒数严格 <= 12
        _, counts = np.unique(part["code_j"][w_mask], return_counts=True)
        assert int(np.max(counts)) <= MAX_WAKEUPS_PER_STOCK_DAY


def test_early_0931_masking_6cutoff_causal_invariance_and_1tick_poison() -> None:
    tensors = _make_synthetic_tensors(n_days=3, n_codes=20)
    spread_table = _make_synthetic_spread_table()
    day_out = extract_track_c_day_candidates_fast(tensors, spread_table, 1, np.ones(20) * 5.0)
    for b_str in ("00", "300"):
        part = day_out[b_str]
        m931 = part["m_in"] == IDX_0931
        m935 = part["m_in"] == IDX_0935
        assert np.any(m931) and np.any(m935)
        # 09:31 当日 G2 与当日 SZSE344 硬置 NaN，期指与早盘先验硬置 0.0
        assert bool(np.all(np.isnan(part["x_alpha22"][m931][:, list(TODAY_0935_ONLY_ALPHA_INDICES)])))
        assert bool(np.all(part["x_base42"][m931, 11:15] == 0.0))
        assert bool(np.all(part["x_alpha22"][m931, 17] == 0.0))
        assert bool(np.all(part["x_base42"][m931, 20] == 0.0))
        # <= T-1 trait20d 与 09:31 隔夜跳空残差合法非空
        assert bool(np.all(np.isfinite(part["x_alpha22"][m931, 6])))
        assert bool(np.all(np.isfinite(part["x_alpha22"][m931, 8])))
        # 09:35 解锁当日 G2 与 SZSE344
        assert bool(np.all(np.isfinite(part["x_alpha22"][m935][:, list(TODAY_0935_ONLY_ALPHA_INDICES)])))

    proof = run_three_day_causal_invariance_suite_track_c(tensors, spread_table, pilot_days=tensors.days)
    assert proof["all_passed"] is True
    assert proof["checked_cutoffs"] == list(CAUSAL_CHECK_CUTOFFS)
    assert_zero_security_codes(proof)

    # 1-tick 投毒负控：刻意偷窥 decision_at_ns + 1 的未来特征必须被 assert_causal_invariance 拦截
    bundle, _ = build_day_causal_market_bundle_track_c(tensors, spread_table, 1, morning_prior_by_code=np.zeros(20))
    cut_ns = int(CLOCK_NS[IDX_1445])

    def _leaky_predictor(data: dict[str, np.ndarray], dec_ns: int) -> np.ndarray:
        b42, _, _ = extract_track_c_slot_features_from_causal_bundle(data, dec_ns, side="sell")
        future_rows = np.asarray(data["available_at_ns"]) > dec_ns
        leak = float(np.sum(np.asarray(data["v0"])[future_rows][:5])) if np.any(future_rows) else 0.0
        return b42[:, 0] + leak

    with pytest.raises(CausalLeakageError):
        assert_causal_invariance(
            _leaky_predictor, bundle, cut_ns,
            time_col="available_at_ns", value_cols=("v0", "v1", "v2", "v3", "v4"),
        )


def test_sector_leader_ex_ante_le_m_minus_3_and_contagion_loo() -> None:
    tensors = _make_synthetic_tensors(n_days=2, n_codes=10)
    # 全部 10 只股票归入同一行业 IND_0；令 stock 0 触涨停，其余 9 只未涨停
    tensors.ind_code_idx[:] = 0
    tensors.close_1m[0, :, :] = tensors.l1_prev_close[0, :, None].astype(np.float32)
    tensors.l1_open[0, :] = tensors.l1_prev_close[0, :]
    # 设 stock 1 在 <= m-3 (m=1, 09:32) 累计涨幅最高 (+4%) 为事前龙头，但在 (m-3, m] (09:32->09:35) 再涨 +2%
    tensors.close_1m[0, 1, 1] = float(tensors.l1_prev_close[0, 1] * 1.04)
    tensors.close_1m[0, 1, 4] = float(tensors.l1_prev_close[0, 1] * 1.04 * 1.02)
    # stock 0 在 m=4 (09:35) 摸到涨停但未一字封死 (low < limit_up)，验证 LOO 传染率
    tensors.close_1m[0, 0, 4] = float(tensors.l1_limit_up[0, 0])
    tensors.low_1m[0, 0, 4] = float(tensors.l1_limit_up[0, 0] * 0.98)
    tensors.high_1m[0, 0, 4] = float(tensors.l1_limit_up[0, 0])

    spread_table = _make_synthetic_spread_table()
    day_out = extract_track_c_day_candidates_fast(tensors, spread_table, 0, np.zeros(10))

    # 汇总 09:35 (m=4) 截面
    p00, p300 = day_out["00"], day_out["300"]
    c_all = np.concatenate((p00["code_j"], p300["code_j"]))
    m_all = np.concatenate((p00["m_in"], p300["m_in"]))
    a_all = np.vstack((p00["x_alpha22"], p300["x_alpha22"]))

    sel_931 = m_all == IDX_0931
    assert bool(np.all(np.isnan(a_all[sel_931, SECTOR_LEADER_3M_ALPHA_IDX])))

    sel_935 = m_all == IDX_0935
    c_935 = c_all[sel_935]
    contagion_935 = a_all[sel_935, 16]
    leader_935 = a_all[sel_935, SECTOR_LEADER_3M_ALPHA_IDX]

    # stock 0 是唯一涨停股 -> LOO 传染率严格为 0.0；其余 9 只同行股为 1 / 9
    idx_s0 = int(np.flatnonzero(c_935 == 0)[0])
    idx_s2 = int(np.flatnonzero(c_935 == 2)[0])
    assert np.isclose(contagion_935[idx_s0], 0.0, atol=1e-6)
    assert np.isclose(contagion_935[idx_s2], 1.0 / 9.0, atol=1e-6)
    # stock 2 (未动) 看到的龙头 3m 领涨差约 +200 bp
    assert leader_935[idx_s2] > 150.0


def test_wakeup_stock_ex_ante_vol_anchored_to_grid_and_matches_kernel() -> None:
    rng = np.random.default_rng(42)
    n_days = 32
    n_codes = 20
    days = tuple(f"2024-06-{d + 1:02d}" if d < 20 else f"2024-07-{d - 19:02d}" for d in range(n_days))
    oof_start = 20
    # 股票 0..9 为低波银行 (sigma=15bp)，股票 10..19 为高波题材 (sigma=120bp)
    true_sig = np.where(np.arange(n_codes) < 10, 15.0, 120.0)

    d_list, c_list, b_list, r_list, m_list, sv_list = [], [], [], [], [], []
    for d_i in range(n_days):
        for g in (0, 1):
            for c_j in range(n_codes):
                d_list.append(d_i)
                c_list.append(c_j)
                b_list.append(g)
                r_list.append(float(rng.normal(0.0, true_sig[c_j])))
                m_list.append(d_i)
                sv_list.append(75.0)
        # 稀疏唤醒事件：每天仅 6 只股在 wake_00 触发，放大 1.4x
        wake_stocks = rng.choice(n_codes, size=6, replace=False)
        for c_j in sorted(wake_stocks.tolist()):
            d_list.append(d_i)
            c_list.append(c_j)
            b_list.append(N_GRID_SLOTS + 0)
            r_list.append(float(rng.normal(0.0, true_sig[c_j] * 1.4)))
            m_list.append(d_i)
            sv_list.append(105.0)

    day_idx = np.asarray(d_list, dtype=np.int32)
    code_idx = np.asarray(c_list, dtype=np.int32)
    bucket_id = np.asarray(b_list, dtype=np.int16)
    resid = np.asarray(r_list, dtype=np.float64)
    mat_code = np.asarray(m_list, dtype=np.int16)
    slot_vol = np.asarray(sv_list, dtype=np.float64)

    vol_out, diag = compute_stock_ex_ante_vol_grid_and_wake(
        day_idx=day_idx, code_idx=code_idx, bucket_id=bucket_id,
        residual_bp=resid, mat_code=mat_code, hist20d_slot_vol_bp=slot_vol,
        days_tuple=days, n_codes=n_codes, oof_day_start_idx=oof_start,
        verify_against_kernel=True,
    )
    assert diag["kernel_equiv_verified"] is True
    assert diag["kernel_equiv_max_abs_diff"] < 1e-10
    assert diag["oof_wake_n_obs_zero_rate"] < 0.05
    assert diag["individual_vol_scaling_asserted"] is True

    oof_w = (day_idx >= oof_start) & (bucket_id >= N_GRID_SLOTS)
    lo_vol = float(np.mean(vol_out[oof_w & (code_idx < 10)]))
    hi_vol = float(np.mean(vol_out[oof_w & (code_idx >= 10)]))
    assert hi_vol > lo_vol * 2.5


def test_fold_ex_ante_admission_rejects_future_and_matches_exact_ridge() -> None:
    rng = np.random.default_rng(123)
    n_days = 45
    n_per_day = 80
    days = tuple(
        f"2024-04-{d + 1:02d}" if d < 15
        else (f"2024-05-{d - 14:02d}" if d < 30 else f"2024-06-{d - 29:02d}")
        for d in range(n_days)
    )
    n_rows = n_days * n_per_day
    day_idx = np.repeat(np.arange(n_days, dtype=np.int32), n_per_day)
    dates = np.asarray([days[i] for i in day_idx.tolist()], dtype="<U10")
    mat_dates = dates.copy()
    bucket_id = np.zeros(n_rows, dtype=np.int16)
    m_in = np.full(n_rows, IDX_0935, dtype=np.int16)

    x_b = rng.normal(0.0, 1.0, size=(n_rows, len(BASE_42_FEATURES))).astype(np.float32)
    x_a = rng.normal(0.0, 1.0, size=(n_rows, len(ALPHA_22_FEATURES))).astype(np.float32)
    # 注入 1 项强正交真信号 (col 8: overnight_gap_barra_resid_bp)
    y = (0.4 * x_b[:, 0] + 0.9 * x_a[:, 8] + rng.normal(0.0, 0.7, size=n_rows)).astype(np.float64)

    # 1) 强拦截未来样本与跨折未成熟样本
    with pytest.raises(CausalLeakageError):
        admit_orthogonal_factors_ex_ante(
            first_day="2024-06-05", dates=dates, maturity_dates=mat_dates,
            base_ranks=x_b[:n_rows], cand_ranks=x_a[:n_rows],
            cand_names=ALPHA_22_FEATURES, y_target=y,
        )
    bad_mat = mat_dates.copy()
    bad_mat[0] = "open"
    with pytest.raises(CausalLeakageError):
        admit_orthogonal_factors_ex_ante(
            first_day="2024-07-01", dates=dates, maturity_dates=bad_mat,
            base_ranks=x_b, cand_ranks=x_a, cand_names=ALPHA_22_FEATURES, y_target=y,
        )

    # 2) 验证充分统计量折内准入 + 嵌套 CV Ridge 与全矩阵求解 0-diff
    b_ranks, f_ranks, stats, day_bounds = _compute_board_ranks_and_daily_sufficient_stats(
        x_base42=x_b, x_alpha22=x_a, day_idx=day_idx, bucket_id=bucket_id, m_in=m_in,
        y_targets_mat=y[None, :], n_days=n_days,
    )
    gamma, adm_idx, beta, sel_lam, audit_e = _fold_ex_ante_admit_and_ridge_from_stats(
        first_day="2024-06-15", first_day_code=n_days - 1, days_tuple=days,
        day_bounds=day_bounds, stats=stats, t_i=0,
        b_ranks_pre=b_ranks[:-n_per_day], f_ranks_pre=f_ranks[:-n_per_day],
        m_in_pre=m_in[:-n_per_day], y_pre_base=y[:-n_per_day],
        excl_ids=np.empty(0, dtype=np.int32), ov_rows=np.empty(0, dtype=np.int32),
        ov_std=np.empty(0, dtype=np.float64),
    )
    assert 8 in adm_idx, f"强正交信号列 8 应被折内 BH-FDR 准入: {audit_e['admitted_factors']}"
    assert sel_lam is not None

    # 与显式矩阵正规方程及 factor_factory.fit_nested_cv_ridge_on_admitted 逐位比对
    pre_n = n_rows - n_per_day
    u_brute = f_ranks[:pre_n, adm_idx].astype(np.float64) - b_ranks[:pre_n].astype(np.float64) @ gamma[:, adm_idx]
    eye_a = np.eye(len(adm_idx), dtype=np.float64)
    beta_brute = np.linalg.solve(u_brute.T @ u_brute + float(sel_lam) * eye_a, u_brute.T @ y[:pre_n])
    np.testing.assert_allclose(beta, beta_brute, rtol=1e-9, atol=1e-9)

    month_codes = np.array([int(str(d)[:4]) * 100 + int(str(d)[5:7]) for d in dates[:pre_n]], dtype=np.int32)
    ref_beta, ref_lam, _ = fit_nested_cv_ridge_on_admitted(u_brute, y[:pre_n], month_codes)
    assert ref_lam > 0.0 and ref_beta.shape == beta.shape

    # 零全矩阵线性预测与显式 u_brute @ beta 逐位一致
    pred_chunked = _eval_orth_linear_pred_chunked(b_ranks[:pre_n], f_ranks[:pre_n], m_in[:pre_n], gamma, adm_idx, beta)
    np.testing.assert_allclose(pred_chunked, u_brute @ beta, rtol=1e-10, atol=1e-10)


def test_hazard_unweighted_logistic_pava_prob_conservation_and_150bp_floor() -> None:
    rng = np.random.default_rng(77)
    n_days = 40
    n_per_day = 150
    days = tuple(
        f"2024-05-{d + 1:02d}" if d < 15
        else (f"2024-06-{d - 14:02d}" if d < 30 else f"2024-07-{d - 29:02d}")
        for d in range(n_days)
    )
    n = n_days * n_per_day
    day_idx = np.repeat(np.arange(n_days, dtype=np.int32), n_per_day)
    dates = np.asarray([days[i] for i in day_idx.tolist()], dtype="<U10")
    bucket_id = np.zeros(n, dtype=np.int16)
    slot_keys = np.full(n, BUCKET_SLOT_KEYS[0], dtype=object)

    x_haz = rng.normal(0.0, 1.0, size=(n, 6)).astype(np.float32)
    logits = -3.4 + 2.0 * x_haz[:, 0] + 1.2 * x_haz[:, 1]
    probs_true = 1.0 / (1.0 + np.exp(-logits))
    f5_def = rng.uniform(0.0, 1.0, size=n) < probs_true
    gross = np.where(f5_def, -260.0 + rng.normal(0.0, 20.0, size=n), rng.normal(0.0, 30.0, size=n))

    lbl = _CompactCleanLabel(
        dates=dates, slot_keys=slot_keys, side="sell",
        residual_bp=gross, hist20d_slot_vol_bp=np.full(n, 50.0), standardized_label=gross / 50.0,
        gross_clean_bp=gross, mat_code=day_idx.astype(np.int16), f5_deferred=f5_def,
        days_tuple=days, kernel_sha256="0" * 64,
    )
    layout = build_board_section_layout(day_idx, bucket_id, days, BUCKET_SLOT_KEYS)
    blocks = _folds_from_sorted_day_idx(day_idx, days)
    fidx = CleanLabelFoldIndex(lbl, layout=layout)
    oof_mask = dates >= "2024-07-01"

    p_lock, cond_loss, audit = fit_predict_hazard_fold_causal(
        x_haz, f5_def, gross, fold_index=fidx, blocks=blocks, oof_mask=oof_mask,
    )
    assert audit["class_weight"] is None
    assert audit["train_prob_conservation_passed"] is True
    assert audit["max_train_inner_prob_conservation_err"] < HAZARD_MAX_PROB_CONSERVATION_ERR
    assert audit["max_train_full_prob_conservation_err"] < HAZARD_MAX_PROB_CONSERVATION_ERR
    assert audit["oof_auc"] is not None and audit["oof_auc"] > 0.78
    assert audit["min_cond_loss_bp"] >= HAZARD_COND_LOSS_FLOOR_BP
    assert audit["mean_cond_loss_bp"] > 220.0
    assert bool(np.all((p_lock >= 0.0) & (p_lock <= 1.0)))

    # 当实测锁死损失低于 150 bp 时，强保底至 >= 150 bp
    mild_gross = np.where(f5_def, -40.0, 0.0)
    _, cond_loss_mild, audit_mild = fit_predict_hazard_fold_causal(
        x_haz, f5_def, mild_gross, fold_index=fidx, blocks=blocks, oof_mask=oof_mask,
    )
    assert audit_mild["min_cond_loss_bp"] >= HAZARD_COND_LOSS_FLOOR_BP
    assert float(np.min(cond_loss_mild[oof_mask])) >= HAZARD_COND_LOSS_FLOOR_BP


def test_g2_materialize_truncated_parquet_excludes_post_dev_and_wenjie(tmp_path: Path) -> None:
    # 构造带 2025-12-31 跨期样本的合成 G2 parquet 与 28 wangly + 6 wenjie 报告 JSON
    wangly_cols = sorted(G2_EXPECTED_28_COLS)
    wenjie_cols = [f"fc__wenjie_only_{i:02d}__mkt_szse" for i in range(6)]
    src_path = "/home/wangly/hdd-store/outputs/sirui/factor-candidates/mock/szse-2025.parquet"

    df_src = pd.DataFrame({
        "date": ["2025-09-29", "2025-09-30", "2025-10-08", "2025-12-31"] * 2,
        "code": ["000001"] * 4 + ["300001"] * 4,
        **{c: np.linspace(-1.0, 1.0, 8) for c in wangly_cols},
    })
    buf_sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pandas(df_src, preserve_index=False), buf_sink)
    raw_bytes = buf_sink.getvalue().to_pybytes()
    raw_sha = sha256(raw_bytes).hexdigest()

    report_doc: dict[str, Any] = {
        "dedup": {
            "frozen": {
                "schemes": {
                    "G2": {
                        "columns": [
                            {"variant_id": f"v_{i}", "column": c, "registry": "batch2"}
                            for i, c in enumerate(wangly_cols)
                        ] + [
                            {"variant_id": f"wj_{i}", "column": c, "registry": "batch4c"}
                            for i, c in enumerate(wenjie_cols)
                        ],
                        "sources": {
                            **{f"v_{i}": [{"path": src_path, "sha256": raw_sha}] for i in range(len(wangly_cols))},
                            **{f"wj_{i}": [{"path": "/home/wenjie/hdd-store/mock.parquet", "sha256": "0" * 64}] for i in range(len(wenjie_cols))},
                        },
                    }
                }
            }
        }
    }
    rep_path = tmp_path / "mock_g2_report.json"
    rep_path.write_text(json.dumps(report_doc), encoding="utf-8")

    sealed_dir = tmp_path / "dev_sealed_g2"
    manifest = materialize_g2_28col_dev_sealed_slices(
        rep_path, sealed_dir, max_date=DEV_MAX_DATE, byte_reader=lambda _rec: raw_bytes
    )
    assert manifest["wangly_column_count"] == 28
    assert manifest["excluded_wenjie_column_count"] == 6
    assert manifest["max_date"] == DEV_MAX_DATE
    assert_zero_security_codes(manifest)

    # 通过 DevSealedCatalog 读回验证 > 2025-09-30 行已被物理截断
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
    comps = load_g2_28col_composites(
        ("2025-09-29", "2025-09-30"),
        {"000001": 0, "300001": 1},
        manifest,
        catalog=catalog,
    )
    assert set(comps.keys()) == {"auction_imbalance", "auction_revision", "prev_closeauc_resid", "tplusone_gainmass"}
    for mat in comps.values():
        assert mat.shape == (2, 2)
        assert bool(np.all(np.isfinite(mat)))


def test_active_row_masks_factor_screen_and_symmetric_arm_gating(tmp_path: Path) -> None:
    rng = np.random.default_rng(99)
    oof_dates = ("2024-07-01", "2024-07-02", "2024-07-03", "2024-07-04")
    n_per = 30
    n = len(oof_dates) * 2 * n_per
    dates = np.repeat(oof_dates, 2 * n_per)
    slots = np.tile(np.repeat(["00_grid_00", "00_grid_16"], n_per), len(oof_dates))
    is_late = slots == "00_grid_16"

    base = rng.normal(0.0, 1.0, size=(n, 4))
    y15 = 0.5 * base[:, 0] + rng.normal(0.0, 1.0, size=n)
    late_fac = np.where(is_late, 0.8 * y15 + rng.normal(0.0, 0.3, size=n), np.nan)

    # 不传 active_row_masks 时覆盖率 50%；传 active_row_masks 后仅在激活时段计算覆盖率 = 1.0
    dec_ns = np.where(is_late, int(CLOCK_NS[IDX_1445]), int(CLOCK_NS[IDX_0931]))
    rep = evaluate_orthogonal_factor_batch(
        dates=dates,
        slot_keys=slots,
        feature_available_at_ns=dec_ns,
        decision_at_ns=dec_ns,
        candidate_factors={"late_pm_1435_1450_liquidity_imbalance": late_fac},
        clean_residual_bp_by_horizon={"15m": y15},
        arrival_half_spread_bp=np.full(n, 8.0),
        prior_liquidity_rmb=np.full(n, 1e6),
        base_factors=base,
        f5_lock_flags=np.zeros(n, dtype=bool),
        oof_dates=oof_dates,
        active_row_masks={"late_pm_1435_1450_liquidity_imbalance": is_late},
    )
    assert rep["factors"]["late_pm_1435_1450_liquidity_imbalance"]["coverage_rate"] == 1.0
    ledger = FactorScreenLedger(tmp_path / "factor_screen_ledger.json", market="XSHE")
    ldoc = ledger.record_batch("test_batch", rep)
    assert ldoc["total_factors_screened"] == 1
    assert_zero_security_codes(ldoc)

    # 验证对称门控契约硬拦截稻草人基线
    book = BookDepthTable.from_mapping({"00": {"09:35": 1.0}, "300": {"09:35": 1.0}})
    r0 = evaluate_dual_anchor([], oof_dates=oof_dates, book_depth=book, position_mode="stage3_100k_compromise")
    r1 = evaluate_dual_anchor([], oof_dates=oof_dates, book_depth=book, position_mode="stage3_100k_compromise")
    r0_u = evaluate_dual_anchor([], oof_dates=oof_dates, book_depth=book, position_mode="stage2_unit")
    r1_u = evaluate_dual_anchor([], oof_dates=oof_dates, book_depth=book, position_mode="stage2_unit")

    raw_one = {
        "stage2_unit": r0_u, "stage3_100k_compromise": r0,
        "board_00_stage2_unit": r0_u, "board_00_stage3_100k_compromise": r0,
        "board_300_stage2_unit": r0_u, "board_300_stage3_100k_compromise": r0,
        "side_buy_stage2_unit": r0_u, "side_buy_stage3_100k_compromise": r0,
        "side_sell_stage2_unit": r0_u, "side_sell_stage3_100k_compromise": r0,
        "cell_00_buy_stage2_unit": r0_u, "cell_00_buy_stage3_100k_compromise": r0,
        "cell_00_sell_stage2_unit": r0_u, "cell_00_sell_stage3_100k_compromise": r0,
        "cell_300_buy_stage2_unit": r0_u, "cell_300_buy_stage3_100k_compromise": r0,
        "cell_300_sell_stage2_unit": r0_u, "cell_300_sell_stage3_100k_compromise": r0,
        **{f"slice_{s}_stage2_unit": r0_u for s in ("am_open_0931_0945", "am_mid_0955_1120", "pm_1305_1435", "late_pm_1445_1450", "grid_18_only", "wakeup_only")},
        **{f"slice_{s}_stage3_100k_compromise": r0 for s in ("am_open_0931_0945", "am_mid_0955_1120", "pm_1305_1435", "late_pm_1445_1450", "grid_18_only", "wakeup_only")},
    }
    raw_by_h = {h: raw_one for h in HORIZON_KEYS}
    bad_spec = WaveSpec(
        wave_id="test_w", hypothesis_family="test_fam", market="XSHE", boards=("00", "300"),
        decision_grid_rule={"mode": "grid_plus_wakeup"}, features_added=TRACK_C_26_FEATURES,
        max_feature_available_rule={"rule": "le"}, baseline_ref={"id": "c0"},
        kill_condition={"metric": "x"}, inherited_trial_count=4,
        arm_gating_contract={
            "varied_dimension": "features",
            "baseline_gating": {"min_net_edge_bp": 0.0},
            "candidate_gating": {"min_net_edge_bp": 5.0},
        },
    )
    with pytest.raises(AsymmetricBaselineError):
        build_track_c_paired_delta_and_attribution(raw_by_h, raw_by_h, {}, {}, bad_spec)

    good_spec = WaveSpec(
        wave_id="test_w", hypothesis_family="test_fam", market="XSHE", boards=("00", "300"),
        decision_grid_rule={"mode": "grid_plus_wakeup"}, features_added=TRACK_C_26_FEATURES,
        max_feature_available_rule={"rule": "le"}, baseline_ref={"id": "c0"},
        kill_condition={"metric": "neutral_vwap_account_daily_pnl_delta.ci95_low_bp"},
        inherited_trial_count=4,
        arm_gating_contract={
            "varied_dimension": "features",
            "baseline_gating": {"min_net_edge_bp": 0.0},
            "candidate_gating": {"min_net_edge_bp": 0.0},
        },
    )
    paired = build_track_c_paired_delta_and_attribution(raw_by_h, raw_by_h, {}, {}, good_spec)
    assert "neutral_vwap_account_daily_pnl_delta" in paired
    assert paired["symmetric_arm_gating_asserted"] is True
    assert_zero_security_codes(paired)


def test_split_regime_pava_separates_grid_and_wake() -> None:
    n_days = 10
    n_per = 60
    days = tuple(f"2024-06-{d + 1:02d}" if d < 5 else f"2024-07-{d - 4:02d}" for d in range(n_days))
    n = n_days * n_per
    day_idx = np.repeat(np.arange(n_days, dtype=np.int32), n_per)
    dates = np.asarray([days[i] for i in day_idx.tolist()], dtype="<U10")
    is_wake = np.tile(np.r_[np.zeros(40, dtype=bool), np.ones(20, dtype=bool)], n_days)
    bucket_id = np.where(is_wake, np.int16(N_GRID_SLOTS), np.int16(0))
    slot_keys = np.asarray([BUCKET_SLOT_KEYS[b] for b in bucket_id.tolist()], dtype=object)

    raw_z = np.tile(np.r_[np.linspace(-1.0, 1.0, 40), np.linspace(-1.0, 1.0, 20)], n_days)
    # grid regime 斜率 +1.0，wake regime 斜率 +0.1（若混池校准会严重高估 wake）
    std_y = np.where(is_wake, 0.1 * raw_z, 1.0 * raw_z)
    lbl = _CompactCleanLabel(
        dates=dates, slot_keys=slot_keys, side="buy",
        residual_bp=std_y * 50.0, hist20d_slot_vol_bp=np.full(n, 50.0), standardized_label=std_y,
        gross_clean_bp=std_y * 50.0, mat_code=day_idx.astype(np.int16), f5_deferred=np.zeros(n, dtype=bool),
        days_tuple=days, kernel_sha256="0" * 64,
    )
    layout = build_board_section_layout(day_idx, bucket_id, days, BUCKET_SLOT_KEYS)
    blocks = _folds_from_sorted_day_idx(day_idx, days)
    fidx = CleanLabelFoldIndex(lbl, layout=layout)

    cal_z, diag = calibrate_split_regime_pava_z(dates, is_wake, raw_z, std_y, fold_index=fidx, blocks=blocks, min_regime_rows=30)
    assert diag["grid_pava_fits"] >= 1 and diag["wake_pava_fits"] >= 1
    oof = dates >= "2024-07-01"
    hi_raw = oof & (raw_z > 0.7)
    assert float(np.mean(cal_z[hi_raw & (~is_wake)])) > float(np.mean(cal_z[hi_raw & is_wake])) + 0.3


def test_fit_board_arm_c0_c1_oof_end_to_end_additive_residual_tree() -> None:
    rng = np.random.default_rng(2026)
    days = tuple(
        [f"2024-05-{d + 1:02d}" for d in range(15)]
        + [f"2024-06-{d + 1:02d}" for d in range(15)]
        + [f"2024-07-{d + 1:02d}" for d in range(10)]
    )
    n_days = len(days)
    n_per = 60
    n = n_days * n_per
    day_idx = np.repeat(np.arange(n_days, dtype=np.int32), n_per)
    dates = np.asarray([days[i] for i in day_idx.tolist()], dtype="<U10")
    bucket_id = np.zeros(n, dtype=np.int16)
    m_in = np.full(n, IDX_0935, dtype=np.int16)
    slot_keys = np.full(n, BUCKET_SLOT_KEYS[1], dtype=object)

    x_b = rng.normal(0.0, 1.0, size=(n, len(BASE_42_FEATURES))).astype(np.float32)
    x_a = rng.normal(0.0, 1.0, size=(n, len(ALPHA_22_FEATURES))).astype(np.float32)
    # 注入强正交线性信号 (col 8) + 轻微非线性，检验 Arm C1 能准入并优于 Arm C0
    y = (0.35 * x_b[:, 0] + 0.85 * x_a[:, 8] + rng.normal(0.0, 0.7, size=n)).astype(np.float64)

    lbl = _CompactCleanLabel(
        dates=dates, slot_keys=slot_keys, side="buy",
        residual_bp=y * 50.0, hist20d_slot_vol_bp=np.full(n, 50.0), standardized_label=y,
        gross_clean_bp=y * 50.0, mat_code=day_idx.astype(np.int16), f5_deferred=np.zeros(n, dtype=bool),
        days_tuple=days, kernel_sha256="0" * 64,
    )
    layout = build_board_section_layout(day_idx, bucket_id, days, BUCKET_SLOT_KEYS)
    blocks = _folds_from_sorted_day_idx(day_idx, days)
    fidx = CleanLabelFoldIndex(lbl, layout=layout)

    lgb_params = {
        "objective": "regression", "num_leaves": 15, "max_depth": 4,
        "min_data_in_leaf": 1000, "learning_rate": 0.08, "max_bin": 63,
        "lambda_l2": 50.0, "feature_fraction": 0.85, "num_threads": 2,
        "deterministic": True, "seed": 42, "verbosity": -1,
    }
    p0, p1, g0, g1, adm = fit_board_arm_c0_c1_oof(
        board_str="00", dates=dates, day_idx=day_idx, bucket_id=bucket_id, m_in=m_in,
        days_tuple=days, blocks=blocks, x_base42=x_b, x_alpha22=x_a,
        targets={"15m__buy": lbl}, fold_indices={"15m__buy": fidx},
        lgb_params=lgb_params, num_boost_round=20, min_warmup_blocks=1, executor=None,
    )
    oof = dates >= "2024-07-01"
    assert bool(np.isfinite(p0["15m__buy"][oof]).all())
    assert bool(np.isfinite(p1["15m__buy"][oof]).all())
    assert len(adm["15m__buy"]) == 1
    assert "overnight_gap_barra_resid_bp" in adm["15m__buy"][0]["admitted_factors"]
    # Arm C1 OOF 相关度应显著高于 Arm C0
    corr0 = float(np.corrcoef(p0["15m__buy"][oof], y[oof])[0, 1])
    corr1 = float(np.corrcoef(p1["15m__buy"][oof], y[oof])[0, 1])
    assert corr1 > corr0 + 0.15
    assert g0["15m__buy"].shape == (42,)
    assert g1["15m__buy"].shape == (64,)


def test_factor_factory_sharded_accumulators_match_monolithic() -> None:
    from research.t0_eval_fixture.factor_factory import (
        accumulate_orthogonal_factor_sections,
        evaluate_orthogonal_factor_batch,
        finalize_orthogonal_factor_batch,
    )

    rng = np.random.default_rng(123)
    oof_dates = tuple(f"2024-07-{d + 1:02d}" for d in range(8))
    rows_d, rows_s, rows_ns, rows_b, rows_f1, rows_f2, rows_y3, rows_y15, rows_liq, rows_hs, rows_lk, rows_m = (
        [], [], [], [], [], [], [], [], [], [], [], []
    )
    for b_tag in ("00", "300"):
        for d in oof_dates:
            for sl_i, sl_name in enumerate(("grid_00", "grid_01")):
                n_s = 40
                rows_d.append(np.full(n_s, d, dtype="<U10"))
                rows_s.append(np.full(n_s, f"{b_tag}_{sl_name}", dtype="<U16"))
                rows_ns.append(np.full(n_s, int(CLOCK_NS[IDX_0931 if sl_i == 0 else IDX_0935]), dtype=np.int64))
                rows_m.append(np.full(n_s, IDX_0931 if sl_i == 0 else IDX_0935, dtype=np.int16))
                b_m = rng.normal(0.0, 1.0, size=(n_s, 6)).astype(np.float32)
                rows_b.append(b_m)
                f1 = (0.3 * b_m[:, 0] + rng.normal(0.0, 1.0, size=n_s)).astype(np.float32)
                f2 = np.full(n_s, np.nan, dtype=np.float32) if sl_i == 0 else rng.normal(0.0, 1.0, size=n_s).astype(np.float32)
                rows_f1.append(f1)
                rows_f2.append(f2)
                y15 = (12.0 * f1 + (8.0 * np.nan_to_num(f2, nan=0.0)) + rng.normal(0.0, 15.0, size=n_s)).astype(np.float32)
                y3 = (6.0 * f1 + rng.normal(0.0, 12.0, size=n_s)).astype(np.float32)
                rows_y3.append(y3)
                rows_y15.append(y15)
                rows_liq.append(rng.uniform(1e5, 5e6, size=n_s).astype(np.float32))
                rows_hs.append(rng.uniform(3.0, 12.0, size=n_s).astype(np.float32))
                rows_lk.append(rng.uniform(0.0, 1.0, size=n_s) < 0.08)

    dates_all = np.concatenate(rows_d)
    slots_all = np.concatenate(rows_s)
    ns_all = np.concatenate(rows_ns)
    m_all = np.concatenate(rows_m)
    b_all = np.vstack(rows_b)
    f1_all = np.concatenate(rows_f1)
    f2_all = np.concatenate(rows_f2)
    y3_all = np.concatenate(rows_y3)
    y15_all = np.concatenate(rows_y15)
    liq_all = np.concatenate(rows_liq)
    hs_all = np.concatenate(rows_hs)
    lk_all = np.concatenate(rows_lk)

    mono = evaluate_orthogonal_factor_batch(
        dates=dates_all, slot_keys=slots_all,
        feature_available_at_ns=ns_all, decision_at_ns=ns_all,
        candidate_factors={"f1": f1_all, "f2_0935": f2_all},
        clean_residual_bp_by_horizon={"3m": y3_all, "15m": y15_all},
        arrival_half_spread_bp=hs_all, prior_liquidity_rmb=liq_all,
        base_factors=b_all, f5_lock_flags=lk_all, oof_dates=oof_dates,
        active_row_masks={"f2_0935": m_all >= IDX_0935},
    )

    # 按板块 × 4 个互不相交日期块分片累积，再经 finalize 汇总
    accs = []
    for b_prefix in ("00_", "300_"):
        for d_grp in (oof_dates[:4], oof_dates[4:]):
            sel = np.array([s.startswith(b_prefix) and (d in d_grp) for s, d in zip(slots_all.tolist(), dates_all.tolist())])
            accs.append(
                accumulate_orthogonal_factor_sections(
                    dates=dates_all[sel], slot_keys=slots_all[sel],
                    feature_available_at_ns=ns_all[sel], decision_at_ns=ns_all[sel],
                    candidate_factors={"f1": f1_all[sel], "f2_0935": f2_all[sel]},
                    clean_residual_bp_by_horizon={"3m": y3_all[sel], "15m": y15_all[sel]},
                    arrival_half_spread_bp=hs_all[sel], prior_liquidity_rmb=liq_all[sel],
                    base_factors=b_all[sel], f5_lock_flags=lk_all[sel], oof_dates=oof_dates,
                    active_row_masks={"f2_0935": m_all[sel] >= IDX_0935},
                )
            )
    sharded = finalize_orthogonal_factor_batch(accs)

    for fn in ("f1", "f2_0935"):
        assert abs(mono["factors"][fn]["coverage_rate"] - sharded["factors"][fn]["coverage_rate"]) < 1e-12
        assert abs(mono["factors"][fn]["fdr_q_value_peak"] - sharded["factors"][fn]["fdr_q_value_peak"]) < 1e-12
        assert abs(mono["factors"][fn]["lock_hazard_auc_mean"] - sharded["factors"][fn]["lock_hazard_auc_mean"]) < 1e-12
        for hk in ("3m", "15m"):
            m_h = mono["factors"][fn]["by_horizon"][hk]
            s_h = sharded["factors"][fn]["by_horizon"][hk]
            assert abs(m_h["orth_rank_ic_mean"] - s_h["orth_rank_ic_mean"]) < 1e-12
            assert abs(m_h["orth_rank_ic_t"] - s_h["orth_rank_ic_t"]) < 1e-12
            assert abs(m_h["waist_80pct_orth_ic_mean"] - s_h["waist_80pct_orth_ic_mean"]) < 1e-12


def test_irls_skip_range_zero_copy_equivalence() -> None:
    from research.t0_eval_fixture.track_c_xshe import _fit_l2_logistic_irls

    rng = np.random.default_rng(99)
    x = rng.normal(0.0, 1.0, size=(3000, 10)).astype(np.float32)
    y = (rng.uniform(0.0, 1.0, size=3000) < (1.0 / (1.0 + np.exp(-(-2.5 + 1.1 * x[:, 0] - 0.8 * x[:, 3]))))).astype(np.float64)
    s0, s1 = 1000, 2000
    mask = np.ones(3000, dtype=bool)
    mask[s0:s1] = False
    b0_ref, w_ref = _fit_l2_logistic_irls(x[mask], y[mask], l2_reg=10.0)
    b0_skip, w_skip = _fit_l2_logistic_irls(x, y, l2_reg=10.0, skip_range=(s0, s1))
    assert abs(b0_ref - b0_skip) < 1e-10
    np.testing.assert_allclose(w_ref, w_skip, rtol=1e-10, atol=1e-10)
