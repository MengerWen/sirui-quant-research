"""轨道 B（wenjie 双市）全套单元回归与防错左移 v2 硬门禁测试。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from research.t0_eval_fixture import dev_catalog
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    scan_ast_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    AsymmetricBaselineError,
    BookDepthTable,
    CausalLeakageError,
    SignalEvent,
    TrialLedger,
    _barra_residualize_section,
    assert_individual_vol_scaling,
    assert_symmetric_arm_gating,
    compute_clean_label,
    compute_stock_ex_ante_vol_bp,
    eval_kernel_sha256,
    evaluate_dual_anchor,
)
from research.t0_eval_fixture.factor_factory import evaluate_orthogonal_factor_batch
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_V2_KERNEL_SHA256,
    TRACK_B_SYMMETRIC_GATING,
    PrecomputedFoldAdmissionIndex,
    _MonthlyBucketMedSdCache,
    _barra_residualize_section_fast,
    _build_grid_valid_day_sections,
    _build_market_section_indices,
    _eval_dual_anchor_jobs_parallel,
    _evaluate_dual_with_exact_next_snap,
    _evaluate_orthogonal_factor_batch_fast,
    _ex_ante_fold_admission,
    _fit_predict_fold_models_fast,
    _fit_predict_hazard_lock,
    _fit_predict_ridge_plus_tree,
    _monthly_fold_pava_calibrate_stream,
    _monthly_fold_pava_calibrate_stream_reference,
    _online_pava_calibrate_stream,
    _online_pava_calibrate_stream_reference,
    _precompute_exact_med_sd_by_fold,
    _read_dev_sealed_or_truncate_parquet,
    compute_fast_clean_residuals,
    compute_fast_stock_ex_ante_vol_bp,
)
from research.t0_track_b.panel_v2_schema import (
    CUTOFF_L2_ROW_DTYPE,
    DECISION_CUTOFFS_NS_V2,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    HORIZON_NAMES_V2,
    MINUTE_NS,
    PANEL_V2_ROW_DTYPE,
    PM_AUCTION_NS,
    PM_EXIT_SESS_NS,
    PM_WAKE_MAX_V2_NS,
    SECOND_NS,
    assert_lossless_table_roundtrip,
    binary_to_cutoff_l2_table,
    binary_to_panel_v2_table,
    encode_lossless_zstd3_parquet,
    exit_1m_buy_bit,
    exit_decision_ns_v2,
    exit_next_buy_bit,
    exit_next_sell_bit,
    read_sealed_parquet_bytes,
)


def test_frozen_v2_kernel_sha_and_zero_raw_parquet_ast() -> None:
    assert eval_kernel_sha256() == EXPECTED_V2_KERNEL_SHA256
    track_b_dir = Path(__file__).resolve().parent.parent
    fixture_dir = Path(dev_catalog.__file__).resolve().parent
    assert scan_ast_raw_parquet_violations(fixture_dir) == []
    assert scan_ast_raw_parquet_violations(track_b_dir) == []


def test_panel_v2_and_cutoff_l2_abi_lossless_roundtrip() -> None:
    assert PANEL_V2_ROW_DTYPE.itemsize == 400
    assert CUTOFF_L2_ROW_DTYPE.itemsize == 48
    assert len(DECISION_CUTOFFS_NS_V2) == 18
    assert len(HORIZON_NAMES_V2) == 6
    assert PM_WAKE_MAX_V2_NS <= 895 * MINUTE_NS

    # Verify strict five-timestamp chain t_dec + 60s < exit_decision_ns_v2 for all cutoffs & pm_wake_max
    for t_dec in (*DECISION_CUTOFFS_NS_V2, PM_WAKE_MAX_V2_NS):
        for h in range(6):
            t_ex = exit_decision_ns_v2(t_dec, h)
            assert t_dec + 60 * SECOND_NS < t_ex <= PM_EXIT_SESS_NS < PM_AUCTION_NS

    # Construct 2-row binary PanelRow v2 using bits up to bit 27 in uint32 exit_lock_flags (A9)
    rec = np.zeros(2, dtype=PANEL_V2_ROW_DTYPE)
    rec["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1], DECISION_CUTOFFS_NS_V2[17]]
    rec["max_feature_available_at_ns"] = [DECISION_CUTOFFS_NS_V2[1] - 2 * SECOND_NS, DECISION_CUTOFFS_NS_V2[17] - SECOND_NS]
    rec["entry_next_snap_avail_ns"] = [DECISION_CUTOFFS_NS_V2[1] + 3 * SECOND_NS, DECISION_CUTOFFS_NS_V2[17] + 3 * SECOND_NS]
    rec["code_idx"] = [0, 1]
    rec["market_board"] = [2, 3]
    rec["slot_id"] = [1, 17]
    rec["state_flags"] = [FLAG_BOOK_VALID, FLAG_BOOK_VALID | FLAG_ENTRY_NEXT_BUY_LOCKED]
    rec["exit_lock_flags"] = [exit_1m_buy_bit(5) | exit_next_sell_bit(5), exit_next_buy_bit(0) | (1 << 27)]
    rec["pre_bid1"] = [10.01, 200.10]
    rec["pre_ask1"] = [10.02, 200.20]
    rec["auc_two_seg_divergence_bp"] = [np.nan, -15.25]
    rec["etf_159_broad_rclock_lead_15s_bp"] = [12.5, -8.25]
    rec["entry_buy_sweep_extra_bp"] = [3.75, 0.0]

    codes = ["000001", "300750"]
    tbl = binary_to_panel_v2_table("2024-06-03", codes, rec.tobytes())
    raw_pq = encode_lossless_zstd3_parquet(tbl)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, raw_pq, day="2024-06-03")
    assert assert_lossless_table_roundtrip(tbl, rt) == 0.0

    # CutoffL2Row 48B lossless roundtrip
    l2_rec = np.zeros(2, dtype=CUTOFF_L2_ROW_DTYPE)
    l2_rec["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1], DECISION_CUTOFFS_NS_V2[17]]
    l2_rec["max_l2_available_at_ns"] = [DECISION_CUTOFFS_NS_V2[1] - SECOND_NS, 0]
    l2_rec["code_idx"] = [0, 1]
    l2_rec["slot_id"] = [1, 17]
    l2_rec["valid_mask"] = [1, 0]
    l2_rec["l2_pre60s_parent_order_net_buy_ratio"] = [0.42, np.nan]
    l2_rec["l2_pre60s_cancel_age_lt1s_limit_spoof_share"] = [0.05, np.nan]
    l2_tbl = binary_to_cutoff_l2_table("2024-06-03", codes, l2_rec.tobytes())
    l2_pq = encode_lossless_zstd3_parquet(l2_tbl)
    l2_rt = read_sealed_parquet_bytes(cat, l2_pq, day="2024-06-03")
    assert assert_lossless_table_roundtrip(l2_tbl, l2_rt) == 0.0


def test_fast_stock_ex_ante_vol_matches_frozen_kernel_and_anchors_wakeups() -> None:
    dates = [f"2024-07-{d:02d}" for d in range(1, 16)]
    codes = ["000001", "000002", "300001", "300002", "300750", "002415"]
    rng = np.random.default_rng(7)
    rows_d, rows_c, rows_s, rows_g, rows_y, rows_m = [], [], [], [], [], []
    # Give each stock distinct volatility so cross-stock dispersion is guaranteed
    stock_sigmas = [15.0, 25.0, 45.0, 70.0, 95.0, 130.0]
    for di, d in enumerate(dates):
        for ci, c in enumerate(codes):
            rows_d.append(di)
            rows_c.append(ci)
            rows_s.append(1)
            rows_g.append(True)
            rows_y.append(float(rng.normal(0.0, stock_sigmas[ci])))
            rows_m.append(di)
    # Add a wakeup row on last day anchored to slot 1
    rows_d.append(len(dates) - 1)
    rows_c.append(4)
    rows_s.append(1)
    rows_g.append(False)
    rows_y.append(12.0)
    rows_m.append(len(dates) - 1)

    d_idx = np.array(rows_d, dtype=np.int16)
    c_id = np.array(rows_c, dtype=np.int32)
    s_id = np.array(rows_s, dtype=np.uint8)
    is_g = np.array(rows_g, dtype=bool)
    y_arr = np.array(rows_y, dtype=np.float64)
    m_arr = np.array(rows_m, dtype=np.int32)

    fast_vol = compute_fast_stock_ex_ante_vol_bp(
        day_idx=d_idx, code_id=c_id, slot_id=s_id, is_grid=is_g,
        gross_clean_bp=y_arr, maturity_day_idx=m_arr,
        n_days=len(dates), n_codes=len(codes), n_slots=3,
    )
    # Compare grid rows against frozen eval_kernel.compute_stock_ex_ante_vol_bp
    g_mask = is_g
    ref_vol = compute_stock_ex_ante_vol_bp(
        dates=[dates[i] for i in d_idx[g_mask]],
        codes=[codes[i] for i in c_id[g_mask]],
        gross_clean_bp=y_arr[g_mask],
        maturity_dates=[dates[i] for i in m_arr[g_mask]],
        slot_keys=["slot_1"] * int(g_mask.sum()),
    )
    assert np.max(np.abs(fast_vol[g_mask] - ref_vol)) < 1e-10
    # Wakeup row strictly matches its (day, code, slot_1) grid anchor!
    last_grid_idx = np.flatnonzero(g_mask & (d_idx == len(dates) - 1) & (c_id == 4))[0]
    assert fast_vol[-1] == fast_vol[last_grid_idx]
    assert_individual_vol_scaling(fast_vol[d_idx == len(dates) - 1], ["last_day"] * int(np.sum(d_idx == len(dates) - 1)))


def test_causal_next_snap_taker_zero_double_counting_and_lock_handling() -> None:
    book = BookDepthTable.from_mapping({"00": {"09:35": 25.0}, "300": {"09:35": 35.0}})
    t_dec = DECISION_CUTOFFS_NS_V2[1]
    t_ex = exit_decision_ns_v2(t_dec, 1)  # +5m
    # Unlocked buy: next_snap ask1=10.00, exit next_bid1=10.10 (+100 bp), entry_sweep=4 bp, exit_sweep=3 bp -> net = 100 - 6.8 - 7 = 86.2 bp!
    ev_ok = SignalEvent(
        date="2024-07-01", code="000001", side="buy", score=50.0,
        max_feature_available_at_ns=t_dec - SECOND_NS,
        decision_at_ns=t_dec,
        exec_window_start_ns=t_dec + 1, exec_window_end_ns=t_dec + 60 * SECOND_NS,
        exit_decision_at_ns=t_ex,
        pre_bid1=9.99, pre_ask1=10.00, prior_20d_3m_turnover_median_rmb=2_000_000.0,
        pre_halted=False, board="00",
        exit_bid1=10.10, exit_ask1=10.11, exit_halted=False,
        next_snap_avail_ns=t_dec + 3 * SECOND_NS,
        next_snap_bid1=9.99, next_snap_ask1=10.00, next_snap_locked=False,
        entry_book_sweep_extra_bp=4.0, exit_book_sweep_extra_bp=3.0,
    )
    # Entry locked (<100k RMB depth) -> MUST increment blocked_entry_lock_count (never silent fallback!)
    ev_locked = SignalEvent(
        date="2024-07-02", code="000001", side="buy", score=50.0,
        max_feature_available_at_ns=t_dec - SECOND_NS,
        decision_at_ns=t_dec,
        exec_window_start_ns=t_dec + 1, exec_window_end_ns=t_dec + 60 * SECOND_NS,
        exit_decision_at_ns=t_ex,
        pre_bid1=9.99, pre_ask1=10.00, prior_20d_3m_turnover_median_rmb=2_000_000.0,
        pre_halted=False, board="00",
        exit_bid1=10.10, exit_ask1=10.11, exit_halted=False,
        next_snap_avail_ns=t_dec + 3 * SECOND_NS,
        next_snap_bid1=0.0, next_snap_ask1=0.0, next_snap_locked=True,
        entry_book_sweep_extra_bp=0.0, exit_book_sweep_extra_bp=0.0,
    )
    rep = _evaluate_dual_with_exact_next_snap(
        events_standard=[ev_ok, ev_locked],
        events_next_snap=[ev_ok, ev_locked],
        oof_dates=("2024-07-01", "2024-07-02"),
        book_depth=book,
        position_mode="stage2_unit",
    )
    assert rep.causal_next_snap_taker is not None
    assert rep.causal_next_snap_taker.filled_trades == 1
    assert rep.causal_next_snap_taker.blocked_entry_lock_count == 1
    assert abs(rep.causal_next_snap_taker.daily_net_bp[0] - (100.0 - 6.8 - 7.0)) < 1e-6


def test_ex_ante_fold_admission_zero_future_leak_and_trial_ledger_counts(tmp_path: Path) -> None:
    # Build synthetic dataset where candidate col 0 is pure noise in train (days 0..19) and strong signal ONLY in test (days 20..24)
    rng = np.random.default_rng(123)
    n_days, n_stocks = 25, 40
    days_str = [f"2024-06-{d+1:02d}" for d in range(25)]
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), n_stocks)
    slot_id = np.ones(len(day_idx), dtype=np.uint8)
    is_grid = np.ones(len(day_idx), dtype=bool)
    base_X = rng.normal(0.0, 1.0, size=(len(day_idx), 3))
    y_res = rng.normal(0.0, 50.0, size=len(day_idx))
    cand_X = rng.normal(0.0, 1.0, size=(len(day_idx), 2))
    # Col 1 is true signal in train; Col 0 ONLY leaks in test (day >= 20)
    cand_X[day_idx < 20, 1] = y_res[day_idx < 20] * 0.05 + rng.normal(0.0, 0.3, size=int(np.sum(day_idx < 20)))
    cand_X[day_idx >= 20, 0] = y_res[day_idx >= 20] * 10.0

    admitted, detail = _ex_ante_fold_admission(
        day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
        train_mask=(day_idx < 20), base_X=base_X, cand_X=cand_X,
        cand_names=["future_only_col", "true_ex_ante_col"],
        y_resid=y_res, train_days_str=days_str,
    )
    assert "future_only_col" not in admitted
    assert "true_ex_ante_col" in admitted
    assert detail["last_train_day"] == days_str[19]

    # Symmetric gating rejects mismatch
    assert_symmetric_arm_gating(TRACK_B_SYMMETRIC_GATING, dict(TRACK_B_SYMMETRIC_GATING), varied_dimension="features")
    bad_g = dict(TRACK_B_SYMMETRIC_GATING, min_net_edge_bp=5.0)
    with pytest.raises(AsymmetricBaselineError):
        assert_symmetric_arm_gating(TRACK_B_SYMMETRIC_GATING, bad_g, varied_dimension="features")

    # TrialLedger honest increments: XSHE 4 -> 5, XSHG 1 -> 2
    tl_sz = TrialLedger(tmp_path / "tl_xshe.json", market="XSHE", initial_inherited_trials=4)
    assert tl_sz.trial_count == 4
    tl_sz.record_wave(
        wave_id="w_test_sz", hypothesis_family="fam_sz",
        neutral_hac={"n_days": 308, "mean_delta_bp": 1.0, "se_bp": 0.3, "t_stat": 3.3, "ci95_low_bp": 0.41},
        scope_expanded=True, metric_aggregation="daily_total",
    )
    assert tl_sz.trial_count == 5

    tl_sh = TrialLedger(tmp_path / "tl_xshg.json", market="XSHG", initial_inherited_trials=1)
    assert tl_sh.trial_count == 1
    tl_sh.record_wave(
        wave_id="w_test_sh", hypothesis_family="fam_sh",
        neutral_hac={"n_days": 308, "mean_delta_bp": 0.5, "se_bp": 0.2, "t_stat": 2.5, "ci95_low_bp": 0.1},
        scope_expanded=False, metric_aggregation="daily_total",
    )
    assert tl_sh.trial_count == 2
    assert_zero_security_codes(tl_sz.to_dict())
    assert_zero_security_codes(tl_sh.to_dict())


def test_fwl_barra_residualize_and_fast_clean_residuals_match_frozen_kernel() -> None:
    rng = np.random.default_rng(2026)
    # 覆盖多行业、稀有行业(cnt<3)、NaN 市值、常量市值及共线市值等全部边界情形
    for n, ind_mode, mcap_mode in (
        (120, "normal", "normal"),
        (60, "rare", "nan"),
        (35, "single", "normal"),
        (80, "normal", "const"),
        (80, "normal", "collinear"),
        (8, "normal", "normal"),
    ):
        y = rng.normal(0.0, 45.0, size=n)
        if ind_mode == "normal":
            ind = rng.integers(0, 6, size=n, dtype=np.int16)
        elif ind_mode == "rare":
            ind = rng.integers(0, 4, size=n, dtype=np.int16)
            ind[:2] = 9  # 稀有行业 cnt=2 < 3
            ind[2] = 10  # 稀有行业 cnt=1 < 3
        else:
            ind = np.zeros(n, dtype=np.int16)

        if mcap_mode == "normal":
            mcap = rng.normal(15.0, 1.5, size=n)
        elif mcap_mode == "nan":
            mcap = rng.normal(15.0, 1.5, size=n)
            mcap[::7] = np.nan
        elif mcap_mode == "const":
            mcap = np.full(n, 15.0)
        else:
            # 市值与行业指示完全共线，测试 rcond 秩截断等价性
            mcap = ind.astype(np.float64) * 2.0 + 10.0

        ref = _barra_residualize_section(y, mcap, ind)
        fast = _barra_residualize_section_fast(y, mcap, ind)
        assert np.max(np.abs(fast - ref)) < 1e-12

    # 全流程对比 compute_fast_clean_residuals vs frozen eval_kernel.compute_clean_label（含跨日 F5 延迟成熟）
    n_days, n_stocks = 18, 25
    days = [f"2024-07-{d + 1:02d}" for d in range(n_days)]
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), n_stocks)
    slot_id = np.zeros(len(day_idx), dtype=np.uint8)
    is_grid = np.ones(len(day_idx), dtype=bool)
    ind_id = np.tile(np.arange(n_stocks, dtype=np.int16) % 4, n_days)
    log_mcap = rng.normal(16.0, 1.2, size=len(day_idx))
    eb = rng.uniform(10.0, 50.0, size=len(day_idx))
    ea = eb + 0.02
    emid = 0.5 * (eb + ea)
    gross = rng.normal(0.0, 40.0, size=len(day_idx))
    xb = emid * (1.0 + gross / 1e4) - 0.01
    xa = xb + 0.02
    mat_idx = day_idx.astype(np.int32).copy()
    # 模拟若干行锁死至 +2 日成熟
    def_rows = np.array([3, 29, 77, 150], dtype=np.int64)
    mat_idx[def_rows] = np.minimum(day_idx[def_rows] + 2, n_days - 1)
    xb_in = xb.copy()
    xa_in = xa.copy()
    f5_px = emid * (1.0 + gross / 1e4)
    f5_mat = [days[int(m)] for m in mat_idx]
    xb_in[def_rows] = 0.0
    xa_in[def_rows] = 0.0

    ref_lbl = compute_clean_label(
        dates=[days[i] for i in day_idx],
        entry_bid1=eb, entry_ask1=ea,
        exit_bid1=xb_in, exit_ask1=xa_in,
        side="buy",
        slot_keys=["s0"] * len(day_idx),
        industry_codes=ind_id,
        log_mcap=log_mcap,
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
    )
    sec_map, _ = _build_market_section_indices(
        day_idx=day_idx, slot_id=slot_id, is_grid=is_grid, n_days=n_days, n_slots=1,
    )
    f_res, f_vol, f_std = compute_fast_clean_residuals(
        day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
        gross_clean_bp=ref_lbl.gross_clean_bp, maturity_day_idx=mat_idx,
        industry_id=ind_id, log_mcap=log_mcap,
        n_days=n_days, n_slots=1, precomputed_sections=sec_map,
    )
    assert np.max(np.abs(f_res - ref_lbl.residual_bp)) < 1e-12
    assert np.max(np.abs(f_vol - ref_lbl.hist20d_slot_vol_bp)) < 1e-12
    assert np.max(np.abs(f_std - ref_lbl.standardized_label)) < 1e-12


def test_precomputed_fold_admission_matches_reference_with_cross_fold_f5() -> None:
    """严格断言加速版 PrecomputedFoldAdmissionIndex 在含跨折 F5 未成熟样本的多月折上与参考口逐位一致 (atol <= 1e-12)。"""
    rng = np.random.default_rng(777)
    n_days, n_slots, n_stocks = 45, 3, 32
    days = [f"2024-{(6 + d // 15):02d}-{(d % 15) + 1:02d}" for d in range(n_days)]
    rows_d, rows_s, rows_g = [], [], []
    for d in range(n_days):
        for s in range(n_slots):
            for _ in range(n_stocks):
                rows_d.append(d)
                rows_s.append(s)
                rows_g.append(True)
        # 每日额外加 4 条唤醒行，验证仅网格行参与准入
        for _ in range(4):
            rows_d.append(d)
            rows_s.append(1)
            rows_g.append(False)

    n = len(rows_d)
    day_idx = np.array(rows_d, dtype=np.int16)
    slot_id = np.array(rows_s, dtype=np.uint8)
    is_grid = np.array(rows_g, dtype=bool)
    base_valid = np.ones(n, dtype=bool)
    base_valid[::37] = False  # 模拟停牌/ST 剔除

    base_X = rng.normal(0.0, 1.0, size=(n, 5)).astype(np.float32)
    base_X[::29, 2] = np.nan
    y_res = rng.normal(0.0, 35.0, size=n)

    # 6 个候选列：真信号、含 NaN 信号（共享 NaN 掩码）、纯噪声、极低覆盖率、跨折未成熟 F5 投毒列、仅未来有效列
    cand_names = ("sig_full", "sig_nan_a", "sig_nan_b", "noise", "low_cov", "f5_cross_fold_poison")
    cand_X = rng.normal(0.0, 1.0, size=(n, len(cand_names))).astype(np.float32)
    cand_X[:, 0] = (0.04 * y_res + rng.normal(0.0, 0.5, size=n)).astype(np.float32)
    nan_m = rng.random(n) < 0.25
    cand_X[:, 1] = (0.035 * y_res + rng.normal(0.0, 0.5, size=n)).astype(np.float32)
    cand_X[:, 2] = (-0.03 * y_res + rng.normal(0.0, 0.5, size=n)).astype(np.float32)
    cand_X[nan_m, 1] = np.nan
    cand_X[nan_m, 2] = np.nan
    cand_X[:, 4] = np.nan
    cand_X[:10, 4] = 1.0

    # 构造跨折未成熟 F5 样本（含永久停牌/退市 open 样本 mat_day==n_days 验证绝不击穿缓存！）
    mat_day = day_idx.astype(np.int32).copy()
    cross_1 = (day_idx == 14) & ((np.arange(n) % 3) == 0)
    cross_2 = (day_idx == 13)  # 整天都未在 fd=15 成熟！
    cross_3 = (day_idx == 29) & ((np.arange(n) % 2) == 0)
    perm_open = (np.arange(n) % 31) == 0  # 每天每个截面都混入 1 只永久停牌/退市股 (mat_day == n_days)！
    mat_day[cross_1] = 17
    mat_day[cross_2] = 18
    mat_day[cross_3] = 33
    mat_day[perm_open] = n_days
    # 在未成熟行与永久停牌行注入强相关，验证零泄漏与零缓存击穿
    cand_X[cross_1 | cross_2 | cross_3 | perm_open, 5] = (y_res[cross_1 | cross_2 | cross_3 | perm_open] * 5.0).astype(np.float32)

    day_all_rows, day_slot_rows = _build_grid_valid_day_sections(
        day_idx=day_idx, slot_id=slot_id, base_grid_valid=(is_grid & base_valid),
        n_days=n_days, n_slots=n_slots,
    )
    fold_fds = (15, 22, 30, 40)
    idx_fast = PrecomputedFoldAdmissionIndex(
        day_all_rows=day_all_rows,
        day_slot_rows=day_slot_rows,
        mat_day_both=mat_day,
        base_X=np.asfortranarray(base_X),
        cand_X=np.asfortranarray(cand_X),
        cand_names=cand_names,
        y_resid=y_res,
        train_days_str=days,
        fold_first_day_indices=fold_fds,
        n_workers=4,
    )
    # 断言绝大多数截面命中 O(1) 静态缓存（即便每天每截面都有 perm_open 退市股！）
    assert idx_fast.open_rows_filtered > 0
    assert idx_fast.static_sections_computed > idx_fast.dynamic_sections_computed * 5

    for fd in fold_fds:
        tr_mask = (day_idx < fd) & (mat_day < fd) & base_valid
        adm_ref, det_ref = _ex_ante_fold_admission(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
            train_mask=tr_mask, base_X=base_X, cand_X=cand_X,
            cand_names=cand_names, y_resid=y_res, train_days_str=days,
        )
        adm_fast, det_fast = idx_fast.admit_fold(fd)

        assert adm_fast == adm_ref
        assert det_fast["n_train_rows"] == det_ref["n_train_rows"]
        assert det_fast["n_train_days"] == det_ref["n_train_days"]
        assert det_fast["first_train_day"] == det_ref["first_train_day"]
        assert det_fast["last_train_day"] == det_ref["last_train_day"]
        for cname in cand_names:
            cr = det_ref["candidates"][cname]
            cf = det_fast["candidates"][cname]
            assert cf["admitted"] == cr["admitted"]
            assert cf.get("reason") == cr.get("reason")
            for k_f in ("coverage", "orth_ic_mean", "orth_ic_t", "p_value", "fdr_q_value"):
                assert abs(float(cf[k_f]) - float(cr[k_f])) < 1e-12
    assert idx_fast.admit_cache_hit_folds == len(fold_fds)
    assert idx_fast.admit_fallback_folds == 0


def test_block_sorted_online_pava_matches_reference_exact() -> None:
    """验证块有序 IEEE-754 精确分位在线 PAVA 与参考口完全等价 (atol <= 1e-12)，覆盖 0.0/-0.0/重复值/跨日 F5/双体制。"""
    rng = np.random.default_rng(20261223)
    n_days = 35
    rows_per_day = 80
    n = n_days * rows_per_day
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), rows_per_day)
    is_grid = rng.random(n) > 0.25
    oof_mask = day_idx >= 10
    mat_day = day_idx.astype(np.int32).copy()
    delayed = rng.random(n) < 0.08
    mat_day[delayed] = np.minimum(day_idx[delayed] + rng.integers(1, 5, size=int(delayed.sum())), n_days + 2)

    raw_score = rng.normal(0.0, 1.2, size=n)
    # 模拟 pre-OOF 全 0.0、少量 -0.0、重复极值与 NaN
    raw_score[~oof_mask] = 0.0
    raw_score[::53] = -0.0
    raw_score[::41] = 0.5
    raw_score[::97] = np.nan
    y_std = 0.3 * np.nan_to_num(raw_score, nan=0.0) + rng.normal(0.0, 1.0, size=n)

    ref = _online_pava_calibrate_stream_reference(
        day_idx=day_idx, maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_score, y_std=y_std, oof_mask=oof_mask, n_days=n_days,
    )
    fast = _online_pava_calibrate_stream(
        day_idx=day_idx, maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_score, y_std=y_std, oof_mask=oof_mask, n_days=n_days,
    )
    assert np.max(np.abs(fast - ref)) < 1e-12


def test_fast_fold_models_match_reference_and_parallel_determinism() -> None:
    """验证低内存分块正规方程+共享标准化单折模型与原独立调用逐位等价，且多线程并发执行完全确定。"""
    rng = np.random.default_rng(999)
    n_tr, n_te = 1200, 300
    n_tot = n_tr + n_te
    base_X = rng.normal(0.0, 1.0, size=(n_tot, 8)).astype(np.float32)
    base_X[::23, 3] = np.nan
    cand_X = rng.normal(0.0, 1.0, size=(n_tot, 4)).astype(np.float32)
    cand_X[::19, 1] = np.nan
    haz_extra = rng.normal(0.0, 1.0, size=(n_tot, 3)).astype(np.float32)
    haz_base_idx = (0, 2, 5)
    adm_idx = (0, 2)

    y_std = (0.4 * np.nan_to_num(base_X[:, 0]) + 0.3 * np.nan_to_num(cand_X[:, 0]) + rng.normal(0.0, 1.0, size=n_tot)).astype(np.float64)
    buy_f5 = (base_X[:, 0] + haz_extra[:, 0] + rng.normal(0.0, 1.5, size=n_tot)) > 1.8
    sell_f5 = (-base_X[:, 2] + haz_extra[:, 1] + rng.normal(0.0, 1.5, size=n_tot)) > 1.8
    buy_gross = rng.normal(-15.0, 60.0, size=n_tot)
    sell_gross = rng.normal(-15.0, 60.0, size=n_tot)
    tr_idx = np.arange(n_tr, dtype=np.int64)
    te_idx = np.arange(n_tr, n_tot, dtype=np.int64)

    # 强制 chunk_rows=173 且使用 Fortran 列主序矩阵充分覆盖多块累加与列主序快速路径
    p0_f, p1_f, pb0_f, ps0_f, pb1_f, ps1_f, lb_f, ls_f = _fit_predict_fold_models_fast(
        base_X=np.asfortranarray(base_X), cand_X=np.asfortranarray(cand_X), haz_extra_X=np.asfortranarray(haz_extra),
        haz_base_idx=haz_base_idx, adm_idx=adm_idx,
        tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
        buy_f5_def=buy_f5, sell_f5_def=sell_f5,
        buy_gross_bp=buy_gross, sell_gross_bp=sell_gross,
        chunk_rows=173,
    )

    p0_r = _fit_predict_ridge_plus_tree(base_X[tr_idx], y_std[tr_idx], base_X[te_idx])
    p1_r = _fit_predict_ridge_plus_tree(
        np.hstack([base_X[tr_idx], cand_X[tr_idx][:, adm_idx]]),
        y_std[tr_idx],
        np.hstack([base_X[te_idx], cand_X[te_idx][:, adm_idx]]),
    )
    haz_base_full = np.hstack([base_X[:, list(haz_base_idx)], haz_extra])
    pb0_r, lb_r = _fit_predict_hazard_lock(haz_base_full[tr_idx], buy_f5[tr_idx], buy_gross[tr_idx], haz_base_full[te_idx])
    ps0_r, ls_r = _fit_predict_hazard_lock(haz_base_full[tr_idx], sell_f5[tr_idx], sell_gross[tr_idx], haz_base_full[te_idx])
    hb1_tr = np.hstack([haz_base_full[tr_idx], cand_X[tr_idx][:, adm_idx]])
    hb1_te = np.hstack([haz_base_full[te_idx], cand_X[te_idx][:, adm_idx]])
    pb1_r, _ = _fit_predict_hazard_lock(hb1_tr, buy_f5[tr_idx], buy_gross[tr_idx], hb1_te)
    ps1_r, _ = _fit_predict_hazard_lock(hb1_tr, sell_f5[tr_idx], sell_gross[tr_idx], hb1_te)

    assert np.max(np.abs(p0_f - p0_r)) < 1e-11
    assert np.max(np.abs(p1_f - p1_r)) < 1e-11
    assert np.max(np.abs(pb0_f - pb0_r)) < 1e-12
    assert np.max(np.abs(ps0_f - ps0_r)) < 1e-12
    assert np.max(np.abs(pb1_f - pb1_r)) < 1e-12
    assert np.max(np.abs(ps1_f - ps1_r)) < 1e-12
    assert abs(lb_f - lb_r) < 1e-12
    assert abs(ls_f - ls_r) < 1e-12

    # 校验 2 并发线程与 1 串行线程输出完全一致
    def _run_once(_: int) -> np.ndarray:
        out = _fit_predict_fold_models_fast(
            base_X=base_X, cand_X=cand_X, haz_extra_X=haz_extra,
            haz_base_idx=haz_base_idx, adm_idx=adm_idx,
            tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
            buy_f5_def=buy_f5, sell_f5_def=sell_f5,
            buy_gross_bp=buy_gross, sell_gross_bp=sell_gross,
            chunk_rows=173,
        )
        return out[1]

    seq_res = [_run_once(i) for i in range(4)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        par_res = list(pool.map(_run_once, range(4)))
    for a, b in zip(seq_res, par_res):
        assert np.array_equal(a, b)


def test_fast_orthogonal_factor_batch_matches_frozen_factor_factory_exact() -> None:
    """验证高速 _evaluate_orthogonal_factor_batch_fast 与冻结 factor_factory.evaluate_orthogonal_factor_batch 全字段等价 (atol <= 1e-12)。"""
    rng = np.random.default_rng(31415)
    n_days, n_slots, n_stocks = 12, 3, 35
    days = [f"2024-07-{d + 1:02d}" for d in range(n_days)]
    slot_names = ("09:35", "10:35", "14:45")
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), n_slots * n_stocks)
    slot_id = np.tile(np.repeat(np.arange(n_slots, dtype=np.uint8), n_stocks), n_days)
    n = len(day_idx)
    dec_ns = np.full(n, DECISION_CUTOFFS_NS_V2[1], dtype=np.int64)
    avail_ns = dec_ns - SECOND_NS
    base_X = rng.normal(0.0, 1.0, size=(n, 5))
    base_X[::31, 1] = np.nan
    y3 = rng.normal(0.0, 30.0, size=n)
    y5 = 0.6 * y3 + rng.normal(0.0, 25.0, size=n)
    half_sp = rng.uniform(5.0, 20.0, size=n)
    liq = rng.uniform(2e5, 5e6, size=n)
    locks = rng.random(n) < 0.08

    f_full = 0.05 * y5 + rng.normal(0.0, 0.7, size=n)
    f_nan_a = -0.04 * y3 + rng.normal(0.0, 0.7, size=n)
    f_nan_b = rng.normal(0.0, 1.0, size=n)
    nan_m = rng.random(n) < 0.2
    f_nan_a[nan_m] = np.nan
    f_nan_b[nan_m] = np.nan

    cands = {"f_full": f_full, "f_nan_a": f_nan_a, "f_nan_b": f_nan_b}
    y_by_h = {"3m": y3, "5m": y5}

    ref = evaluate_orthogonal_factor_batch(
        dates=np.array([days[d] for d in day_idx], dtype=object),
        slot_keys=np.array([slot_names[s] for s in slot_id], dtype=object),
        feature_available_at_ns=avail_ns,
        decision_at_ns=dec_ns,
        candidate_factors=cands,
        clean_residual_bp_by_horizon=y_by_h,
        arrival_half_spread_bp=half_sp,
        prior_liquidity_rmb=liq,
        base_factors=base_X,
        f5_lock_flags=locks,
        oof_dates=days,
    )
    fast = _evaluate_orthogonal_factor_batch_fast(
        day_idx=day_idx,
        slot_id=slot_id,
        days=days,
        feature_available_at_ns=avail_ns,
        decision_at_ns=dec_ns,
        candidate_factors=cands,
        clean_residual_bp_by_horizon=y_by_h,
        arrival_half_spread_bp=half_sp,
        prior_liquidity_rmb=liq,
        base_factors=base_X,
        f5_lock_flags=locks,
        oof_dates=days,
    )
    assert fast["admitted_orthogonal_factors"] == ref["admitted_orthogonal_factors"]
    for fname in cands:
        rf = ref["factors"][fname]
        ff = fast["factors"][fname]
        assert ff["natural_speed_class"] == rf["natural_speed_class"]
        assert ff["peak_horizon"] == rf["peak_horizon"]
        assert ff["recommended_anchor"] == rf["recommended_anchor"]
        assert abs(ff["coverage_rate"] - rf["coverage_rate"]) < 1e-12
        assert abs(ff["fdr_q_value_peak"] - rf["fdr_q_value_peak"]) < 1e-12
        assert abs(ff["lock_hazard_auc_mean"] - rf["lock_hazard_auc_mean"]) < 1e-12
        assert abs(ff["lock_top_decile_lift"] - rf["lock_top_decile_lift"]) < 1e-12
        for h in y_by_h:
            for k in (
                "raw_rank_ic_mean", "raw_rank_ic_t", "orth_rank_ic_mean", "orth_rank_ic_t",
                "orth_rank_ic_p", "waist_80pct_orth_ic_mean", "waist_80pct_orth_ic_t",
                "top10pct_buy_gross_bp", "top10pct_sell_gross_bp", "arrival_half_spread_bp",
                "buy_besm", "sell_besm",
            ):
                assert abs(float(ff["by_horizon"][h][k]) - float(rf["by_horizon"][h][k])) < 1e-12


def test_precompute_exact_med_sd_by_fold_matches_reference_exact() -> None:
    """严格断言 32 位保序月桶中位数 + 平移双精度方差预计算在含 NaN/-0.0/重复值/跨折排除行下与 np.nanmedian+np.std 逐位等价。"""
    rng = np.random.default_rng(202612)
    n_days, rows_per_day = 40, 90
    n = n_days * rows_per_day
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), rows_per_day)
    base_valid = np.ones(n, dtype=bool)
    base_valid[::29] = False
    mat_day = day_idx.astype(np.int32).copy()
    mat_day[::17] = np.minimum(day_idx[::17] + 6, n_days + 1)

    X = rng.normal(12.5, 4.2, size=(n, 6)).astype(np.float32)
    X[::11, 1] = np.nan
    X[:, 2] = np.nan  # 全 NaN 列边界
    X[::5, 3] = 0.0
    X[::13, 3] = -0.0
    X[:, 4] = 3.25  # 常量列边界
    X[::7, 5] = -100.5  # 负重复值边界

    fold_fds = [12, 20, 28, 36]
    buckets: list[np.ndarray] = []
    prev_fd = -1
    for fd in fold_fds:
        bm = (day_idx < fd) & base_valid if prev_fd < 0 else (day_idx >= prev_fd) & (day_idx < fd) & base_valid
        buckets.append(np.flatnonzero(bm))
        prev_fd = fd
    excl_by_fold = [np.flatnonzero((day_idx < fd) & base_valid & (mat_day >= fd)) for fd in fold_fds]

    med_fast, sd_fast = _precompute_exact_med_sd_by_fold(X, buckets, excl_by_fold, n_workers=4)
    for kf, fd in enumerate(fold_fds):
        tr_idx = np.flatnonzero((day_idx < fd) & base_valid & (mat_day < fd))
        X_tr = X[tr_idx]
        med_ref = np.nanmedian(X_tr, axis=0)
        med_ref = np.where(np.isfinite(med_ref), med_ref, 0.0).astype(np.float64)
        Xt = np.where(np.isfinite(X_tr), X_tr, med_ref).astype(np.float64)
        sd_ref = np.std(Xt, axis=0)
        sd_ref = np.where(sd_ref > 1e-8, sd_ref, 1.0)
        assert np.max(np.abs(med_fast[kf] - med_ref)) < 1e-12
        assert np.max(np.abs(sd_fast[kf] - sd_ref)) < 1e-11


def test_monthly_fold_pava_zero_leak_and_cross_fold_f5_truncation() -> None:
    """验证按月折分 grid/wakeup 因果 PAVA：首月透传、零未来月泄漏、严格截断跨折未成熟 F5 样本与双体制隔离。"""
    rng = np.random.default_rng(8888)
    n_days, rows_per_day = 50, 60
    n = n_days * rows_per_day
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), rows_per_day)
    # day 0..9 为预热期 (oof_mask=False)，day 10..49 拆成 4 个 OOF 月 (ym=0,1,2,3)
    oof_mask = day_idx >= 10
    row_ym_id = np.where(oof_mask, (day_idx - 10) // 10, -1).astype(np.int16)
    month_pairs = [(0, 10), (1, 20), (2, 30), (3, 40)]
    is_grid = (np.arange(n) % 4) != 0
    mat_day = day_idx.astype(np.int32).copy()
    # 构造一批在 ym=0 (day 18) 建仓但到 day 25 (>= fd=20) 才成熟的跨折 F5 样本
    cross_f5 = (day_idx == 18) & is_grid
    mat_day[cross_f5] = 25

    raw_score = rng.normal(0.0, 1.0, size=n)
    raw_score[~oof_mask] = 0.0
    y_std = 0.4 * raw_score + rng.normal(0.0, 0.8, size=n)

    cal_base = _monthly_fold_pava_calibrate_stream(
        day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_pairs,
        maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_score, y_std=y_std, oof_mask=oof_mask,
    )
    # 1. 首月 (ym=0) 历史不足 min_history，原样透传 raw_score（不被预热期 0.0 坍缩）
    m0 = row_ym_id == 0
    assert np.array_equal(cal_base[m0], raw_score[m0])

    # 2. 投毒跨折未成熟 F5 样本与未来月 (ym>=1) 的 y_std，断言 ym=1 校准结果精确零变化！
    y_poison = y_std.copy()
    y_poison[cross_f5] = 1e6
    y_poison[row_ym_id >= 1] = -1e6
    cal_poison = _monthly_fold_pava_calibrate_stream(
        day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_pairs,
        maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_score, y_std=y_poison, oof_mask=oof_mask,
    )
    assert np.max(np.abs(cal_poison[row_ym_id == 1] - cal_base[row_ym_id == 1])) == 0.0

    # 3. 投毒 wakeup 体制历史 y_std，断言 grid 体制校准结果精确零变化（双体制严格隔离）
    y_wake_poison = y_std.copy()
    y_wake_poison[~is_grid] = 1e5
    cal_wp = _monthly_fold_pava_calibrate_stream(
        day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_pairs,
        maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_score, y_std=y_wake_poison, oof_mask=oof_mask,
    )
    assert np.max(np.abs(cal_wp[is_grid] - cal_base[is_grid])) == 0.0

    # 4. 严格断言高速按月分块排序 PAVA 与朴素 np.quantile 参考口逐位等价（含重复值、-0.0、跨折 F5 延迟成熟）
    raw_tied = raw_score.copy()
    raw_tied[::13] = 0.0
    raw_tied[::17] = -0.0
    raw_tied[::23] = 0.75
    cal_fast_t = _monthly_fold_pava_calibrate_stream(
        day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_pairs,
        maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_tied, y_std=y_std, oof_mask=oof_mask,
    )
    cal_ref_t = _monthly_fold_pava_calibrate_stream_reference(
        day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_pairs,
        maturity_day_idx=mat_day, is_grid=is_grid,
        raw_score=raw_tied, y_std=y_std, oof_mask=oof_mask,
    )
    assert np.max(np.abs(cal_fast_t - cal_ref_t)) < 1e-11


def test_inplace_chunked_fold_models_and_static_cache_exact_equivalence() -> None:
    """验证 L3 就地分块 Ridge+浅树+Hazard 单遍测试打分 (chunk_rows=173) 与 _MonthlyBucketMedSdCache 跨期限复用的严格等价性。"""
    rng = np.random.default_rng(20261223)
    n_tr, n_te = 900, 350
    n = n_tr + n_te
    base_X = rng.normal(0.0, 1.5, size=(n, 8)).astype(np.float32)
    cand_X = rng.normal(1.0, 2.0, size=(n, 5)).astype(np.float32)
    haz_extra_X = rng.normal(-0.5, 1.0, size=(n, 3)).astype(np.float32)
    base_X[::19, 2] = np.nan
    cand_X[::17, 1] = np.nan
    haz_extra_X[::23, 0] = np.nan

    tr_idx = np.arange(n_tr, dtype=np.int64)
    te_idx = np.arange(n_tr, n, dtype=np.int64)
    y_std = 0.3 * np.nan_to_num(base_X[:, 0]) - 0.25 * np.nan_to_num(cand_X[:, 1]) + rng.normal(0.0, 0.7, size=n)
    buy_f5 = rng.random(n) < 0.08
    sell_f5 = rng.random(n) < 0.07
    buy_gbp = rng.normal(0.0, 45.0, size=n)
    sell_gbp = rng.normal(0.0, 45.0, size=n)

    # 跨期限缓存复用测试（两个不同 excl_by_fold）
    buckets = [tr_idx[:450], tr_idx[450:]]
    excl_h1 = [np.array([], dtype=np.int64), np.array([10, 25, 100], dtype=np.int64)]
    excl_h2 = [np.array([5], dtype=np.int64), np.array([10, 25, 449, 899], dtype=np.int64)]
    cache_b = _MonthlyBucketMedSdCache(base_X, buckets, n_workers=4)
    mb1, sb1 = cache_b.query_by_excl(base_X, excl_h1, n_workers=4)
    mb2, sb2 = cache_b.query_by_excl(base_X, excl_h2, n_workers=4)
    mb1_ref, sb1_ref = _precompute_exact_med_sd_by_fold(base_X, buckets, excl_h1, n_workers=1)
    mb2_ref, sb2_ref = _precompute_exact_med_sd_by_fold(base_X, buckets, excl_h2, n_workers=1)
    assert np.max(np.abs(mb1 - mb1_ref)) == 0.0
    assert np.max(np.abs(sb1 - sb1_ref)) < 1e-12
    assert np.max(np.abs(mb2 - mb2_ref)) == 0.0
    assert np.max(np.abs(sb2 - sb2_ref)) < 1e-12

    adm_idx = [1, 3, 4]
    haz_base_idx = (0, 2, 4)
    p0, p1, pb0_b, pb0_s, pb1_b, pb1_s, lb, ls = _fit_predict_fold_models_fast(
        base_X=base_X, cand_X=cand_X, haz_extra_X=haz_extra_X,
        haz_base_idx=haz_base_idx, adm_idx=adm_idx,
        tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
        buy_f5_def=buy_f5, sell_f5_def=sell_f5,
        buy_gross_bp=buy_gbp, sell_gross_bp=sell_gbp,
        chunk_rows=173,
    )
    p0_ref = _fit_predict_ridge_plus_tree(base_X[tr_idx], y_std[tr_idx], base_X[te_idx])
    p1_ref = _fit_predict_ridge_plus_tree(
        np.hstack([base_X[tr_idx], cand_X[tr_idx][:, adm_idx]]),
        y_std[tr_idx],
        np.hstack([base_X[te_idx], cand_X[te_idx][:, adm_idx]]),
    )
    hz0_tr = np.hstack([base_X[tr_idx][:, list(haz_base_idx)], haz_extra_X[tr_idx]])
    hz0_te = np.hstack([base_X[te_idx][:, list(haz_base_idx)], haz_extra_X[te_idx]])
    pb0_b_ref, lb_ref = _fit_predict_hazard_lock(hz0_tr, buy_f5[tr_idx], buy_gbp[tr_idx], hz0_te)
    pb0_s_ref, ls_ref = _fit_predict_hazard_lock(hz0_tr, sell_f5[tr_idx], sell_gbp[tr_idx], hz0_te)
    hz1_tr = np.hstack([hz0_tr, cand_X[tr_idx][:, adm_idx]])
    hz1_te = np.hstack([hz0_te, cand_X[te_idx][:, adm_idx]])
    pb1_b_ref, _ = _fit_predict_hazard_lock(hz1_tr, buy_f5[tr_idx], buy_gbp[tr_idx], hz1_te)
    pb1_s_ref, _ = _fit_predict_hazard_lock(hz1_tr, sell_f5[tr_idx], sell_gbp[tr_idx], hz1_te)

    assert np.max(np.abs(p0 - p0_ref)) < 1e-11
    assert np.max(np.abs(p1 - p1_ref)) < 1e-11
    assert np.max(np.abs(pb0_b - pb0_b_ref)) < 1e-11
    assert np.max(np.abs(pb0_s - pb0_s_ref)) < 1e-11
    assert np.max(np.abs(pb1_b - pb1_b_ref)) < 1e-11
    assert np.max(np.abs(pb1_s - pb1_s_ref)) < 1e-11
    assert abs(lb - lb_ref) < 1e-12
    assert abs(ls - ls_ref) < 1e-12


def test_dev_sealed_catalog_uses_explicit_byte_reader_and_eval_parallel_parity() -> None:
    """回归验证 DevSealedCatalog(byte_reader=...) 不触发缺失 .inputs 导入，且并行 evaluate_dual_anchor 与串行逐位等价。"""
    import io
    import pyarrow as pa
    import pyarrow.parquet as pq

    tbl_in = pa.table({"date": ["2024-07-01", "2024-07-02"], "code": ["600000", "600000"], "v": [1.0, 2.0]})
    buf = io.BytesIO()
    pq.write_table(tbl_in, buf)
    raw_bytes = buf.getvalue()
    called: list[str] = []

    def _reader(art: dict) -> bytes:
        called.append(str(art["path"]))
        return raw_bytes

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE, byte_reader=_reader)
    tbl_out = cat.read_parquet(
        {"path": "/nonexistent/s3/sse340/2024-07-02/panel.parquet"},
        columns=["code", "v"],
        partition_date="2024-07-02",
    )
    assert called == ["/nonexistent/s3/sse340/2024-07-02/panel.parquet"]
    assert tbl_out.num_rows == 2

    # 校验 _eval_dual_anchor_jobs_parallel(allow_fork=True vs False) 一致性
    oof = ("2024-07-01", "2024-07-02")
    bd = BookDepthTable.from_mapping({"60": {"09:35": 25.0}})
    evs: list[SignalEvent] = []
    for k in range(30):
        t_d = (9 * 60 + 35 + (k % 10)) * MINUTE_NS
        evs.append(SignalEvent(
            date=oof[k % 2], code=f"{600000 + (k % 5):06d}", side=("buy" if k % 2 == 0 else "sell"),
            score=10.0 + k * 0.1,
            max_feature_available_at_ns=t_d, decision_at_ns=t_d,
            exec_window_start_ns=t_d + 1, exec_window_end_ns=t_d + 60 * SECOND_NS,
            exit_decision_at_ns=t_d + 5 * MINUTE_NS,
            pre_bid1=10.0, pre_ask1=10.01, prior_20d_3m_turnover_median_rmb=1_000_000.0,
            pre_halted=False, board="60",
            entry_1m_vwap=10.005, entry_1m_volume=10000.0, entry_1m_locked=False,
            exit_1m_vwap=10.02, exit_1m_volume=10000.0, exit_1m_locked=False,
            exit_bid1=10.01, exit_ask1=10.02, exit_halted=False,
            adj_ratio=1.0, f5_exit_price=10.01, f5_exit_date=oof[k % 2], f5_exit_clock_ns=t_d + 5 * MINUTE_NS,
            delisted=False, terminal_mark_price=10.01,
        ))
    jobs = [(evs, "stage3_100k_compromise"), (evs, "stage2_unit")]
    r_seq = _eval_dual_anchor_jobs_parallel(jobs, oof_dates=oof, book_depth=bd, allow_fork=False)
    r_par = _eval_dual_anchor_jobs_parallel(jobs, oof_dates=oof, book_depth=bd, allow_fork=True, min_fork_events=1)
    assert [r.to_dict() for r in r_par] == [r.to_dict() for r in r_seq]


def test_cross_period_sse_plus_parquet_physically_truncated_via_dev_catalog(tmp_path: Path) -> None:
    """回归验证含 2025-12-31 盲期行的 sse-2025.parquet 经冻结 materialize_truncated_parquet_slice 物理截断 <=2025-09-30 后可读且零盲期残留。"""
    import io
    import pyarrow as pa
    import pyarrow.parquet as pq

    tbl_cross = pa.table({
        "date": ["2025-01-02", "2025-09-30", "2025-10-08", "2025-12-31"],
        "code": ["600000", "600000", "600000", "600000"],
        "val": [1.0, 2.0, 999.0, -999.0],
    })
    buf = io.BytesIO()
    pq.write_table(tbl_cross, buf, write_statistics=True)
    raw = buf.getvalue()

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    tbl_out, trunc_info = _read_dev_sealed_or_truncate_parquet(
        cat,
        raw,
        source_path="/home/wenjie/hdd-store/mock/sse-2025.parquet",
        source_sha256=None,
        sealed_cache_dir=tmp_path / "sealed",
        date_col="date",
    )
    assert trunc_info is not None
    assert trunc_info["max_date"] == DEV_MAX_DATE
    assert trunc_info["truncated_rows"] == 2
    assert tbl_out.column("date").to_pylist() == ["2025-01-02", "2025-09-30"]
    assert_zero_security_codes(trunc_info)


def test_post_eval_ledgers_and_optional_spec_track_id_wiring(tmp_path: Path) -> None:
    """回归验证 WaveSpec 可选键 parallel_factor_track_id 与 FactorScreenLedger / TrialLedger 落盘全链路无属性错误。"""
    import json
    from research.t0_eval_fixture.factor_factory import FactorScreenLedger
    from research.t0_eval_fixture.wave_spec_schema import load_and_validate_wave_spec

    spec_doc = {
        "wave_id": "track_b_wenjie_dual_snap_v2_and_cutoff_l2_v1",
        "hypothesis_family": "fullday_rclock_snap_v2_auction_etf_cutoff_l2",
        "market": "XSHE",
        "boards": ["00", "300"],
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": ["09:35", "10:35", "14:45", "14:50"],
            "wakeup_rule": "rclock_shock_max12_le_145500_le_decision_at",
            "max_wakeups_per_stock_day": 12,
        },
        "features_added": ["snap_l1_imb", "auc_two_seg_divergence_bp"],
        "max_feature_available_rule": {"clock_basis": "R_clock", "max_offset_ns": 0, "rule": "max <= decision_at"},
        "baseline_ref": {"id": "arm_b0_sym"},
        "kill_condition": {"metric": "causal_next_snap_taker_account_daily_pnl_delta.ci95_low_bp", "operator": "<=", "threshold": 0.0, "max_consecutive_waves": 2},
        "primary_anchor": "causal_next_snap_taker",
        "primary_horizon": "5m",
        "horizons_evaluated": ["5m", "30m"],
        "arm_gating_contract": {
            "varied_dimension": "features",
            "baseline_gating": {"require_positive_edge": True, "min_net_edge_bp": 0.0},
            "candidate_gating": {"require_positive_edge": True, "min_net_edge_bp": 0.0},
        },
        "parallel_factor_track_id": "factor_screen_wenjie_rclock_l2_batch1",
        "inherited_trial_count": 4,
    }
    sp = tmp_path / "spec.json"
    sp.write_text(json.dumps(spec_doc), encoding="utf-8")
    spec = load_and_validate_wave_spec(sp, min_expected_trials=4)
    raw_doc = json.loads(sp.read_text(encoding="utf-8"))
    fsl_batch_id = str(raw_doc.get("parallel_factor_track_id") or "factor_screen_wenjie_rclock_l2_batch1")
    assert fsl_batch_id == "factor_screen_wenjie_rclock_l2_batch1"

    fsl = FactorScreenLedger(tmp_path / "fsl.json", market="XSHE")
    fsl_doc = fsl.record_batch(fsl_batch_id, {
        "factors": {
            "auc_two_seg_divergence_bp": {
                "peak_horizon": "5m",
                "natural_speed_class": "fast_micro",
                "recommended_anchor": "causal_next_snap_taker",
                "by_horizon": {"5m": {"orth_rank_ic_mean": 0.01, "orth_rank_ic_t": 2.5, "orth_rank_ic_p": 0.012, "waist_80pct_orth_ic_t": 2.2}},
                "lock_hazard_auc_mean": 0.55,
            }
        }
    })
    assert "global_fdr_admitted_factors" in fsl_doc

    tl = TrialLedger(tmp_path / "tl.json", market="XSHE", initial_inherited_trials=4)
    tl.record_wave(
        wave_id=spec.wave_id or "fallback",
        hypothesis_family=spec.hypothesis_family,
        neutral_hac={"n_days": 308, "mean_delta_bp": 1.2, "se_bp": 0.5, "t_stat": 2.4, "ci95_low_bp": 0.22},
        pessimistic_hac={"n_days": 308, "mean_delta_bp": 0.8, "se_bp": 0.5, "t_stat": 1.6, "ci95_low_bp": -0.18},
        scope_expanded=True,
        metric_aggregation="daily_total",
    )
    assert tl.trial_count == 5
