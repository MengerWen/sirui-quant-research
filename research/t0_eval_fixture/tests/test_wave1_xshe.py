from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from algobench.ml.baseline_fill_rules import SECOND
from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes, scan_ast_raw_parquet_violations
from research.t0_eval_fixture.eval_kernel import (
    BookDepthTable,
    CausalLeakageError,
    TrialLedger,
    assert_causal_invariance,
    compute_clean_label,
    eval_kernel_sha256,
)
from research.t0_eval_fixture.wave1_xshe import (
    ALLOWED_ARM1B_MINUTES,
    ARM1A_AUX_FEATURES,
    ARM1B_FEATURES,
    BUCKET_SLOT_KEYS,
    CLOCK_NS,
    FROZEN_DEV_CATALOG_SHA256,
    FROZEN_EVAL_KERNEL_SHA256,
    FROZEN_WAVE_SPEC_SCHEMA_SHA256,
    FUTURES_1M_DELIVERY_LAG_NS,
    GRID_16_LABELS,
    GRID_16_SET,
    HORIZON_KEYS,
    IDX_0931,
    IDX_0935,
    LABEL_TO_MIN_IDX,
    MINUTE_TO_L2_IDX,
    PRIMARY_LEDGER_HORIZON,
    CleanLabelFoldIndex,
    LoadedXsheMarketTensors,
    Stage0HalfSpreadTable,
    _build_events_for_horizon,
    _CompactCleanLabel,
    _compute_arm1b_slot_matrix,
    _compute_board_clean_labels_shm,
    _compute_clean_label_bucket_exact,
    _evaluate_arm_bundle,
    _evaluate_horizons_shm_parallel,
    _pack_events_arrays_for_block,
    assert_frozen_identities,
    build_board_section_layout,
    build_causal_quote_pair,
    build_day_causal_market_bundle,
    build_day_slices,
    build_paired_delta_and_attribution,
    calibrate_online_pava_and_net_edge,
    causal_bucket_slot_key,
    clock_and_delivery_contract_doc,
    compute_clean_label_by_slot,
    compute_oof_daily_rank_ic_hac,
    compute_prior_20d_3m_turnover_median_for_events,
    compute_sliding_prior20d_1m_stats,
    exit_minute_for_horizon,
    extract_arm1a_day_features_from_causal_bundle,
    extract_arm1b_day_candidates_fast,
    extract_arm1b_slot_features_from_causal_bundle,
    fit_monthly_expanding_oof,
    fit_multi_board_monthly_expanding_oof,
    precompute_f5_cross_day_tables,
    resolve_entry_vectors,
    resolve_exit_and_f5_vectors,
    run_arm1a_clean_0935_baseline,
    run_arm1b_fullday_multiclock_wakeup,
    run_three_day_causal_invariance_suite,
)
from research.t0_eval_fixture.wave_spec_schema import validate_wave_spec


def _synthetic_stage0_book() -> dict:
    cutoffs = [
        "09:20", "09:25", "09:30", "09:31", "09:32", "09:33", "09:34", "09:35", "09:36",
        "09:40", "09:45", "09:50", "09:55", "10:05", "10:20", "10:35", "10:50", "11:05",
        "11:20", "11:29", "11:30", "13:05", "13:25", "13:50", "14:15", "14:35", "14:56", "14:57", "15:00",
    ]
    n_c = len(cutoffs)
    pools = ("csi300", "csi500", "csi1000", "csi2000", "other")
    groups = {}
    for b_idx, b_pref in enumerate(("XSHE.main", "XSHE.chinext")):
        for p_idx, p_name in enumerate(pools):
            base_hs = 4.0 + 1.5 * p_idx - 0.5 * b_idx
            rows = []
            for t_i in range(n_c):
                hs_bp = base_hs + 1.2 * np.exp(-t_i / 8.0)
                imp_bp = hs_bp + 2.0 + 0.4 * p_idx
                rows.append([1000.0, hs_bp * 1e9, 1000.0, imp_bp * 1e9, 1000.0, imp_bp * 1e9, hs_bp, imp_bp, imp_bp])
            groups[f"{b_pref}.{p_name}"] = {
                "columns": [
                    "book.valid",
                    "book.half_spread",
                    "buy.count.1",
                    "buy.cost.1",
                    "sell.count.1",
                    "sell.cost.1",
                    "book.half_spread_bp",
                    "buy.impact_bp.100000",
                    "sell.impact_bp.100000",
                ],
                "values": rows,
            }
    return {
        "cutoffs": cutoffs,
        "q_yuan": [50_000, 100_000, 200_000, 500_000, 1_000_000],
        "scale": 1_000_000,
        "groups": groups,
    }


def _build_synthetic_xshe_tensors() -> tuple[LoadedXsheMarketTensors, tuple[str, ...]]:
    days_list = [
        "2024-04-08", "2024-04-15",
        "2024-05-08", "2024-05-15",
        "2024-06-03", "2024-06-18",
        "2024-07-04", "2024-07-16",
        "2024-08-05", "2024-08-15",
        "2024-09-05", "2024-10-08",
    ]
    days = tuple(days_list)
    oof_days = tuple(d for d in days if d >= "2024-07-01")
    codes = tuple(
        [f"000{100 + i:03d}" for i in range(16)]
        + [f"300{100 + i:03d}" for i in range(16)]
    )
    n_days, n_codes = len(days), len(codes)
    is_chinext = np.array([c.startswith("30") for c in codes], dtype=bool)
    rng = np.random.default_rng(20261222)

    base_px = np.linspace(12.0, 45.0, n_codes)
    l1_prev_close = np.tile(base_px, (n_days, 1))
    l1_open = l1_prev_close * (1.0 + rng.normal(0.0, 0.004, size=(n_days, n_codes)))
    lim_pct = np.where(is_chinext, 0.20, 0.10)[None, :]
    l1_limit_up = np.round(l1_prev_close * (1.0 + lim_pct), 2)
    l1_limit_down = np.round(l1_prev_close * (1.0 - lim_pct), 2)
    l1_volume = np.full((n_days, n_codes), 5_000_000.0, dtype=np.float64)

    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    close_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    low_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    high_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    vol_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    amt_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    l2_inc = rng.integers(20, 180, size=(n_days, n_codes, 88, 4), dtype=np.int32)

    all_c_idx = np.arange(n_codes, dtype=np.int32)
    for d_i, d in enumerate(days):
        sz = rng.normal(0.0, 1.0, size=(n_codes, 344)).astype(np.float32)
        alpha_open = sz[:, 0].astype(np.float64)
        szse344_by_day[d] = (all_c_idx.copy(), sz)

        steps = rng.normal(0.0, 0.0012, size=(n_codes, 240))
        steps[:, 5:120] += (alpha_open[:, None] * 0.00055)
        shock_stocks = np.arange(0, n_codes, 4)
        steps[shock_stocks, 36] = -0.012
        steps[shock_stocks, 37:55] += 0.0018

        px_path = l1_open[d_i][:, None] * np.exp(np.cumsum(steps, axis=1))
        px_path = np.clip(px_path, l1_limit_down[d_i][:, None] * 1.005, l1_limit_up[d_i][:, None] * 0.995)
        close_1m[d_i] = px_path.astype(np.float32)
        low_1m[d_i] = (px_path * 0.9985).astype(np.float32)
        high_1m[d_i] = (px_path * 1.0015).astype(np.float32)

        v_path = rng.uniform(15_000.0, 45_000.0, size=(n_codes, 240))
        v_path[shock_stocks, 36] *= 8.0
        vol_1m[d_i] = v_path.astype(np.float32)
        amt_1m[d_i] = (v_path * px_path).astype(np.float32)

    adj = np.ones((n_days, n_codes), dtype=np.float64)
    econ_close = close_1m[:, :, -1].astype(np.float64)
    lag_amount = np.full((n_days, n_codes), 1.5e8, dtype=np.float64)
    lag_mcap = np.linspace(3e9, 4e10, n_codes)[None, :].repeat(n_days, axis=0)
    prev_1d = rng.normal(0.0, 80.0, size=(n_days, n_codes))
    prev_5d = rng.normal(0.0, 180.0, size=(n_days, n_codes))
    prev_5d_vol = np.full((n_days, n_codes), 95.0, dtype=np.float64)
    prev_intra = rng.normal(0.0, 70.0, size=(n_days, n_codes))
    ind_vocab = ("SW_ELEC", "SW_MED", "SW_MACH", "SW_COMP")
    ind_code_idx = np.tile(np.arange(n_codes) % len(ind_vocab), (n_days, 1)).astype(np.int32)
    pool_idx = np.tile(np.arange(n_codes) % 5, (n_days, 1)).astype(np.int32)

    fut_ret_1m = rng.normal(0.0, 6.0, size=(n_days, 3, 240))
    fut_ret_5m = rng.normal(0.0, 14.0, size=(n_days, 3, 240))
    fut_open_935 = rng.normal(0.0, 15.0, size=(n_days, 3))
    fut_settle_935 = rng.normal(0.0, 20.0, size=(n_days, 3))

    mu20, sd20 = compute_sliding_prior20d_1m_stats(amt_1m)
    ns_d, ns_c, ns_p, nb_d, nb_c, nb_p, t_mark, same_s, same_b = precompute_f5_cross_day_tables(
        low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close
    )

    tensors = LoadedXsheMarketTensors(
        days=days,
        oof_days=oof_days,
        codes=codes,
        is_chinext=is_chinext,
        close_1m=close_1m,
        low_1m=low_1m,
        high_1m=high_1m,
        vol_1m=vol_1m,
        amt_1m=amt_1m,
        l2_inc=l2_inc,
        szse344_by_day=szse344_by_day,
        l1_open=l1_open,
        l1_prev_close=l1_prev_close,
        l1_limit_up=l1_limit_up,
        l1_limit_down=l1_limit_down,
        l1_volume=l1_volume,
        adj=adj,
        econ_close=econ_close,
        lag_amount=lag_amount,
        lag_mcap=lag_mcap,
        prev_1d_ret_bp=prev_1d,
        prev_5d_ret_bp=prev_5d,
        prev_5d_vol_bp=prev_5d_vol,
        prev_intraday_bp=prev_intra,
        ind_code_idx=ind_code_idx,
        ind_vocab=ind_vocab,
        pool_idx=pool_idx,
        fut_ret_1m_bp=fut_ret_1m,
        fut_ret_5m_bp=fut_ret_5m,
        fut_open_ret_0935_bp=fut_open_935,
        fut_settle_ret_0935_bp=fut_settle_935,
        mu20_amt_1m=mu20,
        sd20_amt_1m=sd20,
        next_f5_sell_day=ns_d,
        next_f5_sell_clk_ns=ns_c,
        next_f5_sell_vwap_adj=ns_p,
        next_f5_buy_day=nb_d,
        next_f5_buy_clk_ns=nb_c,
        next_f5_buy_vwap_adj=nb_p,
        terminal_mark_adj=t_mark,
        same_day_f5_sell_min=same_s,
        same_day_f5_buy_min=same_b,
    )
    return tensors, ("2024-06-03", "2024-08-15", "2024-10-08")


def test_frozen_kernel_sha256_and_ast_zero_raw_parquet():
    ids = assert_frozen_identities()
    assert ids["eval_kernel_sha256"] == FROZEN_EVAL_KERNEL_SHA256
    assert ids["dev_catalog_sha256"] == FROZEN_DEV_CATALOG_SHA256
    assert ids["wave_spec_schema_sha256"] == FROZEN_WAVE_SPEC_SCHEMA_SHA256
    pkg_root = Path(__file__).resolve().parents[1]
    assert scan_ast_raw_parquet_violations(pkg_root) == []
    assert PRIMARY_LEDGER_HORIZON == "session_end"


def test_wave1_xshe_spec_contract_alignment():
    spec_doc = {
        "wave_id": "wave1_xshe_fullday_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_cross_asset",
        "market": "XSHE",
        "boards": ["00", "300"],
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": list(GRID_16_LABELS),
            "wakeup_rule": "ex_ante_1m_turnover_zscore_gt_2.5_or_abs_ret_gt_80bp_at_le_decision_at",
        },
        "features_added": list(ARM1B_FEATURES[:21]),
        "max_feature_available_rule": {
            "clock_basis": "E_clock_proxy",
            "max_offset_ns": 0,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
        "baseline_ref": {
            "id": "xshe_0935_single_cutoff_clean_kernel_baseline",
            "commit": "f2a5dd952b3d4d7282ae8be316895051d05c37ef",
        },
        "kill_condition": {
            "metric": "neutral_vwap_delta_ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
        "inherited_trial_count": 3,
        "max_date": "2025-09-30",
        "eval_kernel_sha256": FROZEN_EVAL_KERNEL_SHA256,
        "position_mode": "stage2_unit",
    }
    parsed = validate_wave_spec(spec_doc, min_expected_trials=3)
    assert parsed.inherited_trial_count == 3
    assert parsed.boards == ("00", "300")
    assert len(ARM1A_AUX_FEATURES) == 28
    assert len(ARM1B_FEATURES) == 42


def test_stage0_half_spread_table_no_underestimation_and_limit_lock_quotes():
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    hs_main_300 = sp_tbl.lookup_bp("00", "300", int(CLOCK_NS[IDX_0935]))
    hs_cx_other = sp_tbl.lookup_bp("300", "other", int(CLOCK_NS[IDX_0931]))
    assert hs_main_300 > 3.5
    assert hs_cx_other > hs_main_300

    ref_px = np.array([10.00, 11.00, 9.00, 10.00])
    vol = np.array([1000.0, 0.0, 0.0, 1000.0])
    lo = np.array([9.98, 11.00, 9.00, 9.98])
    hi = np.array([10.02, 11.00, 9.00, 10.02])
    ld = np.array([9.00, 9.00, 9.00, 9.00])
    lu = np.array([11.00, 11.00, 11.00, 11.00])
    hs = np.array([6.5, 6.5, 6.5, 6.5])
    halted = np.array([False, False, False, True])

    b1, a1, bok, aok = build_causal_quote_pair(ref_px, vol, lo, hi, ld, lu, hs, halted)
    mid0 = 0.5 * (b1[0] + a1[0])
    assert 0.5 * (a1[0] - b1[0]) / mid0 * 1e4 == pytest.approx(6.5, rel=1e-9)
    assert bok[0] and aok[0]
    assert b1[1] == pytest.approx(11.00) and a1[1] == 0.0 and bok[1] and not aok[1]
    assert b1[2] == 0.0 and a1[2] == pytest.approx(9.00) and not bok[2] and aok[2]
    assert b1[3] == 0.0 and a1[3] == 0.0 and not bok[3] and not aok[3]


def test_per_slot_clean_label_bit_identical_to_monolithic():
    rng = np.random.default_rng(99)
    days = [f"2024-06-{d:02d}" for d in (3, 4, 5, 6, 7, 11)]
    slots = ["grid_00", "grid_01", "grid_05", "wake_05"]
    rows_per = 16
    d_list, s_list = [], []
    for d in days:
        for s in slots:
            d_list.extend([d] * rows_per)
            s_list.extend([s] * rows_per)
    dates_arr = np.asarray(d_list, dtype=str)
    slots_arr = np.asarray(s_list, dtype=object)
    n = len(dates_arr)

    mid_in = rng.uniform(10.0, 30.0, size=n)
    mid_out = mid_in * (1.0 + rng.normal(0.0, 0.01, size=n))
    ind = np.array([f"IND_{i % 4}" for i in range(n)], dtype=object)
    mcap = rng.normal(10.0, 0.6, size=n)
    b_ok = np.ones(n, dtype=bool)
    a_ok = np.ones(n, dtype=bool)
    b_ok[3] = False
    f5_px = mid_out * 0.94
    f5_mat = np.asarray(dates_arr.copy(), dtype=object)
    f5_mat[3] = "2024-06-06"

    mono = compute_clean_label(
        dates=dates_arr,
        entry_bid1=mid_in * 0.9995,
        entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995,
        exit_ask1=mid_out * 1.0005,
        exit_bid_ok=b_ok,
        exit_ask_ok=a_ok,
        side="buy",
        slot_keys=slots_arr,
        industry_codes=ind,
        log_mcap=mcap,
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        terminal_mark_prices=mid_out,
    )
    split = compute_clean_label_by_slot(
        dates=dates_arr,
        entry_bid1=mid_in * 0.9995,
        entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995,
        exit_ask1=mid_out * 1.0005,
        exit_bid_ok=b_ok,
        exit_ask_ok=a_ok,
        side="buy",
        slot_keys=slots_arr,
        industry_codes=ind,
        log_mcap=mcap,
        adj_ratio=np.ones(n),
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        terminal_mark_prices=mid_out,
    )
    np.testing.assert_array_equal(mono.gross_clean_bp, split.gross_clean_bp)
    np.testing.assert_array_equal(mono.residual_bp, split.residual_bp)
    np.testing.assert_array_equal(mono.hist20d_slot_vol_bp, split.hist20d_slot_vol_bp)
    np.testing.assert_array_equal(mono.standardized_label, split.standardized_label)
    np.testing.assert_array_equal(mono.maturity_dates, split.maturity_dates)


def test_r1_1_cross_fold_f5_tamper_x10_zero_leakage_in_training_and_pava():
    """R1-1 红线验收：篡改跨折未成熟 F5 样本未来开板价 ×10，断言该折训练标签、模型预测与在线 PAVA 逐位差 == 0.0。"""
    rng = np.random.default_rng(20261222)
    days = [
        "2024-04-08", "2024-04-15",
        "2024-05-08", "2024-05-15",
        "2024-06-03", "2024-06-18", "2024-06-28",
        "2024-07-04", "2024-07-16",
        "2024-08-05", "2024-08-15",
    ]
    n_per = 24
    dates = np.repeat(np.asarray(days, dtype="<U10"), n_per)
    n = len(dates)
    slots = np.full(n, "grid_01", dtype=object)
    ind = np.tile(np.array(["IND_0", "IND_1", "IND_2", "IND_3"], dtype=object), n // 4)
    mcap = np.tile(np.linspace(9.0, 11.0, n_per), len(days))
    x_mat = rng.normal(0.0, 1.0, size=(n, 8)).astype(np.float32)

    mid_in = np.full(n, 20.0, dtype=np.float64)
    ret_bp = 25.0 * x_mat[:, 0] + rng.normal(0.0, 40.0, size=n)
    mid_out = mid_in * (1.0 + ret_bp * 1e-4)

    # 在 2024-06-28（7 月预测折边界日）令第 0 只股票退出跌停锁死，直至 2024-08-05 才开板；第 1 只股票一直停牌 ("open")
    b_ok = np.ones(n, dtype=bool)
    a_ok = np.ones(n, dtype=bool)
    f5_px_orig = mid_out.copy()
    f5_mat = np.asarray(dates.copy(), dtype=object)

    row_locked_fut = days.index("2024-06-28") * n_per + 0
    row_locked_open = days.index("2024-06-28") * n_per + 1
    b_ok[row_locked_fut] = False
    f5_px_orig[row_locked_fut] = 16.0
    f5_mat[row_locked_fut] = "2024-08-05"
    b_ok[row_locked_open] = False
    f5_px_orig[row_locked_open] = 17.0
    f5_mat[row_locked_open] = "open"

    # 篡改跨折未成熟 F5 样本的未来开板清算价 ×10（16.0 -> 160.0）与未平仓终值 ×10（17.0 -> 170.0）
    f5_px_tampered = f5_px_orig.copy()
    f5_px_tampered[row_locked_fut] = 160.0
    f5_px_tampered[row_locked_open] = 170.0

    def _run_lbl(f5_px_vec: np.ndarray):
        return compute_clean_label(
            dates=dates,
            entry_bid1=mid_in * 0.9995,
            entry_ask1=mid_in * 1.0005,
            exit_bid1=mid_out * 0.9995,
            exit_ask1=mid_out * 1.0005,
            exit_bid_ok=b_ok,
            exit_ask_ok=a_ok,
            side="buy",
            slot_keys=slots,
            industry_codes=ind,
            log_mcap=mcap,
            f5_settlement_prices=f5_px_vec,
            f5_maturity_dates=f5_mat,
            terminal_mark_prices=f5_px_vec,
        )

    lbl_orig = _run_lbl(f5_px_orig)
    lbl_tamp = _run_lbl(f5_px_tampered)

    # 负控校验：未经折边界重算的全量 lbl.residual_bp 在 2024-06-28 同日已成熟股票上确实被污染 (>100bp)
    jun28_matured = np.flatnonzero((dates == "2024-06-28") & (f5_mat < "2024-07-01"))
    assert float(np.max(np.abs(lbl_orig.residual_bp[jun28_matured] - lbl_tamp.residual_bp[jun28_matured]))) > 100.0

    # 正向断言 1：CleanLabelFoldIndex 在 2024-07-01 折上对所有 tr_ids 重算的残差与标准化标签逐位差 == 0.0
    idx_orig = CleanLabelFoldIndex(lbl_orig, log_mcap=mcap, industry_codes=ind)
    idx_tamp = CleanLabelFoldIndex(lbl_tamp, log_mcap=mcap, industry_codes=ind)
    tr_o, res_o, std_o = idx_orig.matured_train_view("2024-07-01")
    tr_t, res_t, std_t = idx_tamp.matured_train_view("2024-07-01")
    np.testing.assert_array_equal(tr_o, tr_t)
    np.testing.assert_array_equal(res_o, res_t)
    np.testing.assert_array_equal(std_o, std_t)
    assert row_locked_fut not in set(tr_o.tolist())
    assert row_locked_open not in set(tr_o.tolist())

    # 与从零仅用 matured 子集重跑 compute_clean_label 逐位对齐
    matured_ref = compute_clean_label(
        dates=dates[tr_o],
        entry_bid1=(mid_in * 0.9995)[tr_o],
        entry_ask1=(mid_in * 1.0005)[tr_o],
        exit_bid1=(mid_out * 0.9995)[tr_o],
        exit_ask1=(mid_out * 1.0005)[tr_o],
        exit_bid_ok=b_ok[tr_o],
        exit_ask_ok=a_ok[tr_o],
        side="buy",
        slot_keys=slots[tr_o],
        industry_codes=ind[tr_o],
        log_mcap=mcap[tr_o],
        f5_settlement_prices=f5_px_orig[tr_o],
        f5_maturity_dates=f5_mat[tr_o],
        terminal_mark_prices=f5_px_orig[tr_o],
    )
    np.testing.assert_allclose(res_o, matured_ref.residual_bp, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(std_o, matured_ref.standardized_label, rtol=0.0, atol=1e-12)

    # 正向断言 2：LightGBM 折内训练与 2024-07 折预测逐位差 == 0.0
    lgb_params = {
        "objective": "regression",
        "learning_rate": 0.1,
        "num_leaves": 7,
        "max_depth": 3,
        "min_data_in_leaf": 8,
        "max_bin": 31,
        "seed": 20261222,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
        "num_threads": 1,
    }
    preds_o, _ = fit_monthly_expanding_oof(
        dates, x_mat, {"t": lbl_orig}, lgb_params, 12,
        min_warmup_blocks=1, log_mcap=mcap, industry_codes=ind, fold_indices={"t": idx_orig},
    )
    preds_t, _ = fit_monthly_expanding_oof(
        dates, x_mat, {"t": lbl_tamp}, lgb_params, 12,
        min_warmup_blocks=1, log_mcap=mcap, industry_codes=ind, fold_indices={"t": idx_tamp},
    )
    jul_mask = (dates >= "2024-07-01") & (dates < "2024-08-01")
    np.testing.assert_array_equal(preds_o["t"][jul_mask], preds_t["t"][jul_mask])
    assert np.std(preds_o["t"][jul_mask]) > 0.0

    # 正向断言 3：在线 PAVA 校准在 2024-07 折上逐位差 == 0.0
    hs = np.full(n, 5.0, dtype=np.float64)
    pava_o, edge_o = calibrate_online_pava_and_net_edge(
        dates, lbl_orig.maturity_dates, preds_o["t"], lbl_orig.residual_bp, hs,
        min_history_rows=20, fold_index=idx_orig,
    )
    pava_t, edge_t = calibrate_online_pava_and_net_edge(
        dates, lbl_tamp.maturity_dates, preds_t["t"], lbl_tamp.residual_bp, hs,
        min_history_rows=20, fold_index=idx_tamp,
    )
    np.testing.assert_array_equal(pava_o[jul_mask], pava_t[jul_mask])
    np.testing.assert_array_equal(edge_o[jul_mask], edge_t[jul_mask])


def test_r1_2_grid_vs_wakeup_bucket_isolation_zero_cross_contamination():
    """R1-2 红线验收：固定 16 网格 ('grid_00'..'grid_15') 与异时刻唤醒 ('wake_00'..'wake_15') 分桶隔离，
    篡改同日稍晚唤醒行收益对固定网格行残差零影响。
    """
    m_1005 = LABEL_TO_MIN_IDX["10:05"]
    m_1013 = LABEL_TO_MIN_IDX["10:13"]
    assert causal_bucket_slot_key(m_1005, is_wakeup=False) == "grid_05"
    assert causal_bucket_slot_key(m_1013, is_wakeup=True) == "wake_05"
    assert causal_bucket_slot_key(IDX_0931, is_wakeup=False) == "grid_00"
    assert causal_bucket_slot_key(IDX_0931 + 1, is_wakeup=True) == "wake_00"

    rng = np.random.default_rng(77)
    days = [f"2024-06-{d:02d}" for d in (3, 4, 5, 6, 7, 11)]
    n_grid_per_day = 20
    n_wake_per_day = 6
    d_list, s_iso_list, s_mixed_list = [], [], []
    for d in days:
        d_list.extend([d] * (n_grid_per_day + n_wake_per_day))
        s_iso_list.extend(["grid_05"] * n_grid_per_day + ["wake_05"] * n_wake_per_day)
        s_mixed_list.extend(["10:05"] * (n_grid_per_day + n_wake_per_day))

    dates = np.asarray(d_list, dtype=str)
    slots_iso = np.asarray(s_iso_list, dtype=object)
    slots_mixed = np.asarray(s_mixed_list, dtype=object)
    n = len(dates)
    is_grid = slots_iso == "grid_05"
    is_wake = slots_iso == "wake_05"

    mid_in = np.full(n, 15.0, dtype=np.float64)
    mid_out = mid_in * (1.0 + rng.normal(0.0, 0.008, size=n))
    mid_out_tamp = mid_out.copy()
    # 极端篡改同日稍晚唤醒行退出价 ×2.5
    mid_out_tamp[is_wake] *= 2.5

    ind = np.array([f"IND_{i % 3}" for i in range(n)], dtype=object)
    mcap = rng.normal(10.0, 0.5, size=n)
    ones_b = np.ones(n, dtype=bool)

    # 负控：混桶 ("10:05") 下篡改唤醒行会导致 10:05 固定网格行 residual_bp 发生剧烈漂移
    mix_orig = compute_clean_label_by_slot(
        dates=dates, entry_bid1=mid_in * 0.9995, entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995, exit_ask1=mid_out * 1.0005,
        exit_bid_ok=ones_b, exit_ask_ok=ones_b, side="buy", slot_keys=slots_mixed,
        industry_codes=ind, log_mcap=mcap, adj_ratio=np.ones(n),
        f5_settlement_prices=mid_out, f5_maturity_dates=dates, terminal_mark_prices=mid_out,
    )
    mix_tamp = compute_clean_label_by_slot(
        dates=dates, entry_bid1=mid_in * 0.9995, entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out_tamp * 0.9995, exit_ask1=mid_out_tamp * 1.0005,
        exit_bid_ok=ones_b, exit_ask_ok=ones_b, side="buy", slot_keys=slots_mixed,
        industry_codes=ind, log_mcap=mcap, adj_ratio=np.ones(n),
        f5_settlement_prices=mid_out_tamp, f5_maturity_dates=dates, terminal_mark_prices=mid_out_tamp,
    )
    assert float(np.max(np.abs(mix_orig.residual_bp[is_grid] - mix_tamp.residual_bp[is_grid]))) > 100.0

    # 正向验收：分桶隔离 ('grid_05' vs 'wake_05') 后，篡改唤醒行对固定网格行零影响
    iso_orig = compute_clean_label_by_slot(
        dates=dates, entry_bid1=mid_in * 0.9995, entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995, exit_ask1=mid_out * 1.0005,
        exit_bid_ok=ones_b, exit_ask_ok=ones_b, side="buy", slot_keys=slots_iso,
        industry_codes=ind, log_mcap=mcap, adj_ratio=np.ones(n),
        f5_settlement_prices=mid_out, f5_maturity_dates=dates, terminal_mark_prices=mid_out,
    )
    iso_tamp = compute_clean_label_by_slot(
        dates=dates, entry_bid1=mid_in * 0.9995, entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out_tamp * 0.9995, exit_ask1=mid_out_tamp * 1.0005,
        exit_bid_ok=ones_b, exit_ask_ok=ones_b, side="buy", slot_keys=slots_iso,
        industry_codes=ind, log_mcap=mcap, adj_ratio=np.ones(n),
        f5_settlement_prices=mid_out_tamp, f5_maturity_dates=dates, terminal_mark_prices=mid_out_tamp,
    )
    np.testing.assert_array_equal(iso_orig.residual_bp[is_grid], iso_tamp.residual_bp[is_grid])
    np.testing.assert_array_equal(iso_orig.hist20d_slot_vol_bp[is_grid], iso_tamp.hist20d_slot_vol_bp[is_grid])
    np.testing.assert_array_equal(iso_orig.standardized_label[is_grid], iso_tamp.standardized_label[is_grid])


def test_r1_3_futures_5s_delivery_lag_0931_zero_and_e_clock_proxy_contract():
    """R1-3 红线验收：期指 1m 统一 +5s 送达缓冲、09:31:00 领滞置 0.0、HH:MM:00 仅读 <= HH:(MM-1) 期指 bar，
    并验证 E_clock_proxy 契约声明与 +0s 偷看期指负控必抛 CausalLeakageError。
    """
    assert FUTURES_1M_DELIVERY_LAG_NS == 5 * SECOND
    contract = clock_and_delivery_contract_doc()
    assert contract["stock_rq1m_clock_basis"] == "E_clock_proxy"
    assert contract["futures_1m_delivery_lag_ns"] == 5 * SECOND

    tensors, _ = _build_synthetic_xshe_tensors()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(_synthetic_stage0_book())
    prior_day = np.linspace(-10.0, 10.0, len(tensors.codes), dtype=np.float64)
    d_i = 4  # 2024-06-03

    # 1) 验证因果市场数据包中期指行 available_at_ns 严格等于 CLOCK_NS[m] + 5s
    bundle_1b, _ = build_day_causal_market_bundle(tensors, sp_tbl, d_i, morning_prior_by_code=prior_day)
    fut_rows = bundle_1b["row_kind"] == 3
    assert np.any(fut_rows)
    np.testing.assert_array_equal(
        bundle_1b["available_at_ns"][fut_rows],
        CLOCK_NS[bundle_1b["sub_idx"][fut_rows]] + FUTURES_1M_DELIVERY_LAG_NS,
    )

    # 2) 验证 09:31:00 期指领滞特征 (cols 11..14) 严格置 0.0（即使 09:31 期指 bar 有极大涨幅）
    tensors.fut_ret_1m_bp[d_i, :, IDX_0931] = 450.0
    tensors.fut_ret_5m_bp[d_i, :, IDX_0931] = 650.0
    bundle_1b_hi, _ = build_day_causal_market_bundle(tensors, sp_tbl, d_i, morning_prior_by_code=prior_day)
    f_0931 = extract_arm1b_slot_features_from_causal_bundle(bundle_1b_hi, int(CLOCK_NS[IDX_0931]))
    np.testing.assert_array_equal(f_0931[:, 11:15], np.zeros_like(f_0931[:, 11:15]))
    fast_hi = extract_arm1b_day_candidates_fast(tensors, sp_tbl, d_i, prior_day)
    for b_str in ("00", "300"):
        m0_mask = fast_hi[b_str]["m_in"] == IDX_0931
        assert np.any(m0_mask)
        np.testing.assert_array_equal(fast_hi[b_str]["x_f32"][m0_mask, 11:15], 0.0)

    # 3) 验证 10:35:00 决策时篡改 10:35 期指 bar (avail=10:35:05) 对特征零影响，改 10:34 bar 才生效
    m_1035 = LABEL_TO_MIN_IDX["10:35"]
    f_1035_orig = extract_arm1b_slot_features_from_causal_bundle(bundle_1b_hi, int(CLOCK_NS[m_1035]))
    fast_orig = extract_arm1b_day_candidates_fast(tensors, sp_tbl, d_i, prior_day)

    tensors.fut_ret_1m_bp[d_i, :, m_1035] += 888.0
    tensors.fut_ret_5m_bp[d_i, :, m_1035] -= 777.0
    bundle_1b_tamp, _ = build_day_causal_market_bundle(tensors, sp_tbl, d_i, morning_prior_by_code=prior_day)
    f_1035_tamp = extract_arm1b_slot_features_from_causal_bundle(bundle_1b_tamp, int(CLOCK_NS[m_1035]))
    fast_tamp = extract_arm1b_day_candidates_fast(tensors, sp_tbl, d_i, prior_day)
    np.testing.assert_array_equal(f_1035_orig, f_1035_tamp)
    for b_str in ("00", "300"):
        m_mask = fast_orig[b_str]["m_in"] == m_1035
        np.testing.assert_array_equal(fast_orig[b_str]["x_f32"][m_mask], fast_tamp[b_str]["x_f32"][m_mask])

    # 改变 10:34 bar (avail=10:34:05 <= 10:35:00) 必须改变 10:35 特征 cols 11..14
    tensors.fut_ret_1m_bp[d_i, :, m_1035 - 1] += 25.0
    bundle_1b_prev, _ = build_day_causal_market_bundle(tensors, sp_tbl, d_i, morning_prior_by_code=prior_day)
    f_1035_prev = extract_arm1b_slot_features_from_causal_bundle(bundle_1b_prev, int(CLOCK_NS[m_1035]))
    assert float(np.max(np.abs(f_1035_prev[:, 11:14] - f_1035_orig[:, 11:14]))) > 20.0

    # 4) 负控：在 09:35:00 偷读 09:35 期指 bar (avail=09:35:05) 必抛 CausalLeakageError
    bundle_1a, _ = build_day_causal_market_bundle(tensors, sp_tbl, d_i, morning_prior_by_code=None)

    def _leaky_fut_0935_predictor(data, cut_ns):
        base = extract_arm1a_day_features_from_causal_bundle(data, cut_ns)[:, 344 + 16].copy()
        rk = np.asarray(data["row_kind"])
        sub = np.asarray(data["sub_idx"])
        v2 = np.asarray(data["v2"])
        leak_sel = (rk == 3) & (sub == IDX_0935)
        if np.any(leak_sel):
            base = base + float(np.mean(v2[leak_sel]))
        return base

    with pytest.raises(CausalLeakageError):
        assert_causal_invariance(
            _leaky_fut_0935_predictor,
            bundle_1a,
            int(CLOCK_NS[IDX_0935]),
            time_col="available_at_ns",
            value_cols=("v0", "v1", "v2", "v3", "v4"),
        )


def test_monotonic_dates_hard_assertion():
    unsorted = np.array(["2024-07-02", "2024-07-01", "2024-07-03"], dtype="<U10")
    dummy_f = np.ones(3, dtype=np.float64)
    with pytest.raises(ValueError, match="单调非递减"):
        calibrate_online_pava_and_net_edge(unsorted, unsorted, dummy_f, dummy_f, dummy_f)
    with pytest.raises(ValueError, match="单调非递减"):
        fit_monthly_expanding_oof(
            unsorted, np.ones((3, 4), dtype=np.float32), {}, {"objective": "regression", "num_threads": 1}, 5
        )


def test_fast_day_arm1b_extractor_matches_slot_and_causal_bundle():
    tensors, _ = _build_synthetic_xshe_tensors()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(_synthetic_stage0_book())
    prior_day = np.linspace(-18.0, 18.0, len(tensors.codes), dtype=np.float64)

    for d_i in (0, 4, 9):
        fast_by_board = extract_arm1b_day_candidates_fast(tensors, sp_tbl, d_i, prior_day)
        bundle_1b, _ = build_day_causal_market_bundle(tensors, sp_tbl, d_i, morning_prior_by_code=prior_day)
        d_str = tensors.days[d_i]
        c_sub, _ = tensors.szse344_by_day[d_str]
        is_cx = tensors.is_chinext[c_sub]
        p_pool = tensors.pool_idx[d_i, c_sub]
        c_day = tensors.close_1m[d_i, c_sub].astype(np.float64)
        l_day = tensors.low_1m[d_i, c_sub].astype(np.float64)
        h_day = tensors.high_1m[d_i, c_sub].astype(np.float64)
        v_day = tensors.vol_1m[d_i, c_sub].astype(np.float64)
        a_day = tensors.amt_1m[d_i, c_sub].astype(np.float64)
        l2_day = tensors.l2_inc[d_i, c_sub].astype(np.float64)
        mu20_day = tensors.mu20_amt_1m[d_i, c_sub].astype(np.float64)
        sd20_day = tensors.sd20_amt_1m[d_i, c_sub].astype(np.float64)

        for b_str, want_cx in (("00", False), ("300", True)):
            bmask = is_cx if want_cx else (~is_cx)
            ref_codes, ref_mins, ref_wakes, ref_x = [], [], [], []
            for m_in in ALLOWED_ARM1B_MINUTES.tolist():
                is_grid = m_in in GRID_16_SET
                hs_slot = sp_tbl.lookup_minute_vec(is_cx, p_pool, m_in)
                halted = (tensors.l1_volume[d_i, c_sub] <= 0.0) | (~np.isfinite(c_day[:, m_in])) | (c_day[:, m_in] <= 0.0)
                _, _, b_ok, a_ok = build_causal_quote_pair(
                    c_day[:, m_in], v_day[:, m_in], l_day[:, m_in], h_day[:, m_in],
                    tensors.l1_limit_down[d_i, c_sub], tensors.l1_limit_up[d_i, c_sub], hs_slot, halted
                )
                elig = bmask & b_ok & a_ok
                if not np.any(elig):
                    continue
                k_l2 = int(MINUTE_TO_L2_IDX[m_in])
                fut1 = tensors.fut_ret_1m_bp[d_i, :, m_in - 1] if m_in > 0 else np.zeros(3)
                fut5 = tensors.fut_ret_5m_bp[d_i, :, m_in - 1] if m_in > 0 else np.zeros(3)
                feat = _compute_arm1b_slot_matrix(
                    m_in=m_in,
                    c_prefix=c_day[:, :m_in + 1],
                    l_t=l_day[:, m_in],
                    h_t=h_day[:, m_in],
                    vol_t=v_day[:, m_in],
                    amt_prefix=a_day[:, :m_in + 1],
                    l2_prefix=l2_day[:, :k_l2 + 1, :],
                    l1_open=tensors.l1_open[d_i, c_sub],
                    l1_prev_c=tensors.l1_prev_close[d_i, c_sub],
                    lim_up=tensors.l1_limit_up[d_i, c_sub],
                    lim_dn=tensors.l1_limit_down[d_i, c_sub],
                    lag_amt=tensors.lag_amount[d_i, c_sub],
                    lag_mcap=tensors.lag_mcap[d_i, c_sub],
                    prev_1d=tensors.prev_1d_ret_bp[d_i, c_sub],
                    prev_5d=tensors.prev_5d_ret_bp[d_i, c_sub],
                    prev_5d_vol=tensors.prev_5d_vol_bp[d_i, c_sub],
                    ind_codes=tensors.ind_code_idx[d_i, c_sub],
                    pool_idx=p_pool,
                    is_chinext=is_cx.astype(np.float64),
                    mu20_slot=mu20_day[:, m_in],
                    sd20_slot=sd20_day[:, m_in],
                    fut_ret_1m=fut1,
                    fut_ret_5m=fut5,
                    morning_prior_0935=prior_day[c_sub],
                    prior_half_spread_slot=hs_slot,
                    has_fut=(m_in > 0),
                )
                sel = elig if is_grid else (elig & (feat[:, 30] > 0.5))
                if not np.any(sel):
                    continue
                ref_codes.append(c_sub[sel])
                ref_mins.append(np.full(int(np.sum(sel)), m_in, dtype=np.int32))
                ref_wakes.append(np.full(int(np.sum(sel)), not is_grid, dtype=bool))
                ref_x.append(feat[sel].astype(np.float32))

                # 关键截点与因果包直出特征二次对齐
                if m_in in (IDX_0931, IDX_0935, LABEL_TO_MIN_IDX["10:35"]):
                    from_bundle = extract_arm1b_slot_features_from_causal_bundle(bundle_1b, int(CLOCK_NS[m_in]))
                    np.testing.assert_allclose(from_bundle[sel], feat[sel], rtol=1e-10, atol=1e-10)

            got = fast_by_board[b_str]
            np.testing.assert_array_equal(got["code_j"], np.concatenate(ref_codes))
            np.testing.assert_array_equal(got["m_in"], np.concatenate(ref_mins))
            np.testing.assert_array_equal(got["is_wake"], np.concatenate(ref_wakes))
            np.testing.assert_allclose(got["x_f32"], np.vstack(ref_x), rtol=1e-5, atol=1e-5)


def test_b4_same_day_f5_lut_and_batch_3m_median_and_b5_day_slices():
    tensors, _ = _build_synthetic_xshe_tensors()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(_synthetic_stage0_book())

    # 制造同日锁死后当日恢复 + 同日锁死顺延至次日两类 F5 样本
    tensors.vol_1m[2, 3, 20:25] = 0.0
    tensors.high_1m[2, 3, 20:25] = tensors.l1_limit_down[2, 3]
    tensors.close_1m[2, 3, 20:25] = tensors.l1_limit_down[2, 3]
    tensors.low_1m[2, 3, 20:25] = tensors.l1_limit_down[2, 3]
    tensors.vol_1m[3, 5, 20:238] = 0.0  # 当日剩余全无成交，必须跨日 F5

    ns_d, ns_c, ns_p, nb_d, nb_c, nb_p, t_mark, same_s, same_b = precompute_f5_cross_day_tables(
        tensors.low_1m, tensors.high_1m, tensors.vol_1m, tensors.amt_1m,
        tensors.l1_limit_down, tensors.l1_limit_up, tensors.adj, tensors.econ_close,
    )
    tensors.next_f5_sell_day, tensors.next_f5_sell_clk_ns, tensors.next_f5_sell_vwap_adj = ns_d, ns_c, ns_p
    tensors.next_f5_buy_day, tensors.next_f5_buy_clk_ns, tensors.next_f5_buy_vwap_adj = nb_d, nb_c, nb_p
    tensors.terminal_mark_adj = t_mark
    tensors.same_day_f5_sell_min, tensors.same_day_f5_buy_min = same_s, same_b

    day_idx = np.array([2, 3, 4, 5, 6], dtype=np.int32)
    code_idx = np.array([3, 5, 7, 10, 18], dtype=np.int32)
    m_in = np.array([4, 4, 34, 64, 144], dtype=np.int32)
    m_out = np.array([19, 19, 49, 79, 159], dtype=np.int32)

    ec = resolve_entry_vectors(tensors, sp_tbl, day_idx, code_idx, m_in)
    fast_res = resolve_exit_and_f5_vectors(tensors, sp_tbl, day_idx, code_idx, m_in, m_out, entry_cache=ec)

    tensors.same_day_f5_sell_min = None
    tensors.same_day_f5_buy_min = None
    ref_res = resolve_exit_and_f5_vectors(tensors, sp_tbl, day_idx, code_idx, m_in, m_out)
    for key in ("f5_buy_px", "f5_buy_day_code", "f5_buy_clk", "f5_sell_px", "f5_sell_day_code", "f5_sell_clk"):
        np.testing.assert_array_equal(fast_res[key], ref_res[key])
    assert fast_res["f5_buy_day_code"][0] == 2  # 当日恢复
    assert fast_res["f5_buy_day_code"][1] == 4  # 跨日顺延

    # B4 批量 3m 流动性中位数 vs 朴素标量循环逐位对齐
    d_ev = np.array([0, 1, 2, 5, 8, 8, 11], dtype=np.int32)
    c_ev = np.array([0, 3, 5, 10, 12, 12, 20], dtype=np.int32)
    m_ev = np.array([0, 4, 34, 64, 144, 144, 214], dtype=np.int32)
    got_liq = compute_prior_20d_3m_turnover_median_for_events(
        tensors.amt_1m, tensors.lag_amount, d_ev, c_ev, m_ev
    )
    ref_liq = []
    for di, ci, mi in zip(d_ev, c_ev, m_ev):
        ms = min(int(mi) + 1, 237)
        if di == 0:
            ref_liq.append(float(max(0.0, tensors.lag_amount[0, ci]) * (3.0 / 240.0)))
        else:
            h3 = np.sum(np.maximum(np.nan_to_num(tensors.amt_1m[max(0, di - 20):di, ci, ms:ms + 3].astype(np.float64), nan=0.0), 0.0), axis=1)
            pos = h3[h3 > 0.0]
            ref_liq.append(float(np.median(pos)) if len(pos) else 0.0)
    np.testing.assert_allclose(got_liq, np.asarray(ref_liq), rtol=0.0, atol=1e-10)

    # B5 连续日切片 RankIC 与非排序扫描逐位等价
    rng = np.random.default_rng(11)
    oof_d = ("2024-07-04", "2024-07-16", "2024-08-05", "2024-08-15")
    d_ic = np.repeat(np.asarray(oof_d, dtype="<U10"), 30)
    sc = rng.normal(0.0, 1.0, len(d_ic))
    yr = 2.0 * sc + rng.normal(0.0, 1.0, len(d_ic))
    sl = build_day_slices(d_ic, oof_d)
    assert sl is not None
    r_fast = compute_oof_daily_rank_ic_hac(d_ic, oof_d, sc, yr, day_slices=sl)
    r_ref = compute_oof_daily_rank_ic_hac(d_ic, oof_d, sc, yr, day_slices=None)
    assert r_fast == r_ref


def test_end_to_end_3day_causal_invariance_and_dual_arm_pipeline(tmp_path: Path):
    tensors, pilot_3 = _build_synthetic_xshe_tensors()
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)

    # 1) 3 代表日跨时段 (09:31/09:35/10:35/13:50) 因果截断不变性 + 1-tick 投毒负控
    proof = run_three_day_causal_invariance_suite(tensors, sp_tbl, pilot_days=pilot_3)
    assert proof["all_passed"] is True
    assert proof["clock_and_delivery_contract"]["stock_rq1m_clock_basis"] == "E_clock_proxy"
    assert proof["clock_and_delivery_contract"]["futures_1m_delivery_lag_ns"] == 5 * SECOND
    assert set(proof["arm1a_0935_checks"]) == set(pilot_3)
    for d in pilot_3:
        assert proof["arm1a_0935_checks"][d]["max_abs_diff_truncation"] == 0.0
        assert proof["arm1a_0935_checks"][d]["poison_1tick_negative_control_caught"] is True
        for cut in ("09:31", "09:35", "10:35", "13:50"):
            assert proof["arm1b_multiclock_checks"][d][cut]["max_abs_diff_truncation"] == 0.0
            assert proof["arm1b_multiclock_checks"][d][cut]["max_abs_diff_perturbation"] == 0.0
            assert proof["arm1b_multiclock_checks"][d][cut]["poison_1tick_negative_control_caught"] is True

    # 显式负控：在 09:31 偷看 09:35 SZSE344 早盘先验必须立即抛 CausalLeakageError
    b_0931, _ = build_day_causal_market_bundle(
        tensors, sp_tbl, 4, morning_prior_by_code=np.linspace(1.0, 10.0, len(tensors.codes))
    )

    def _leaky_0931_prior(data, cut_ns):
        base = extract_arm1b_slot_features_from_causal_bundle(data, cut_ns)[:, 0].copy()
        rk = np.asarray(data["row_kind"])
        v0 = np.asarray(data["v0"])
        if np.any(rk == 5):
            base = base + v0[rk == 5][: len(base)]
        return base

    with pytest.raises(CausalLeakageError):
        assert_causal_invariance(
            _leaky_0931_prior,
            b_0931,
            int(CLOCK_NS[IDX_0931]),
            time_col="available_at_ns",
            value_cols=("v0", "v1", "v2", "v3", "v4"),
        )

    # 2) Arm 1A + Arm 1B + 配对 HAC 归因 + trial_ledger (3 -> 4) + 零证券代码验收
    lgb_params = {
        "objective": "regression",
        "learning_rate": 0.1,
        "num_leaves": 7,
        "max_depth": 3,
        "min_data_in_leaf": 5,
        "max_bin": 31,
        "seed": 20261222,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
        "num_threads": 1,
    }
    arm1a_doc, arm1a_raw, arm1a_priors = run_arm1a_clean_0935_baseline(
        tensors, sp_tbl, book_depth, lgb_params, 15, min_warmup_blocks=1
    )
    arm1b_doc, arm1b_raw = run_arm1b_fullday_multiclock_wakeup(
        tensors, sp_tbl, book_depth, arm1a_priors, lgb_params, 15, min_warmup_blocks=1
    )
    paired_doc = build_paired_delta_and_attribution(arm1a_raw, arm1b_raw, arm1b_doc)

    assert arm1a_doc["clock_and_delivery_contract"]["stock_rq1m_clock_basis"] == "E_clock_proxy"
    assert arm1b_doc["clock_and_delivery_contract"]["futures_1m_delivery_lag_ns"] == 5 * SECOND
    assert paired_doc["primary_horizon_for_ledger"] == "session_end"

    for h_key in HORIZON_KEYS:
        assert h_key in arm1a_doc["horizons"]
        assert h_key in arm1b_doc["horizons"]
        assert h_key in paired_doc["by_horizon"]
        assert set(arm1a_doc["horizons"][h_key]["board_x_side_cells"]) == {"00_buy", "00_sell", "300_buy", "300_sell"}
        assert set(arm1b_doc["horizons"][h_key]["board_x_side_cells"]) == {"00_buy", "00_sell", "300_buy", "300_sell"}
        assert exit_minute_for_horizon(IDX_0935, h_key) > IDX_0935 + 1

    ledger_path = tmp_path / "trial_ledger.json"
    ledger = TrialLedger(ledger_path, market="XSHE", initial_inherited_trials=3)
    assert ledger.trial_count == 3
    prim = paired_doc["primary_stage2_unit_delta"]
    ledger.record_wave(
        wave_id="wave1_xshe_fullday_v1",
        hypothesis_family="fullday_multiclock_wakeup_cross_asset",
        neutral_hac=prim["neutral_vwap_delta"],
        pessimistic_hac=prim["pessimistic_touch_delta"],
    )
    assert ledger.trial_count == 4
    assert ledger.to_dict()["kernel_sha256"] == eval_kernel_sha256()

    for payload in (proof, arm1a_doc, arm1b_doc, paired_doc, ledger.to_dict()):
        assert_zero_security_codes(payload)
        json.dumps(payload, allow_nan=False)


def test_board_layout_int_ind_and_multiboard_fit_bit_exact():
    """验证共享整数截面布局 `BoardSectionLayout`、保序整数行业码及跨板训练调度与原逐板实现逐位等价。"""
    rng = np.random.default_rng(20261223)
    days = (
        "2024-04-08", "2024-04-15",
        "2024-05-08", "2024-05-15",
        "2024-06-03", "2024-06-28",
        "2024-07-04", "2024-07-16",
        "2024-08-05", "2024-08-15",
    )
    n_per = 18
    day_idx = np.repeat(np.arange(len(days), dtype=np.int32), n_per * 2)
    bucket_id = np.tile(np.r_[np.full(n_per, 1, dtype=np.int16), np.full(n_per, 17, dtype=np.int16)], len(days))
    dates = np.asarray(days, dtype="<U10")[day_idx]
    slots = np.asarray(BUCKET_SLOT_KEYS, dtype=object)[bucket_id]
    n = len(dates)

    ind_vocab = ("SW_COMP", "SW_ELEC", "SW_MACH", "SW_MED")
    ind_id = np.tile(np.arange(len(ind_vocab), dtype=np.int32), n // len(ind_vocab) + 1)[:n]
    ind_str = np.asarray(ind_vocab, dtype=object)[ind_id]
    mcap = rng.normal(10.0, 0.5, size=n)
    x_mat = rng.normal(0.0, 1.0, size=(n, 6)).astype(np.float32)

    mid_in = np.full(n, 20.0, dtype=np.float64)
    mid_out = mid_in * (1.0 + rng.normal(0.0, 0.008, size=n))
    b_ok = np.ones(n, dtype=bool)
    a_ok = np.ones(n, dtype=bool)
    f5_px = mid_out.copy()
    f5_mat = np.asarray(dates.copy(), dtype=object)
    # 注入跨 7 月折的 F5 锁死样本
    lock_row = days.index("2024-06-28") * n_per * 2 + 2
    b_ok[lock_row] = False
    f5_px[lock_row] = 17.5
    f5_mat[lock_row] = "2024-08-05"

    lbl_str = compute_clean_label(
        dates=dates,
        entry_bid1=mid_in * 0.9995,
        entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995,
        exit_ask1=mid_out * 1.0005,
        exit_bid_ok=b_ok,
        exit_ask_ok=a_ok,
        side="buy",
        slot_keys=slots,
        industry_codes=ind_str,
        log_mcap=mcap,
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        terminal_mark_prices=f5_px,
    )
    lbl_int = compute_clean_label(
        dates=dates,
        entry_bid1=mid_in * 0.9995,
        entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995,
        exit_ask1=mid_out * 1.0005,
        exit_bid_ok=b_ok,
        exit_ask_ok=a_ok,
        side="buy",
        slot_keys=slots,
        industry_codes=ind_id,
        log_mcap=mcap,
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        terminal_mark_prices=f5_px,
    )
    np.testing.assert_array_equal(lbl_str.gross_clean_bp, lbl_int.gross_clean_bp)
    np.testing.assert_array_equal(lbl_str.residual_bp, lbl_int.residual_bp)
    np.testing.assert_array_equal(lbl_str.hist20d_slot_vol_bp, lbl_int.hist20d_slot_vol_bp)
    np.testing.assert_array_equal(lbl_str.standardized_label, lbl_int.standardized_label)

    layout = build_board_section_layout(day_idx, bucket_id, days, BUCKET_SLOT_KEYS)
    idx_ref = CleanLabelFoldIndex(lbl_str, log_mcap=mcap, industry_codes=ind_str, layout=None)
    idx_fast = CleanLabelFoldIndex(lbl_int, log_mcap=mcap, industry_codes=ind_id, layout=layout)
    for cut_d in ("2024-06-03", "2024-07-01", "2024-08-01"):
        r_ov = idx_ref.matured_train_overrides(cut_d)
        f_ov = idx_fast.matured_train_overrides(cut_d)
        assert r_ov[0] == f_ov[0]
        for a, b in zip(r_ov[1:], f_ov[1:]):
            np.testing.assert_array_equal(a, b)
        tr_r, res_r, std_r = idx_ref.matured_train_view(cut_d)
        tr_f, res_f, std_f = idx_fast.matured_train_view(cut_d)
        np.testing.assert_array_equal(tr_r, tr_f)
        np.testing.assert_array_equal(res_r, res_f)
        np.testing.assert_array_equal(std_r, std_f)

    lgb_params = {
        "objective": "regression",
        "learning_rate": 0.1,
        "num_leaves": 7,
        "max_depth": 3,
        "min_data_in_leaf": 8,
        "max_bin": 31,
        "seed": 20261223,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
        "num_threads": 1,
    }
    p_single, g_single = fit_monthly_expanding_oof(
        dates, x_mat, {"session_end__buy": lbl_str}, lgb_params, 10,
        min_warmup_blocks=1, log_mcap=mcap, industry_codes=ind_str,
        fold_indices={"session_end__buy": idx_ref},
    )
    p_multi, g_multi = fit_multi_board_monthly_expanding_oof(
        {
            "00": {
                "dates": dates,
                "x_mat": x_mat,
                "targets": {"session_end__buy": lbl_int},
                "log_mcap": mcap,
                "industry_codes": ind_id,
                "fold_indices": {"session_end__buy": idx_fast},
            }
        },
        lgb_params,
        10,
        min_warmup_blocks=1,
    )
    np.testing.assert_array_equal(p_single["session_end__buy"], p_multi["00"]["session_end__buy"])
    np.testing.assert_array_equal(g_single["session_end__buy"], g_multi["00"]["session_end__buy"])


def test_shm_event_arrays_match_signal_event_bundle_bit_exact():
    """验证紧凑事件列数组 + `_evaluate_horizons_shm_parallel` 与 `_build_events_for_horizon` + `_evaluate_arm_bundle` 逐位一致。"""
    tensors, _ = _build_synthetic_xshe_tensors()
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)
    oof_dates = tensors.oof_days
    oof_set = set(oof_dates)
    through_date = max(tensors.days)

    n_codes = len(tensors.codes)
    day_idx = np.repeat(np.arange(len(tensors.days), dtype=np.int32), n_codes)
    code_idx = np.tile(np.arange(n_codes, dtype=np.int32), len(tensors.days))
    m_in = np.where((code_idx % 3) == 0, IDX_0935, LABEL_TO_MIN_IDX["10:35"]).astype(np.int32)
    is_wake = (code_idx % 5) == 0
    m_out_by_h = {
        h: np.array([exit_minute_for_horizon(int(m), h) for m in m_in], dtype=np.int32)
        for h in HORIZON_KEYS
    }
    ec = resolve_entry_vectors(tensors, sp_tbl, day_idx, code_idx, m_in)
    rng = np.random.default_rng(123)
    edge_buy = rng.normal(5.0, 20.0, size=len(day_idx))
    edge_sell = rng.normal(5.0, 20.0, size=len(day_idx))

    ref_docs = {}
    arr_by_h = {}
    for h in HORIZON_KEYS:
        qf = resolve_exit_and_f5_vectors(tensors, sp_tbl, day_idx, code_idx, m_in, m_out_by_h[h], entry_cache=ec)
        ev_list, wk_set = _build_events_for_horizon(
            tensors=tensors,
            oof_set=oof_set,
            day_idx=day_idx,
            code_idx=code_idx,
            m_in_arr=m_in,
            m_out_arr=m_out_by_h[h],
            qf=qf,
            net_edge_buy=edge_buy,
            net_edge_sell=edge_sell,
            is_wakeup_arr=is_wake,
        )
        ref_docs[h], _ = _evaluate_arm_bundle(
            ev_list,
            oof_dates=oof_dates,
            book_depth=book_depth,
            through_date=through_date,
            include_session_slices=True,
            wakeup_event_keys=wk_set,
        )
        arr_by_h[h] = _pack_events_arrays_for_block(
            tensors=tensors,
            oof_set=oof_set,
            day_idx=day_idx,
            code_idx=code_idx,
            m_in_arr=m_in,
            m_out_arr=m_out_by_h[h],
            qf=qf,
            net_edge_buy=edge_buy,
            net_edge_sell=edge_sell,
            is_wakeup_arr=is_wake,
        )

    got_docs, got_raw = _evaluate_horizons_shm_parallel(
        arr_by_h,
        days_tuple=tensors.days,
        codes_tuple=tensors.codes,
        oof_dates=oof_dates,
        book_depth=book_depth,
        through_date=through_date,
        include_session_slices=True,
        executor=None,
    )
    assert got_docs == ref_docs

    # 验证 board/side stage3_100k_compromise 互斥叠加与直接 evaluate_dual_anchor 逐日账户收益一致（<= 1e-12）
    for h in HORIZON_KEYS:
        ev_list, wk_set = _build_events_for_horizon(
            tensors=tensors,
            oof_set=oof_set,
            day_idx=day_idx,
            code_idx=code_idx,
            m_in_arr=m_in,
            m_out_arr=m_out_by_h[h],
            qf=resolve_exit_and_f5_vectors(tensors, sp_tbl, day_idx, code_idx, m_in, m_out_by_h[h], entry_cache=ec),
            net_edge_buy=edge_buy,
            net_edge_sell=edge_sell,
            is_wakeup_arr=is_wake,
        )
        _, ref_raw = _evaluate_arm_bundle(
            ev_list,
            oof_dates=oof_dates,
            book_depth=book_depth,
            through_date=through_date,
            include_session_slices=True,
            wakeup_event_keys=wk_set,
        )
        for key in (
            "board_00_stage3_100k_compromise",
            "board_300_stage3_100k_compromise",
            "side_buy_stage3_100k_compromise",
            "side_sell_stage3_100k_compromise",
        ):
            np.testing.assert_allclose(
                got_raw[h][key].neutral_vwap.account_daily_pnl_bp,
                ref_raw[key].neutral_vwap.account_daily_pnl_bp,
                atol=1e-12,
                rtol=0.0,
            )
            np.testing.assert_allclose(
                got_raw[h][key].pessimistic_touch.account_daily_pnl_bp,
                ref_raw[key].pessimistic_touch.account_daily_pnl_bp,
                atol=1e-12,
                rtol=0.0,
            )

    # 验证预计算 precomputed_liq 复用路径逐位一致
    liq_all = compute_prior_20d_3m_turnover_median_for_events(
        tensors.amt_1m, tensors.lag_amount, day_idx, code_idx, m_in
    )
    qf0 = resolve_exit_and_f5_vectors(tensors, sp_tbl, day_idx, code_idx, m_in, m_out_by_h["session_end"], entry_cache=ec)
    arr_pre = _pack_events_arrays_for_block(
        tensors=tensors,
        oof_set=oof_set,
        day_idx=day_idx,
        code_idx=code_idx,
        m_in_arr=m_in,
        m_out_arr=m_out_by_h["session_end"],
        qf=qf0,
        net_edge_buy=edge_buy,
        net_edge_sell=edge_sell,
        is_wakeup_arr=is_wake,
        precomputed_liq=liq_all,
    )
    for col_name in arr_pre:
        np.testing.assert_array_equal(arr_pre[col_name], arr_by_h["session_end"][col_name])


def test_compute_clean_label_bucket_exact_matches_frozen_kernel_zero_ulp():
    """验证 `_compute_clean_label_bucket_exact` 与冻结 `eval_kernel.compute_clean_label` 在多场景下 0-ULP 逐位一致。"""
    rng = np.random.default_rng(20261224)
    days = tuple(f"2024-05-{d:02d}" for d in range(6, 31))
    n_per = 32
    day_idx = np.repeat(np.arange(len(days), dtype=np.int32), n_per)
    n = len(day_idx)
    dates = np.asarray(days, dtype=object)[day_idx]

    ind_id = np.tile(np.arange(6, dtype=np.int32), n // 6 + 1)[:n]
    mcap = rng.normal(10.2, 0.6, size=n)
    entry_bid = rng.uniform(8.0, 25.0, size=n)
    entry_ask = entry_bid * (1.0 + 1e-3)
    exit_bid = entry_bid * (1.0 + rng.normal(0.0, 0.015, size=n))
    exit_ask = exit_bid * (1.0 + 1e-3)
    b_ok = np.ones(n, dtype=bool)
    a_ok = np.ones(n, dtype=bool)
    f5_px = np.full(n, np.nan, dtype=np.float64)
    f5_dc = np.full(n, -1, dtype=np.int16)
    term_px = entry_bid * 0.92

    # 覆盖对侧封板 (own_side_ok)、同日 F5、跨 3 日 F5、以及期末未开板 open 估值
    a_ok[5] = False  # buy 侧 own_side_ok，sell 侧进入 F5
    f5_px[5] = entry_bid[5] * 1.08
    f5_dc[5] = np.int16(day_idx[5] + 2)

    b_ok[n_per * 4 + 3] = False  # buy 侧跨 3 日 F5
    f5_px[n_per * 4 + 3] = entry_bid[n_per * 4 + 3] * 0.85
    f5_dc[n_per * 4 + 3] = np.int16(day_idx[n_per * 4 + 3] + 3)

    b_ok[n_per * 7 + 1] = False  # buy 侧 open 估值（通过 term_px）
    a_ok[n_per * 7 + 1] = False
    f5_px[n_per * 7 + 1] = np.nan
    f5_dc[n_per * 7 + 1] = np.int16(-1)

    b_ok[n_per * 12 + 2] = False  # 同日 F5
    f5_px[n_per * 12 + 2] = entry_bid[n_per * 12 + 2] * 0.95
    f5_dc[n_per * 12 + 2] = np.int16(day_idx[n_per * 12 + 2])

    f5_mat_str = np.where(f5_dc >= 0, np.asarray(days, dtype=object)[np.maximum(f5_dc, 0)], "open")
    day_to_code = {d: i for i, d in enumerate(days)}

    for side in ("buy", "sell"):
        ref = compute_clean_label(
            dates=dates,
            entry_bid1=entry_bid,
            entry_ask1=entry_ask,
            exit_bid1=exit_bid,
            exit_ask1=exit_ask,
            exit_bid_ok=b_ok,
            exit_ask_ok=a_ok,
            side=side,
            slot_keys=None,
            industry_codes=ind_id,
            log_mcap=mcap,
            adj_ratio=np.ones(n, dtype=np.float64),
            f5_settlement_prices=f5_px,
            f5_maturity_dates=f5_mat_str,
            terminal_mark_prices=term_px,
            through_date="2025-09-30",
        )
        gross, resid, vol20, std_lbl, mat_c, f5_def, k_sha = _compute_clean_label_bucket_exact(
            day_idx=day_idx,
            ind_id=ind_id,
            log_mcap=mcap,
            entry_bid1=entry_bid,
            entry_ask1=entry_ask,
            exit_bid1=exit_bid,
            exit_ask1=exit_ask,
            exit_bid_ok=b_ok,
            exit_ask_ok=a_ok,
            side=side,
            f5_px=f5_px,
            f5_dcode=f5_dc,
            term_px=term_px,
            days_tuple=days,
            through_date="2025-09-30",
        )
        ref_mc = np.array([-1 if m_str == "open" else day_to_code[m_str] for m_str in ref.maturity_dates.tolist()], dtype=np.int16)
        assert k_sha == ref.kernel_sha256
        assert gross.tobytes() == ref.gross_clean_bp.tobytes()
        assert resid.tobytes() == ref.residual_bp.tobytes()
        assert vol20.tobytes() == ref.hist20d_slot_vol_bp.tobytes()
        assert std_lbl.tobytes() == ref.standardized_label.tobytes()
        np.testing.assert_array_equal(mat_c, ref_mc)
        np.testing.assert_array_equal(f5_def, ref.f5_deferred)


def test_compact_board_by_board_and_buffer_release_bit_exact():
    """验证紧凑 `_CompactCleanLabel`、边界覆写预缓存后释放源缓冲、按板串行执行及张量释放与常规路径逐位一致。"""
    tensors_a, _ = _build_synthetic_xshe_tensors()
    tensors_b, _ = _build_synthetic_xshe_tensors()
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)

    lgb_params = {
        "objective": "regression",
        "learning_rate": 0.1,
        "num_leaves": 7,
        "max_depth": 3,
        "min_data_in_leaf": 5,
        "max_bin": 31,
        "seed": 20261224,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
        "num_threads": 1,
    }
    _, _, priors_a = run_arm1a_clean_0935_baseline(
        tensors_a, sp_tbl, book_depth, lgb_params, 10, min_warmup_blocks=1
    )
    _, _, priors_b = run_arm1a_clean_0935_baseline(
        tensors_b, sp_tbl, book_depth, lgb_params, 10, min_warmup_blocks=1
    )

    doc_joint, _ = run_arm1b_fullday_multiclock_wakeup(
        tensors_a, sp_tbl, book_depth, priors_a, lgb_params, 10,
        min_warmup_blocks=1, board_by_board=False, release_tensors=False,
    )
    doc_serial, _ = run_arm1b_fullday_multiclock_wakeup(
        tensors_b, sp_tbl, book_depth, priors_b, lgb_params, 10,
        min_warmup_blocks=1, board_by_board=True, release_tensors=True,
    )

    assert doc_serial == doc_joint
    # 验证 release_tensors=True 已实际释放大张量并保留日历/股票元数据
    assert tensors_b.close_1m.size == 0
    assert tensors_b.amt_1m.size == 0
    assert tensors_b.mu20_amt_1m.size == 0
    assert tensors_b.l2_inc.size == 0
    assert len(tensors_b.szse344_by_day) == 0
    assert len(tensors_b.days) == len(tensors_a.days)
    assert len(tensors_b.oof_days) == len(tensors_a.oof_days)


def test_shm_cleanup_zero_leaks_on_normal_and_error(monkeypatch):
    """验证 SharedMemory 在正常执行与异常中断路径下均严格执行 close+unlink，零残留泄露。"""
    import os
    from multiprocessing import shared_memory
    import research.t0_eval_fixture.wave1_xshe as w

    created_names: set[str] = set()
    unlinked_names: set[str] = set()
    closed_names: set[str] = set()
    orig_shm = shared_memory.SharedMemory

    class _TrackedSHM(orig_shm):
        def __init__(self, name=None, create=False, size=0):
            super().__init__(name=name, create=create, size=size)
            if create:
                created_names.add(self.name)

        def close(self):
            closed_names.add(self.name)
            return super().close()

        def unlink(self):
            unlinked_names.add(self.name)
            return super().unlink()

    monkeypatch.setattr(w.shared_memory, "SharedMemory", _TrackedSHM)

    # 1) 测试 _pack_event_columns_into_single_shm + _evaluate_horizons_shm_parallel 在 POSIX/非POSIX 下零残留
    tensors, _ = _build_synthetic_xshe_tensors()
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    n_c = len(tensors.codes)
    day_idx = np.repeat(np.arange(len(tensors.days), dtype=np.int32), n_c)
    code_idx = np.tile(np.arange(n_c, dtype=np.int32), len(tensors.days))
    m_in = np.full(len(day_idx), IDX_0935, dtype=np.int32)
    m_out = np.full(len(day_idx), exit_minute_for_horizon(IDX_0935, "session_end"), dtype=np.int32)
    ec = resolve_entry_vectors(tensors, sp_tbl, day_idx, code_idx, m_in)
    qf = resolve_exit_and_f5_vectors(tensors, sp_tbl, day_idx, code_idx, m_in, m_out, entry_cache=ec)
    cols = _pack_events_arrays_for_block(
        tensors=tensors,
        oof_set=set(tensors.oof_days),
        day_idx=day_idx,
        code_idx=code_idx,
        m_in_arr=m_in,
        m_out_arr=m_out,
        qf=qf,
        net_edge_buy=np.full(len(day_idx), 10.0),
        net_edge_sell=np.full(len(day_idx), -5.0),
    )
    shm_obj, _ = w._pack_event_columns_into_single_shm(cols)
    try:
        assert shm_obj.name in created_names
    finally:
        shm_obj.close()
        shm_obj.unlink()
    assert created_names == unlinked_names
    assert created_names.issubset(closed_names)

    # 2) 验证 fit_multi_board_monthly_expanding_oof 在工兵抛异常时仍彻底 close+unlink 全部 SHM
    if os.name == "posix":
        class _BoomExecutor:
            def submit(self, fn, *args, **kwargs):
                raise RuntimeError("simulated worker boom")

        n = 64
        dates = np.asarray(
            [tensors.days[i // 8] for i in range(n)],
            dtype="<U10",
        )
        x_mat = np.ones((n, 4), dtype=np.float32)
        lbl = _CompactCleanLabel(
            dates=dates,
            slot_keys=np.full(n, "grid_01", dtype=object),
            side="buy",
            residual_bp=np.zeros(n, dtype=np.float64),
            hist20d_slot_vol_bp=np.full(n, 100.0, dtype=np.float64),
            standardized_label=np.zeros(n, dtype=np.float64),
            gross_clean_bp=np.zeros(n, dtype=np.float64),
            mat_code=np.array([i // 8 for i in range(n)], dtype=np.int16),
            f5_deferred=np.zeros(n, dtype=bool),
            days_tuple=tensors.days,
            kernel_sha256=eval_kernel_sha256(),
        )
        before_cnt = len(created_names)
        with pytest.raises(RuntimeError, match="simulated worker boom"):
            fit_multi_board_monthly_expanding_oof(
                {"00": {"dates": dates, "x_mat": x_mat, "targets": {"session_end__buy": lbl}}},
                {"objective": "regression", "num_threads": 4, "force_col_wise": True},
                5,
                min_warmup_blocks=1,
                executor=_BoomExecutor(),
                free_inputs_after_shm=True,
            )
        assert len(created_names) == before_cnt + 3
        assert created_names == unlinked_names
        assert created_names.issubset(closed_names)
        assert lbl.standardized_label is None
        assert lbl.hist20d_slot_vol_bp is None


def test_folds_from_sorted_day_idx_matches_gates_folds():
    """验证基于整数 `day_idx` 的 O(N) 折块切分与 `gates.folds` 在单调排序日期上逐项一致。"""
    from research.t0_eval_fixture.gates import folds
    from research.t0_eval_fixture.wave1_xshe import _folds_from_sorted_day_idx

    days = ("2024-04-08", "2024-04-15", "2024-05-06", "2024-06-03", "2024-07-01")
    day_idx = np.array([0, 0, 0, 1, 1, 2, 2, 2, 2, 3, 4, 4], dtype=np.int32)
    dates = np.asarray(days, dtype="<U10")[day_idx]
    assert _folds_from_sorted_day_idx(day_idx, days) == folds(dates)
    with pytest.raises(ValueError):
        _folds_from_sorted_day_idx(np.array([1, 0], dtype=np.int32), days)
