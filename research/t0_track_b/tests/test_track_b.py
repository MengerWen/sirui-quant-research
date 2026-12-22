"""轨道 B（wenjie 双市）全套单元回归与防错左移 v2 硬门禁测试。"""
from __future__ import annotations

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
    assert_individual_vol_scaling,
    assert_symmetric_arm_gating,
    compute_stock_ex_ante_vol_bp,
    eval_kernel_sha256,
    evaluate_dual_anchor,
)
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_V2_KERNEL_SHA256,
    TRACK_B_SYMMETRIC_GATING,
    _evaluate_dual_with_exact_next_snap,
    _ex_ante_fold_admission,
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
