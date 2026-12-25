"""波次 4 连续化引擎全量正反例单测（覆盖 AC1-AC5、W4-P1..W4-P19 与契约守门）。"""
from __future__ import annotations

import io
import json
from pathlib import Path
import pickle
from typing import Any
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import CausalLeakageError
from research.t0_eval_fixture.wenjie_s3_sse340_and_barra17_connector import (
    BARRA_17_STYLE_COLS,
    PITContractError,
    SSE340_DEFAULT_UNLOCK_CLOCK_NS,
    SSE340_EXPECTED_COL_COUNT,
    WenjieS3SSE340Barra17Connector,
    assert_barra_pit_t_minus_1_trading_day,
    assert_feature_columns_whitelist_and_blacklist,
    assert_minute_bar_causality,
    assert_pit_constituent_st_and_nullable_halted,
    assert_sse340_column_unlock_gate,
    filter_sse340_collection_before_open,
    pit_merge_asof_same_day,
    standardize_cross_section_pit,
)
from research.t0_relay_ledger.dynamic_t1_ledger import (
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FillEvent,
    INITIAL_EQUITY_RMB,
)
from research.t0_wave4_joint_oof import (
    CLOSE_CUTOFF_NS_145657,
    CheckpointIntegrityError,
    SIDAK_Z_K7,
    StoppingAndReplacementConfig,
    StreamingPairwiseCorrAccumulator,
    WAVE4_HORIZONS,
    aggregate_w4_p14_fold_audits,
    build_dual_anchor_horizon_targets,
    calibrate_phi_by_signal_tercile,
    calibrate_post_selection_horizon_d_val,
    censor_immature_f5_targets,
    compute_capital_regime_and_lambda,
    compute_continuous_price_cage,
    compute_encumbered_capital_rmb,
    compute_incumbent_release_rmb,
    compute_xshg_conservative_entry_px,
    deduplicate_clones_w4_p12,
    evaluate_continuation_decision,
    evaluate_rmb_replacement,
    evaluate_w4_p13_stagnation_gate,
    fit_predict_wave4_asymmetric_fold,
    fit_stratified_km_f5_tail_prior,
    legal_close_quantity,
    remaining_valid_horizons,
    replay_frozen_wave3_60m_baseline,
    scan_zero_sql_imports,
    solve_optimal_order_shares_q_star,
    verify_checkpoint_manifest,
    verify_wave4_joint_contracts,
    write_checkpoint_manifest,
)
from research.t0_wave4_joint_oof.orchestrator import (
    _run_w4_p15_extreme_stress_suite,
    execute_wave4_stage,
)

W4_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222")


def _parquet_bytes(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), buf)
    return buf.getvalue()


# =============================================================================
# W4-P1 / W4-P3：连续最优停时与零沉没成本延续锚点
# =============================================================================

def test_w4_p1_forbids_sunk_entry_cost_in_continuation() -> None:
    cfg = StoppingAndReplacementConfig()
    with pytest.raises(ValueError, match="W4-P1"):
        evaluate_continuation_decision(
            now_ns=10 * 3600 * 1_000_000_000,
            clock_source="grid18",
            mu_mid_lcb_by_horizon_bp={"15m": 2.0},
            sigma_delta_v_bp=1.0,
            p_hazard_adverse=0.0,
            consecutive_neg_checks=0,
            cfg=cfg,
            sunk_entry_cost_bp_must_be_zero=6.8,
        )


def test_w4_p3_stopping_cutoff_hazard_and_3s_no_reeval() -> None:
    cfg = StoppingAndReplacementConfig(kappa=0.5, hysteresis_checks_m=2, theta_hazard_escape=0.15)
    r_cut = evaluate_continuation_decision(
        now_ns=CLOSE_CUTOFF_NS_145657,
        clock_source="grid18",
        mu_mid_lcb_by_horizon_bp={"15m": 50.0},
        sigma_delta_v_bp=1.0,
        p_hazard_adverse=0.0,
        consecutive_neg_checks=0,
        cfg=cfg,
    )
    assert r_cut["action"] == "exit" and r_cut["reason"] == "close_cutoff_145657"
    assert remaining_valid_horizons(CLOSE_CUTOFF_NS_145657) == []

    r_3s_ok = evaluate_continuation_decision(
        now_ns=10 * 3600 * 1_000_000_000,
        clock_source="3s_snapshot",
        mu_mid_lcb_by_horizon_bp={"15m": -99.0},
        sigma_delta_v_bp=1.0,
        p_hazard_adverse=0.01,
        consecutive_neg_checks=0,
        cfg=cfg,
    )
    assert r_3s_ok["action"] == "hold" and r_3s_ok["model_reevaluated"] is False

    r_3s_esc = evaluate_continuation_decision(
        now_ns=10 * 3600 * 1_000_000_000,
        clock_source="3s_snapshot",
        mu_mid_lcb_by_horizon_bp={"15m": 10.0},
        sigma_delta_v_bp=1.0,
        p_hazard_adverse=0.20,
        consecutive_neg_checks=0,
        cfg=cfg,
    )
    assert r_3s_esc["action"] == "exit" and r_3s_esc["reason"] == "hazard_escape"

    r_h1 = evaluate_continuation_decision(
        now_ns=10 * 3600 * 1_000_000_000,
        clock_source="grid18",
        mu_mid_lcb_by_horizon_bp={"5m": -2.0},
        sigma_delta_v_bp=1.0,
        p_hazard_adverse=0.0,
        consecutive_neg_checks=0,
        cfg=cfg,
    )
    assert r_h1["action"] == "hold" and r_h1["new_consecutive_neg_checks"] == 1
    r_h2 = evaluate_continuation_decision(
        now_ns=10 * 3600 * 1_000_000_000,
        clock_source="confirmed_wakeup",
        mu_mid_lcb_by_horizon_bp={"5m": -2.0},
        sigma_delta_v_bp=1.0,
        p_hazard_adverse=0.0,
        consecutive_neg_checks=r_h1["new_consecutive_neg_checks"],
        cfg=cfg,
    )
    assert r_h2["action"] == "exit" and r_h2["reason"] == "hysteresis_stopping_exit"


# =============================================================================
# W4-P4 / W4-P5 / W4-P6 / W4-P7：互斥资金体制、价格笼子、卖先仅释放余量与人民币换仓
# =============================================================================

def test_w4_p4_mutual_exclusion_and_rules_2023_price_cage() -> None:
    idle = compute_capital_regime_and_lambda(free_rmb=100_000.0, best_challenger_required_rmb=99_000.0, challenger_edge_bp_per_min=5.0)
    assert idle["regime"] == "idle_cash" and idle["lambda_t_bp_per_min"] == 0.0 and idle["replacement_allowed"] is False

    tight = compute_capital_regime_and_lambda(free_rmb=10_000.0, best_challenger_required_rmb=50_000.0, challenger_edge_bp_per_min=2.5)
    assert tight["regime"] == "cash_constrained" and tight["lambda_t_bp_per_min"] == 2.5 and tight["replacement_allowed"] is True

    assert compute_continuous_price_cage(10.0, "buy", "00", 9.0, 11.0) == pytest.approx(10.20)
    assert compute_continuous_price_cage(2.0, "buy", "00", 1.8, 2.2) == pytest.approx(2.10)
    assert compute_continuous_price_cage(2.0, "buy", "688", 1.6, 2.4) == pytest.approx(2.04)
    assert compute_continuous_price_cage(2.0, "sell", "00", 1.8, 2.2) == pytest.approx(1.90)
    assert compute_continuous_price_cage(2.0, "sell", "688", 1.6, 2.4) == pytest.approx(1.96)


def test_w4_p5_p6_p7_opus_numeric_counterexamples() -> None:
    c_b, cage_px = compute_encumbered_capital_rmb(
        side="buy", qty=10_000, base_price=10.0, board="00", limit_down_px=9.0, limit_up_px=11.0
    )
    assert cage_px == pytest.approx(10.20)
    assert c_b == pytest.approx(10_000 * 10.20 * (1.0 + 0.9e-4), abs=1e-2)

    r_sell_surplus = compute_incumbent_release_rmb(
        incumbent_side="sell", filled_shares=10_000, fill_px=10.0, limit_up_px=11.0, is_limit_locked=False
    )
    assert r_sell_surplus == pytest.approx(10_000.90, abs=1e-2)
    assert compute_incumbent_release_rmb(
        incumbent_side="sell", filled_shares=10_000, fill_px=10.0, limit_up_px=11.0, is_limit_locked=True
    ) == 0.0

    r_buy_exit = compute_incumbent_release_rmb(
        incumbent_side="buy", filled_shares=10_000, fill_px=10.0, limit_up_px=11.0, is_limit_locked=False
    )
    assert r_buy_exit == pytest.approx(99_941.00, abs=1e-2)

    rej = evaluate_rmb_replacement(
        free_rmb=1_000.0,
        challenger_side="buy",
        challenger_qty_desired=400,
        challenger_base_px=10.0,
        challenger_board="00",
        challenger_ld_px=9.0,
        challenger_lu_px=11.0,
        challenger_net_edge_lcb_after_ack_bp=50.0,
        incumbent_side="buy",
        incumbent_notional_rmb=100_000.0,
        incumbent_filled_shares=10_000,
        incumbent_expected_exit_px=10.0,
        incumbent_limit_up_px=11.0,
        incumbent_is_limit_locked=False,
        incumbent_rem_hold_bp=6.0,
        incumbent_exit_cost_ucb_bp=5.0,
        switch_hysteresis_rmb=50.0,
    )
    assert rej["replace"] is False
    assert rej["net_gain_rmb"] == pytest.approx(20.0 - 110.0, abs=1e-4)
    assert rej["exit_mode_a"] == "immediate_sweep"
    assert rej["wait_for_ack_ns_a"] is True

    lck = evaluate_rmb_replacement(
        free_rmb=1_000.0,
        challenger_side="buy",
        challenger_qty_desired=1_000,
        challenger_base_px=10.0,
        challenger_board="00",
        challenger_ld_px=9.0,
        challenger_lu_px=11.0,
        challenger_net_edge_lcb_after_ack_bp=200.0,
        incumbent_side="sell",
        incumbent_notional_rmb=50_000.0,
        incumbent_filled_shares=5_000,
        incumbent_expected_exit_px=11.0,
        incumbent_limit_up_px=11.0,
        incumbent_is_limit_locked=True,
        incumbent_rem_hold_bp=0.0,
        incumbent_exit_cost_ucb_bp=0.0,
    )
    assert lck["replace"] is False and lck["r_a_expected_rmb"] == 0.0 and lck["exit_mode_a"] == "blocked_limit_lock"


# =============================================================================
# AC3 / W4-P8 / W4-P9 / AC5：连续 q*、phi 预热防线、LegalClose 与零股残余
# =============================================================================

def test_w4_p8_q_star_continuous_sizing_and_phi_firewall() -> None:
    with pytest.raises(CausalLeakageError):
        calibrate_phi_by_signal_tercile(
            dates=["2024-06-28", "2024-07-01"],
            signal_strength=[1.0, 2.0],
            depth_retention_ratio=[0.6, 0.8],
        )
    with pytest.raises(CausalLeakageError):
        solve_optimal_order_shares_q_star(
            board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
            gross_edge_lcb_bp=40.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
            d10_opp_rmb=300_000.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
            free_cash_rmb=1_000_000.0, decision_at_ns=100, max_input_avail_ns=101,
        )
    q_star = solve_optimal_order_shares_q_star(
        board="688", side="buy", ref_price=50.0, limit_down_px=40.0, limit_up_px=60.0,
        gross_edge_lcb_bp=35.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=400_000.0, prior_20d_3m_turnover_med_rmb=5_000_000.0,
        free_cash_rmb=2_000_000.0, phi=0.70,
    )
    assert q_star.q_star >= 200
    assert q_star.planned_notional_rmb <= min(0.25 * 400_000.0 * 0.70, 100_000.0) + 1e-6
    assert q_star.marginal_t0_capacity_bp_per_rmb != 0.0

    q_cap_legacy = solve_optimal_order_shares_q_star(
        board="688", side="buy", ref_price=2000.0, limit_down_px=1600.0, limit_up_px=2400.0,
        gross_edge_lcb_bp=50.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=10_000_000.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
        free_cash_rmb=5_000_000.0, phi=0.70, max_calibration_cap_rmb=100_000.0,
    )
    assert q_cap_legacy.q_star == 0 and q_cap_legacy.reason == "below_star_200_min_lot"

    q_cap_unlocked = solve_optimal_order_shares_q_star(
        board="688", side="buy", ref_price=2000.0, limit_down_px=1600.0, limit_up_px=2400.0,
        gross_edge_lcb_bp=50.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=10_000_000.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
        free_cash_rmb=5_000_000.0, phi=0.70,
    )
    assert q_cap_unlocked.q_star >= 200 and q_cap_unlocked.planned_notional_rmb <= 1_000_000.0 + 1e-6

    q_cap_6k = solve_optimal_order_shares_q_star(
        board="688", side="buy", ref_price=6000.0, limit_down_px=4800.0, limit_up_px=7200.0,
        gross_edge_lcb_bp=50.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=10_000_000.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
        free_cash_rmb=5_000_000.0, phi=0.70,
    )
    assert q_cap_6k.q_star == 0 and q_cap_6k.reason == "below_star_200_min_lot"


def test_w4_p9_legal_close_137_shares_and_ledger_rebalance_pending() -> None:
    lc = legal_close_quantity(market="XSHE", board="00", side="sell", filled_shares=137, sellable_shares=10_000)
    assert lc.close_shares == 100 and lc.residual_shares == 37 and lc.is_odd_lot_residual is True
    lc_star = legal_close_quantity(market="XSHG", board="688", side="sell", filled_shares=237, sellable_shares=10_000)
    assert lc_star.close_shares == 237 and lc_star.residual_shares == 0

    t0 = 10 * 3600 * 1_000_000_000
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=INITIAL_EQUITY_RMB - 100_000.0,
        initial_settled_shares={"000001": 10_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"},
    )
    ok_b, rsn_b = ledger.submit_buy_first_entry(
        order_id="o1", leg_id="l1", code="000001", qty=200,
        order_limit_px=10.20, t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
    )
    assert ok_b, rsn_b
    ledger.on_buy_first_entry_fill(
        FillEvent(
            order_id="o1", leg_role="buy_first_entry", code="000001", side="buy",
            t_order_send_ns=t0 + 1_000_000, t_fill_exch_ns=t0 + 2_000_000,
            t_ack_ns=t0 + 52_000_000, filled_shares=137, fill_px=10.0, fee_rmb=137 * 10.0 * 0.9e-4,
        )
    )
    ledger.on_buy_first_entry_ack("o1", t0 + 52_000_000)
    ok_x, rsn_x = ledger.submit_buy_first_exit(
        order_id="o1_x", leg_id="l1", qty=100, t_order_send_ns=t0 + 60_000_000_000,
    )
    assert ok_x, rsn_x
    ledger.on_buy_first_exit_fill(
        FillEvent(
            order_id="o1_x", leg_role="buy_first_exit", code="000001", side="sell",
            t_order_send_ns=t0 + 60_000_000_000, t_fill_exch_ns=t0 + 60_001_000_000,
            t_ack_ns=t0 + 60_051_000_000, filled_shares=100, fill_px=10.05, fee_rmb=100 * 10.05 * 5.9e-4,
        )
    )
    ledger.on_buy_first_exit_ack("o1_x", t0 + 60_051_000_000)
    ledger.route_odd_lot_residual_to_rebalance_pending("l1", 37, t0 + 60_051_000_000)
    assert ledger.rebalance_pending_shares["000001"] == 37
    assert ledger.snapshot().conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB
    ledger.mark_stock_price("000001", 10.50, t0 + 60_052_000_000)
    assert ledger.cum_rebalance_pending_mtm_pnl_rmb == pytest.approx(37 * 0.50, abs=1e-6)
    assert ledger.snapshot().conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB


# =============================================================================
# W4-P10：分层 KM 右截尾与投毒不变性（D_core 与 D_val 均适用）
# =============================================================================

def test_w4_p10_km_censoring_poison_invariance_zero_drop() -> None:
    n = 30
    day_idx = np.arange(n, dtype=np.int64)
    f5_settle = np.minimum(n, day_idx + 1)
    is_locked = np.zeros(n, dtype=bool)
    is_locked[[2, 5, 8, 11, 14, 17, 29]] = True
    cut_ret = np.full(n, -200.0)
    real_ret_a = np.full(n, -320.0)
    real_ret_b = real_ret_a.copy()
    real_ret_b[29] = +99_999.0
    mkts = np.full(n, "XSHE", dtype=object)
    brds = np.full(n, "00", dtype=object)

    p_a = fit_stratified_km_f5_tail_prior(
        day_idx=day_idx, f5_settle_day_idx=f5_settle, is_f5_locked=is_locked,
        cutoff_limit_ret_bp=cut_ret, realized_f5_ret_bp=real_ret_a,
        markets=mkts, boards=brds, boundary_day_idx=30, purge_days=1,
    )
    p_b = fit_stratified_km_f5_tail_prior(
        day_idx=day_idx, f5_settle_day_idx=f5_settle, is_f5_locked=is_locked,
        cutoff_limit_ret_bp=cut_ret, realized_f5_ret_bp=real_ret_b,
        markets=mkts, boards=brds, boundary_day_idx=30, purge_days=1,
    )
    y_a, mask_a, aud_a = censor_immature_f5_targets(
        raw_target_bp=real_ret_a, cutoff_limit_ret_bp=cut_ret,
        day_idx=day_idx, f5_settle_day_idx=f5_settle, is_f5_locked=is_locked,
        markets=mkts, boards=brds, prior=p_a, split_name="D_val",
    )
    y_b, _, _ = censor_immature_f5_targets(
        raw_target_bp=real_ret_b, cutoff_limit_ret_bp=cut_ret,
        day_idx=day_idx, f5_settle_day_idx=f5_settle, is_f5_locked=is_locked,
        markets=mkts, boards=brds, prior=p_b, split_name="D_val",
    )
    assert aud_a["rows_dropped"] == 0 and len(y_a) == n
    assert bool(mask_a[29]) is True
    np.testing.assert_allclose(y_a, y_b, rtol=0.0, atol=0.0)
    assert y_a[29] == pytest.approx(-320.0, abs=1e-6)

    # 非锁死日内平仓腿（f5_settle == day_idx, is_f5_locked == False）即使紧邻边界 B-1 也不得被截尾覆盖
    f5_intraday = day_idx.copy()
    raw_ok = np.linspace(-10.0, 25.0, n)
    y_ok, mask_ok, _ = censor_immature_f5_targets(
        raw_target_bp=raw_ok, cutoff_limit_ret_bp=cut_ret,
        day_idx=day_idx, f5_settle_day_idx=f5_intraday, is_f5_locked=np.zeros(n, dtype=bool),
        markets=mkts, boards=brds, prior=p_a, split_name="D_core",
    )
    assert not bool(np.any(mask_ok))
    np.testing.assert_allclose(y_ok, raw_ok, rtol=0.0, atol=0.0)


# =============================================================================
# W4-P11：SSE340 预开过滤、barra_pit NaT industry_source_date 与 7 重断言
# =============================================================================

def test_w4_p11_sse340_preopen_filter_and_all_7_assertions() -> None:
    cols = [f"sse_f_{i}__win_0930_0935" for i in range(SSE340_EXPECTED_COL_COUNT)]
    raw_coll = json.dumps({
        "schema_version": 1,
        "exchange": "XSHG",
        "columns": cols,
        "banks": [
            {"root": "/home/wenjie/hdd-store/outputs/sirui/bank0", "dates": ["2024-01-02", "2025-09-30", "2025-10-09"]},
            {"root": "/home/wenjie/hdd-store/outputs/sirui/bank1", "dates": ["2026-07-01"]},
        ],
    }).encode("utf-8")
    filtered, aud = filter_sse340_collection_before_open(raw_coll, max_date=DEV_MAX_DATE)
    assert aud["dropped_bank_indices"] == [1]
    assert aud["max_retained_date"] == "2025-09-30"
    assert "2025-10-09" not in filtered["day_to_s3_shard_key"]

    cal = ["2023-12-29", "2024-01-02", "2024-01-03"]
    with pytest.raises(PITContractError):
        assert_barra_pit_t_minus_1_trading_day(["2024-01-02"], ["2024-01-02"], cal)
    assert assert_barra_pit_t_minus_1_trading_day(["2024-01-02"], ["2023-12-29"], cal, codes=["000001"])["passed"]

    with pytest.raises(PITContractError):
        assert_sse340_column_unlock_gate({"x__win_0930_0935": [1.5]}, [SSE340_DEFAULT_UNLOCK_CLOCK_NS - 1], assert_pre_masked=True)

    with pytest.raises(PITContractError):
        assert_feature_columns_whitelist_and_blacklist(["raw_return"], whitelist={"raw_return"})
    for bad_c in ("target_bp", "target", "y_target", "realized_return", "realized_pnl", "f_realized_ret", "fwd_5m", "my_label"):
        with pytest.raises(PITContractError):
            assert_feature_columns_whitelist_and_blacklist([bad_c], whitelist={bad_c})
    legit_sse_cols = [
        "f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935",
        "f88_algo_realized_semivariance_balance__side_buy__den_all_orders__win_0930_0935",
        "f93_algo_spread_normalized_realized_volatility__side_buy__den_all_orders__win_0930_0935",
    ]
    assert assert_feature_columns_whitelist_and_blacklist(legit_sse_cols, whitelist=set(legit_sse_cols))["passed"]

    with pytest.raises(PITContractError):
        assert_minute_bar_causality([10_000_000_000], [14_000_000_000], is_cross_market_futures=True)

    with pytest.raises(PITContractError):
        assert_pit_constituent_st_and_nullable_halted(
            ["2024-01-02"], cal, constituent_snapshot_dates=["2023-12-29"],
            st_snapshot_dates=["2023-12-29"], halted=[None], fail_closed_mode="raise",
        )

    with pytest.raises(PITContractError):
        standardize_cross_section_pit(
            [1.0, 2.0], dates=["2024-01-02", "2024-01-03"], decision_at_ns=[100, 100],
            mode="same_timestamp", fit_dates=["2024-01-02", "2024-01-03"], fit_timestamps_ns=[100, 100],
        )

    ldf = pd.DataFrame({"date": ["2024-01-02"], "code": ["000001"], "t": [100]})
    rdf = pd.DataFrame({"date": ["2024-01-02"], "code": ["000001"], "t": [90], "v": [1.0]})
    with pytest.raises(PITContractError):
        pit_merge_asof_same_day(ldf, rdf, left_time_col="t", right_time_col="t", tolerance_ns=20, direction="forward")
    m_df, a7 = pit_merge_asof_same_day(ldf, rdf, left_time_col="t", right_time_col="t", tolerance_ns=20)
    assert a7["passed"] and len(m_df) == 1


def test_w4_p11_barra_nat_industry_source_date_allowed_but_future_rejected() -> None:
    cal = ["2023-12-29", "2024-01-02"]
    b_row = {c: [0.1, 0.2] for c in BARRA_17_STYLE_COLS}
    b_df = pd.DataFrame({"date": ["2023-12-29", "2023-12-29"], "code": ["600000", "600001"], "market": ["XSHG", "XSHG"], **b_row})
    r_ok = pd.DataFrame({
        "date": ["2023-12-29", "2023-12-29"],
        "code": ["600000", "600001"],
        "market": ["XSHG", "XSHG"],
        "industry": ["银行", "银行"],
        "is_suspended": [False, False],
        "industry_source_date": [pd.Timestamp("2023-12-29"), pd.NaT],
    })
    store_ok = {
        "p/barra_exposure/2023-12.parquet": _parquet_bytes(b_df),
        "p/daily_ref/stock/2023-12.parquet": _parquet_bytes(r_ok),
    }
    conn_ok = WenjieS3SSE340Barra17Connector(trading_calendar=cal, barra_s3_prefix="p", s3_getter=store_ok.get)
    _, aud_ok = conn_ok.load_barra17_and_sw_industry(target_dates=["2024-01-02"], market="XSHG")
    assert aud_ok["assertion_1"]["industry_source_date_null_rows"] == 1
    assert aud_ok["assertion_1"]["industry_source_date_checked"] is True

    r_bad = r_ok.copy()
    r_bad.loc[0, "industry_source_date"] = pd.Timestamp("2024-01-02")
    store_bad = {
        "p/barra_exposure/2023-12.parquet": _parquet_bytes(b_df),
        "p/daily_ref/stock/2023-12.parquet": _parquet_bytes(r_bad),
    }
    conn_bad = WenjieS3SSE340Barra17Connector(trading_calendar=cal, barra_s3_prefix="p", s3_getter=store_bad.get)
    with pytest.raises(PITContractError, match="申万行业快照越过 T-1 交易日"):
        conn_bad.load_barra17_and_sw_industry(target_dates=["2024-01-02"], market="XSHG")


# =============================================================================
# W4-P12：流式 NaN 感知成对相关矩阵对拍 (< 1e-10) 与克隆去重
# =============================================================================

def test_w4_p12_streaming_corr_parity_and_clone_dedup() -> None:
    rng = np.random.default_rng(7)
    x = rng.normal(loc=1e4, scale=2.0, size=(600, 5))
    x[:, 1] = x[:, 0] * 0.99 + rng.normal(0, 0.05, size=600)
    x[:, 2] = x[:, 0] * 0.50 + rng.normal(0, 2.0, size=600)
    x[rng.random(x.shape) < 0.12] = np.nan

    names = ["sse_clone", "w4_s1_keep", "w3_keep", "barra_x", "sse_other"]
    acc = StreamingPairwiseCorrAccumulator(names)
    acc.update(x[:200])
    acc.update(x[200:450])
    acc.update(x[450:])
    got = acc.finalize_corr_matrix(min_overlap=20)

    for i in range(5):
        for j in range(5):
            ok = np.isfinite(x[:, i]) & np.isfinite(x[:, j])
            ref = float(np.corrcoef(x[ok, i], x[ok, j])[0, 1])
            assert abs(got[i, j] - ref) < 1e-10

    dedup = deduplicate_clones_w4_p12(
        got, names, priority_order=["w4_s1_keep", "w3_keep", "barra_x", "sse_clone", "sse_other"], clone_threshold=0.95
    )
    assert "w4_s1_keep" in dedup["kept_features"]
    assert "sse_clone" not in dedup["kept_features"]
    assert "w3_keep" in dedup["kept_features"]
    assert dedup["hard_pruned_non_clones"] == 0


# =============================================================================
# W4-P13 / W4-P18 / W4-P15 / W4-P16 / W4-P17 / W4-P19
# =============================================================================

def test_w4_p13_p18_non_resetting_streak_and_pure_t0_metric_lock(tmp_path: Path) -> None:
    dates = [f"2024-07-{d:02d}" for d in range(1, 21)]
    w3 = {"arm_a": [1.0] * 20}
    w4 = {"arm_a": [0.9] * 20}
    with pytest.raises(ValueError, match="W4-P18"):
        evaluate_w4_p13_stagnation_gate(
            dates=dates, wave4_pure_t0_daily_bp_by_arm=w4, wave3_pure_t0_daily_bp_by_arm=w3,
            metric_name="total_pnl_bp",
        )
    gate = evaluate_w4_p13_stagnation_gate(
        dates=dates, wave4_pure_t0_daily_bp_by_arm=w4, wave3_pure_t0_daily_bp_by_arm=w3,
        global_consecutive_nonpositive_entering=1,
        hypothesis_family_wave4="brand_new_renamed_family",
    )
    assert gate["schema"] == "t0fp.wave4.gate_g2_first_principles_triage.v3"
    assert gate["hypothesis_family_renamed"] is True
    assert gate["reset_counter_on_rename"] is False
    assert gate["gate_g2_decision"] == "branch_circuit_break"
    assert gate["branch_circuit_break"] is True
    assert gate["stagnation_circuit_breaker"] is True
    assert gate["hard_stop_before_wave5"] is True

    w3_summary_p = tmp_path / "wave3_summary.json"
    w3_summary_p.write_text(
        json.dumps({
            "primary_selection_horizon": "60m",
            "n_oof_days": 308,
            "arms": {"arm_a": {"daily_mean_pure_t0_net_bp": 0.5}},
        }),
        encoding="utf-8",
    )
    replayer = replay_frozen_wave3_60m_baseline(dry_run=True, wave3_summary_path=w3_summary_p)
    assert replayer["dry_run"] is True and replayer["oof_executed"] is False
    with pytest.raises(PermissionError):
        replay_frozen_wave3_60m_baseline(dry_run=False, wave3_summary_path=w3_summary_p)
    live_rep = replay_frozen_wave3_60m_baseline(
        dry_run=False,
        wave3_summary_path=w3_summary_p,
        authorize_step4b_exam=True,
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm=w4,
        wave3_pure_t0_daily_bp_by_arm=w3,
    )
    assert live_rep["stagnation_gate"]["stagnation_circuit_breaker"] is True


def test_w4_p15_checkpoint_manifest_and_extreme_stress_suite(tmp_path: Path) -> None:
    p = tmp_path / "fold0.pkl"
    p.write_bytes(pickle.dumps({"ok": True}))
    mp = tmp_path / "checkpoint_manifest.json"
    write_checkpoint_manifest(mp, git_revision="abc123", config_obj={"k": 1}, pkl_paths=[p])
    assert verify_checkpoint_manifest(mp, pkl_dir=tmp_path, expected_git_revision="abc123")["verified"] is True
    p.write_bytes(p.read_bytes() + b"\x00")
    with pytest.raises(CheckpointIntegrityError):
        verify_checkpoint_manifest(mp, pkl_dir=tmp_path, expected_git_revision="abc123")

    stress = _run_w4_p15_extreme_stress_suite()
    assert stress["passed"] is True
    assert stress["odd_lot_137_close_shares"] == 100
    assert stress["odd_lot_137_residual_shares"] == 37
    assert stress["cffex_limit_lock_blocked_events"] >= 1
    assert stress["cffex_forced_carry_events"] >= 1
    assert stress["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_w4_p16_xshg_latency_floor_and_no_1m_kbar_substitution() -> None:
    px_buy, diag = compute_xshg_conservative_entry_px(
        board="60", side="buy", pre_bid1=10.00, pre_ask1=10.01,
        entry_1m_vwap=10.02, limit_down_px=9.00, limit_up_px=11.00,
        r7_by_market_board={"XSHG.60": {"adverse_bin_taker_cost_bp": 9.035, "mean_maker_half_spread_bp": 6.481}},
    )
    assert px_buy > 10.01
    assert diag["r7_latency_excess_bp"] >= diag["half_tick_floor_bp"]

    with pytest.raises(CausalLeakageError):
        build_dual_anchor_horizon_targets(
            market="XSHG", side="buy",
            pre_bid1=np.array([10.0]), pre_ask1=np.array([10.01]),
            entry_next_bid1=np.array([np.nan]), entry_next_ask1=np.array([np.nan]),
            entry_buy_sweep_extra_bp=np.array([np.nan]), entry_sell_sweep_extra_bp=np.array([np.nan]),
            entry_1m_vwap=np.array([10.01]), spread_bp=np.array([10.0]),
            limit_down_px=np.array([9.0]), limit_up_px=np.array([11.0]),
            exit_by_horizon={"3m": {"bid1": np.array([10.02]), "ask1": np.array([10.03])}},
            horizon_source_types={"3m": "1m_kbar_vwap"},
            day_idx=np.array([0]), f5_settle_day_idx=np.array([1]),
            is_f5_locked=np.array([False]),
            cutoff_limit_ret_bp=np.array([-200.0]), realized_f5_ret_bp=np.array([-200.0]),
            markets=["XSHG"], boards=["60"], boundary_day_idx=5,
        )


def test_w4_p14_3seed_dataset_reuse_lcb_and_empty_fold_contract() -> None:
    rng = np.random.default_rng(42)
    n = 160
    X = rng.normal(size=(n, 6)).astype(np.float32)
    fnames = ["f0", "f1", "f2", "f3", "l2_pre60s_a", "l2_pre60s_b"]
    pb = np.full(n, 10.0)
    pa_q = np.full(n, 10.01)
    ld = np.full(n, 9.0)
    lu = np.full(n, 11.0)
    exit_15m_bid = 10.0 + rng.normal(0, 0.03, n)
    exit_15m_ask = 10.01 + rng.normal(0, 0.03, n)
    # 注入部分 NaN 使 ds_core.subset(fin_idx) 在更小 n_samples 下触发 feature_pre_filter=False 回归检验
    exit_15m_bid[:30] = np.nan
    exit_15m_ask[:30] = np.nan
    exit_map = {
        "15m": {"bid1": exit_15m_bid, "ask1": exit_15m_ask},
        "60m": {"bid1": 10.0 + rng.normal(0, 0.05, n), "ask1": 10.01 + rng.normal(0, 0.05, n)},
    }
    h_src = {h: ("r_clock_l10" if h in exit_map else "unavailable") for h in WAVE4_HORIZONS}
    tc = build_dual_anchor_horizon_targets(
        market="XSHE", side="buy", pre_bid1=pb[:100], pre_ask1=pa_q[:100],
        entry_next_bid1=pb[:100], entry_next_ask1=pa_q[:100],
        entry_buy_sweep_extra_bp=np.zeros(100), entry_sell_sweep_extra_bp=np.zeros(100),
        entry_1m_vwap=pb[:100], spread_bp=np.full(100, 10.0), limit_down_px=ld[:100], limit_up_px=lu[:100],
        exit_by_horizon={h: {k: v[:100] for k, v in d.items()} for h, d in exit_map.items()},
        horizon_source_types=h_src, day_idx=np.arange(100) // 10, f5_settle_day_idx=np.arange(100) // 10 + 1,
        is_f5_locked=np.zeros(100, dtype=bool), cutoff_limit_ret_bp=np.full(100, -200.0),
        realized_f5_ret_bp=np.full(100, -200.0), markets=["XSHE"] * 100, boards=["00"] * 100, boundary_day_idx=10,
    )
    tv = build_dual_anchor_horizon_targets(
        market="XSHE", side="buy", pre_bid1=pb[100:], pre_ask1=pa_q[100:],
        entry_next_bid1=pb[100:], entry_next_ask1=pa_q[100:],
        entry_buy_sweep_extra_bp=np.zeros(60), entry_sell_sweep_extra_bp=np.zeros(60),
        entry_1m_vwap=pb[100:], spread_bp=np.full(60, 10.0), limit_down_px=ld[100:], limit_up_px=lu[100:],
        exit_by_horizon={h: {k: v[100:] for k, v in d.items()} for h, d in exit_map.items()},
        horizon_source_types=h_src, day_idx=np.arange(100, 160) // 10, f5_settle_day_idx=np.arange(100, 160) // 10 + 1,
        is_f5_locked=np.zeros(60, dtype=bool), cutoff_limit_ret_bp=np.full(60, -200.0),
        realized_f5_ret_bp=np.full(60, -200.0), markets=["XSHE"] * 60, boards=["00"] * 60, boundary_day_idx=16,
        km_prior=tc["km_prior"],
    )
    out = fit_predict_wave4_asymmetric_fold(
        market="XSHE", regime="confirmed_wakeup", side="buy", feature_names=fnames,
        X_core=X[:100], X_val=X[100:], X_test=X[140:], targets_core=tc, targets_val=tv,
        val_dates=[f"2024-06-{(i // 10) + 10:02d}" for i in range(60)],
        threads_per_worker=1, num_boost_round=10, early_stopping_rounds=5,
        ensemble_specs=((0, 7, 3), (101, 7, 3), (202, 7, 3)),
        min_bin_obs=20,
    )
    assert out["fold_audit"]["l2_pre60s_physically_dropped"] is True
    assert out["fold_audit"]["ensemble_size"] == 3
    assert out["fold_audit"]["dataset_reused_count"] == 12
    assert out["fold_audit"]["pava_uses_insample_tr_pred"] is False
    assert "15m" in out["pred_entry_lcb_test"] and len(out["pred_entry_lcb_test"]["15m"]) == 20

    empty_out = fit_predict_wave4_asymmetric_fold(
        market="XSHE", regime="grid18", side="sell", feature_names=fnames,
        X_core=X[:100], X_val=X[100:], X_test=X[140:], targets_core=tc, targets_val=tv,
        val_dates=["2024-06-25"] * 60, admitted_col_indices=[], threads_per_worker=1,
    )
    assert empty_out["fold_audit"]["skipped"] is True
    assert empty_out["fold_audit"]["pava_calibration_source"] == "skipped_empty_admitted"
    assert empty_out["fold_audit"]["pava_uses_insample_tr_pred"] is False
    assert aggregate_w4_p14_fold_audits([out["fold_audit"], empty_out["fold_audit"]])["passed"] is True
    with pytest.raises(CausalLeakageError):
        aggregate_w4_p14_fold_audits([{"skipped": False, "pava_uses_insample_tr_pred": True, "pava_calibration_source": "purged_out_of_core_d_val"}])

    cal = calibrate_post_selection_horizon_d_val(
        val_raw_pred_by_h={"15m": np.array([1.0, 2.0])},
        val_true_by_h={"15m": np.array([1.5, 2.5])},
        val_dates=["2024-06-25", "2024-06-26"], min_bin_obs=30,
    )
    assert cal["pava_calibration_source"] == "sidak_z_2_44_fallback" and cal["sidak_z"] == SIDAK_Z_K7


def test_w4_p17_cffex_limit_lock_and_w4_p19_stream_serialization() -> None:
    t0 = 10 * 3600 * 1_000_000_000
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=INITIAL_EQUITY_RMB - 1_000_000.0,
        initial_settled_shares={"000001": 100_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"},
        allow_intraday_futures_hedge=True,
        dynamic_hedge_instruments=(("IF", 300.0),),
        dynamic_hedge_initial_marks={"IF": 3500.0},
    )
    ok_b, rsn_b = ledger.submit_buy_first_entry(
        order_id="h1", leg_id="hl1", code="000001", qty=50_000,
        order_limit_px=10.20, t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, beta_h=1.0,
    )
    assert ok_b, rsn_b
    ledger.on_buy_first_entry_fill(
        FillEvent(
            order_id="h1", leg_role="buy_first_entry", code="000001", side="buy",
            t_order_send_ns=t0 + 1_000_000, t_fill_exch_ns=t0 + 2_000_000,
            t_ack_ns=t0 + 52_000_000, filled_shares=50_000, fill_px=10.0, fee_rmb=50_000 * 10.0 * 0.9e-4,
        )
    )
    ledger.on_buy_first_entry_ack("h1", t0 + 52_000_000)
    ledger.rebalance_dynamic_hedge(
        t0 + 53_000_000,
        futures_marks={"IF": 3500.0},
        futures_limit_states={"IF": {"limit_up_locked": False, "limit_down_locked": True}},
    )
    assert ledger.cffex_limit_lock_blocked_events >= 1
    assert ledger.snapshot().conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB

    ledger_stream = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=INITIAL_EQUITY_RMB - 1_000_000.0,
        initial_settled_shares={"000001": 100_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"},
        allow_intraday_futures_hedge=True,
        dynamic_hedge_instruments=(("IF", 300.0),),
        dynamic_hedge_initial_marks={"IF": 3500.0},
    )
    res = ledger_stream.run_signal_stream(
        trading_dates=["2024-06-27"],
        signals=[],
        daily_close_marks={"2024-06-27": {"000001": 10.0}},
        daily_futures_marks={"2024-06-27": {"IF": 3500.0}},
        daily_futures_limit_states={"2024-06-27": {"IF": {"limit_up_locked": True, "limit_down_locked": False}}},
    )
    for k in ("inventory_insufficient_rejects", "cash_insufficient_rejects", "odd_lot_residual_shares"):
        assert k in res["summary"]
    daily_bp = [r["day_pure_t0_net_bp"] for r in res["daily_records"]]
    assert len(daily_bp) == 1


def test_step4b_refuses_without_authorization(tmp_path: Path) -> None:
    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")
    stage = tmp_path / "inputs"
    stage.mkdir()
    for src in (
        RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
        RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
        RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
    ):
        (stage / src.name).write_bytes(src.read_bytes())
    with pytest.raises(PermissionError):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=stage, out_dir=tmp_path / "out")


def test_wave4_contracts_zero_sql_and_frozen_hashes() -> None:
    assert scan_zero_sql_imports(W4_ROOT) == []
    if (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        rcpt = verify_wave4_joint_contracts()
        assert rcpt["verified"] is True
        assert rcpt["ast_raw_parquet_violations"] == 0
        assert rcpt["sql_client_imports"] == 0
        assert_zero_security_codes(rcpt)


# =============================================================================
# G1-G5 专项补齐正反例与离线 mock Step 4.B 全路径测试
# =============================================================================

def _make_synthetic_bundle(
    *,
    market: str = "XSHG",
    dates: tuple[str, ...] = ("2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27"),
    codes: tuple[str, ...] = ("600000", "600001"),
    board_ids: tuple[int, ...] = (0, 0),
    feature_names: tuple[str, ...] = ("snap_spread_bp", "w3_f1", "clone_sse_col"),
    decision_ns_list: tuple[int, ...] = (34_500_000_000_000, 34_800_000_000_000, 35_400_000_000_000),
    trigger_kinds: tuple[int, ...] = (0, 0, 0),
    ref_px: float = 10.0,
) -> "Any":
    from research.t0_track_b.panel_v2_schema import FLAG_BOOK_VALID
    from research.t0_wave3_joint_oof.data_loader import MarketPanelBundle

    rows_d: list[int] = []
    rows_c: list[int] = []
    rows_b: list[int] = []
    rows_dec: list[int] = []
    rows_tk: list[int] = []
    for di in range(len(dates)):
        for ci in range(len(codes)):
            for ti, t_ns in enumerate(decision_ns_list):
                rows_d.append(di)
                rows_c.append(ci)
                rows_b.append(board_ids[ci])
                rows_dec.append(t_ns)
                rows_tk.append(trigger_kinds[ti])
    n = len(rows_d)
    d_arr = np.asarray(rows_d, dtype=np.int32)
    c_arr = np.asarray(rows_c, dtype=np.int32)
    dec_arr = np.asarray(rows_dec, dtype=np.int64)
    pb = np.full(n, ref_px - 0.01, dtype=np.float32)
    pa_q = np.full(n, ref_px + 0.01, dtype=np.float32)
    h_keys = ("15m", "30m", "60m", "session") if market == "XSHG" else ("3m", "5m", "15m", "30m", "60m", "session_end")
    ex_map = {
        h: {
            "bid1": np.full(n, ref_px + 0.03, dtype=np.float32),
            "ask1": np.full(n, ref_px + 0.04, dtype=np.float32),
            "vwap_1m": np.full(n, ref_px + 0.035, dtype=np.float32),
            "next_bid1": np.full(n, ref_px + 0.03, dtype=np.float32),
            "next_ask1": np.full(n, ref_px + 0.04, dtype=np.float32),
            "buy_locked": np.zeros(n, dtype=bool),
            "sell_locked": np.zeros(n, dtype=bool),
            "exit_at_ns": dec_arr + 900_000_000_000,
        }
        for h in h_keys
    }
    return MarketPanelBundle(
        market=market,
        dates=dates,
        feature_names=feature_names,
        X=np.ones((n, len(feature_names)), dtype=np.float32),
        l2_valid_mask=np.ones(n, dtype=np.float32),
        day_idx=d_arr,
        code_id=c_arr,
        codes_vocab=codes,
        board_code=np.asarray(rows_b, dtype=np.uint8),
        slot_id=np.zeros(n, dtype=np.uint8),
        trigger_kind=np.asarray(rows_tk, dtype=np.uint8),
        decision_at_ns=dec_arr,
        state_flags=np.full(n, FLAG_BOOK_VALID, dtype=np.uint8),
        pre_bid1=pb,
        pre_ask1=pa_q,
        last_price=np.full(n, ref_px, dtype=np.float32),
        turnover_1m_rmb=np.full(n, 500_000.0, dtype=np.float32),
        turnover_3m_rmb=np.full(n, 1_500_000.0, dtype=np.float32),
        entry_1m_vwap=np.full(n, ref_px + 0.01, dtype=np.float32),
        entry_1m_volume=np.full(n, 50_000.0, dtype=np.float32),
        entry_next_snap_bid1=pb,
        entry_next_snap_ask1=pa_q,
        entry_buy_sweep_extra_bp=np.full(n, 1.0, dtype=np.float32),
        entry_sell_sweep_extra_bp=np.full(n, 1.0, dtype=np.float32),
        spread_bp=np.full(n, 8.0, dtype=np.float32),
        snap_l10_imb=np.full(n, 0.2, dtype=np.float32),
        snap_flow_signed_15s=np.full(n, 0.2, dtype=np.float32),
        snap_flow_signed_60s=np.full(n, 0.2, dtype=np.float32),
        snap_book_slope_buy=np.full(n, 1.0, dtype=np.float32),
        snap_book_slope_sell=np.full(n, 1.0, dtype=np.float32),
        dist_to_limit_up_bp=np.full(n, 500.0, dtype=np.float32),
        dist_to_limit_down_bp=np.full(n, 500.0, dtype=np.float32),
        beta_20d_mkt=np.ones(n, dtype=np.float32),
        beta_h_by_horizon={h: np.ones(n, dtype=np.float32) for h in h_keys},
        exit_data_by_horizon=ex_map,
        daily_close_marks={d: {c: ref_px for c in codes} for d in dates},
        daily_turnover_3m={d: {c: 1_500_000.0 for c in codes} for d in dates},
        daily_vol_bp={d: {c: 120.0 for c in codes} for d in dates},
        daily_depth_proxy_rmb={d: {c: 300_000.0 for c in codes} for d in dates},
    )


def test_g1_attach_barra17_sse340_dedup_and_pre_093505_nan() -> None:
    from hashlib import sha256 as _sha256
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave4_joint_oof.feature_mount import (
        S3_BARRA_PIT,
        S3_SSE340_COLLECTION,
        S3_W4_TRACK2,
        W4_ALL_10_COLS,
        W4_DAILY_COLS,
        W4_MINUTE_COLS,
        attach_wave4_track2_features_to_panel,
    )

    dates = ("2024-06-26", "2024-06-27")
    codes = ("600000", "600001")
    sse_cols = [f"sse_f_{i:03d}__win_0930_0935" for i in range(SSE340_EXPECTED_COL_COUNT)]
    clone_col = sse_cols[0]
    kept_sse_cols = sse_cols[1:]  # 339 kept, 1 clone dropped
    bundle = _make_synthetic_bundle(
        market="XSHG",
        dates=dates,
        codes=codes,
        feature_names=("snap_spread_bp", "w3_f1", clone_col),
        decision_ns_list=(34_500_000_000_000, 34_505_000_000_000, 34_800_000_000_000),
    )

    store: dict[str, bytes] = {}
    # Barra17 & daily_ref (include 2024-06-25 as T-1 of 2024-06-26)
    b_rows = []
    r_rows = []
    for d_prev in ("2024-06-25", "2024-06-26"):
        for c in codes:
            b_rows.append({"date": d_prev, "code": c, "market": "XSHG", **{col: 0.25 for col in BARRA_17_STYLE_COLS}})
            r_rows.append({
                "date": d_prev, "code": c, "market": "XSHG",
                "industry": "银行", "is_suspended": False,
                "industry_source_date": pd.Timestamp(d_prev),
            })
    store[f"{S3_BARRA_PIT}/barra_exposure/2024-06.parquet"] = _parquet_bytes(pd.DataFrame(b_rows))
    store[f"{S3_BARRA_PIT}/daily_ref/stock/2024-06.parquet"] = _parquet_bytes(pd.DataFrame(r_rows))

    # W4 daily & minute
    w4_d = pd.DataFrame([
        {"date": d, "code": c, **{col: 1.5 for col in W4_DAILY_COLS}}
        for d in dates for c in codes
    ])
    store[f"{S3_W4_TRACK2}/daily_priors_w4_xshg.parquet"] = _parquet_bytes(w4_d)
    for d in dates:
        w4_m = pd.DataFrame([
            {"code": c, "bar_end_ns": t_ns, "fut_avail_ns": t_ns, **{col: 0.5 for col in W4_MINUTE_COLS}}
            for c in codes for t_ns in (34_500_000_000_000, 34_505_000_000_000, 34_800_000_000_000)
        ])
        store[f"{S3_W4_TRACK2}/minute_features_w4_xshg/{d}.parquet"] = _parquet_bytes(w4_m)

    # SSE340 collection + bank[1] > 2025-09-30 physically dropped
    store[S3_SSE340_COLLECTION] = json.dumps({
        "schema_version": 1,
        "exchange": "XSHG",
        "columns": sse_cols,
        "banks": [
            {"root": "/home/wenjie/hdd-store/outputs/sirui/b0", "dates": list(dates)},
            {"root": "/home/wenjie/hdd-store/outputs/sirui/b1", "dates": ["2025-10-09"]},
        ],
    }).encode("utf-8")
    for d in dates:
        sse_df = pd.DataFrame([
            {"date": d, "code": c, **{col: 2.0 for col in sse_cols}}
            for c in codes
        ])
        raw_s = _parquet_bytes(sse_df)
        store[f"outputs/sirui/b0/model328/shards/date={d}.parquet"] = raw_s
        store[f"outputs/sirui/b0/day_receipts/{d}/model328/receipt.json"] = json.dumps({
            "artifacts": [{"role": "panel", "sha256": _sha256(raw_s).hexdigest()}]
        }).encode("utf-8")

    class _FakeS3:
        bucket = "wenjie"
        max_bytes = 256 * 1024 * 1024
        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            return store.get(key)

    manifest = {
        "markets": {
            "XSHG": {
                "w4_p12_dedup": {
                    "kept_features": [*W4_ALL_10_COLS, "w3_f1", *BARRA_17_STYLE_COLS, *kept_sse_cols],
                    "dropped_clones": [{"dropped": clone_col, "kept_representative": "w4_s1_price_vol_elasticity_5m"}],
                }
            }
        }
    }
    aud = attach_wave4_track2_features_to_panel(
        bundle,
        s3=_FakeS3(),  # type: ignore[arg-type]
        catalog=DevSealedCatalog(max_date=DEV_MAX_DATE),
        max_date="2024-06-28",
        merged_feature_manifest=manifest,
        attach_barra17=True,
        attach_sse340=True,
        keep_existing_base_causal_cols=True,
        prefetch_workers=1,
    )
    assert aud["w4_cols_attached"] == 10
    assert aud["barra17_cols_attached"] == 17
    assert aud["sse340_cols_attached"] == 339
    assert aud["manifest_dropped_clones_excluded_from_existing"] == 1
    assert clone_col not in bundle.feature_names
    assert aud["barra17_audit"]["w4_p11_assertion_1_passed"] is True
    assert aud["barra17_audit"]["w4_p11_assertion_5_passed"] is True
    assert aud["sse340_days_receipt_verified"] == 2
    assert aud["sse340_preopen_filter_audit"]["dropped_bank_indices"] == [1]

    # 断言 decision_at_ns < 09:35:05 的 SSE340 全部为 NaN，>= 09:35:05 为有限值
    j_sse = bundle.feature_names.index(kept_sse_cols[0])
    pre_m = bundle.decision_at_ns < SSE340_DEFAULT_UNLOCK_CLOCK_NS
    post_m = bundle.decision_at_ns >= SSE340_DEFAULT_UNLOCK_CLOCK_NS
    assert np.all(np.isnan(bundle.X[pre_m, j_sse]))
    assert np.all(np.isfinite(bundle.X[post_m, j_sse]))
    assert aud["sse340_pre_unlock_masked_values"] > 0
    assert_zero_security_codes(aud)


def test_g2_f5_direction_real_km_tail_loss_and_worker_nan_quarantine() -> None:
    from research.t0_track_b.panel_v2_schema import FLAG_ENTRY_1M_BUY_LOCKED, FLAG_ENTRY_NEXT_SELL_LOCKED
    from research.t0_wave4_joint_oof.orchestrator import (
        _build_signals_from_predictions,
        _compute_real_f5_settlement_arrays,
        _normalize_exit_map_for_bundle,
        _w4_fold_worker_run,
    )

    dates = ("2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27")
    bundle = _make_synthetic_bundle(market="XSHE", dates=dates, codes=("000001",), board_ids=(2,), decision_ns_list=(35_400_000_000_000,))
    # buy-first 卖平被锁只看 sell_locked；sell-first 买平被锁只看 buy_locked
    bundle.exit_data_by_horizon["60m"]["sell_locked"][0] = True
    bundle.exit_data_by_horizon["60m"]["buy_locked"][0] = False
    bundle.exit_data_by_horizon["60m"]["sell_locked"][1] = False
    bundle.exit_data_by_horizon["60m"]["buy_locked"][1] = True

    all_rows = np.ones(len(bundle.day_idx), dtype=bool)
    ex_buy, _ = _normalize_exit_map_for_bundle("XSHE", bundle.exit_data_by_horizon, all_rows, "buy")
    ex_sell, _ = _normalize_exit_map_for_bundle("XSHE", bundle.exit_data_by_horizon, all_rows, "sell")
    assert bool(ex_buy["60m"]["locked"][0]) is True and bool(ex_buy["60m"]["locked"][1]) is False
    assert bool(ex_sell["60m"]["locked"][0]) is False and bool(ex_sell["60m"]["locked"][1]) is True

    # 真实多日跌停：day0 收 10 -> day1 跌停 9.0 -> day2 跌停开板 7.5（超额尾损 > 0）
    bundle.daily_close_marks = {
        "2024-06-24": {"000001": 10.0},
        "2024-06-25": {"000001": 9.0},
        "2024-06-26": {"000001": 7.5},
        "2024-06-27": {"000001": 7.6},
    }
    lim_up = {d: {"000001": (11.0 if d == "2024-06-24" else 9.9 if d == "2024-06-25" else 8.25)} for d in dates}
    lim_dn = {d: {"000001": (9.0 if d == "2024-06-24" else 9.0 if d == "2024-06-25" else 7.0)} for d in dates}
    pre_mid = np.full(len(bundle.day_idx), 10.0)
    is_lck_b = np.asarray(bundle.exit_data_by_horizon["60m"]["sell_locked"], dtype=bool)
    f5_idx, real_ret = _compute_real_f5_settlement_arrays(
        bundle=bundle, side="buy", is_f5_locked=is_lck_b,
        pre_mid_arr=pre_mid, lim_up_m=lim_up, lim_dn_m=lim_dn,
    )
    assert int(f5_idx[0]) == 2  # skip locked 2024-06-25, settle on 2024-06-26
    assert real_ret[0] == pytest.approx(-2500.0, abs=1e-4)  # 7.5/10 - 1 = -2500 bp
    assert (-1000.0 - real_ret[0]) > 0.0  # genuine non-zero excess tail loss!

    # worker 对越界未置 NaN 的 realized_f5_ret_bp 必须 fail-closed 报错
    with pytest.raises(CausalLeakageError, match="D_core"):
        _w4_fold_worker_run(
            {
                "threads_per_worker": 1, "idx_core": np.array([0]), "idx_val": np.array([1]),
                "idx_test": np.array([2]), "purge_d": 1, "val_start": 2, "b_test": 3,
                "c_f5": np.array([1]), "c_real_f5": np.array([-500.0]),
                "v_f5": np.array([0]), "v_real_f5": np.array([np.nan]),
            },
            direct_X=bundle.X,
        )

    # 入场锁死掩码（严格在 (h*, q*) 之后置 entry_filled_ratio == 0.0）& CandidateSignal 正确 F5 方向
    bundle.pre_bid1[1] = 9.0
    bundle.pre_ask1[1] = 9.0
    bundle.entry_next_snap_bid1[1] = 9.0
    bundle.entry_next_snap_ask1[1] = 9.0
    bundle.last_price[1] = 9.0
    bundle.state_flags[1] |= FLAG_ENTRY_NEXT_SELL_LOCKED
    bundle.pre_bid1[2] = 7.49
    bundle.pre_ask1[2] = 7.51
    bundle.entry_next_snap_bid1[2] = 7.50
    bundle.entry_next_snap_ask1[2] = 7.52
    bundle.last_price[2] = 7.50
    bundle.state_flags[2] |= FLAG_ENTRY_1M_BUY_LOCKED
    sigs, s_info = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0, 2]),
        bundle=bundle,
        pred_entry_lcb_by_h={"60m": np.array([25.0, 25.0])},
        pred_haz_by_h={"60m": np.array([0.01, 0.01])},
        r7_by_market_board={}, lim_up=lim_up, lim_dn=lim_dn, phi_val=0.70,
    )
    assert s_info["entry_locked_skipped"] == 1
    assert len(sigs) == 2
    assert sigs[0].entry_filled_ratio == 1.0
    assert sigs[1].entry_filled_ratio == 0.0
    assert sigs[0].is_exit_f5_locked is True
    assert sigs[0].f5_settle_date == "2024-06-26"
    assert sigs[0].f5_settle_px == pytest.approx(7.5)
    from research.t0_wave4_joint_oof.continuous_sizing import evaluate_q_execution_and_objective

    assert sigs[0].w4_sizing_spec is not None
    q_ev_chk = evaluate_q_execution_and_objective(
        spec=sigs[0].w4_sizing_spec,
        qty=int(round(float(sigs[0].suggested_order_rmb) / float(sigs[0].ref_price))),
        exit_base_px=sigs[0].w4_sizing_spec.realized_exit_base_px,
        use_realized_entry_sweep=True,
    )
    assert sigs[0].entry_exec_px == pytest.approx(q_ev_chk.entry_exec_px, abs=1e-9)
    assert sigs[0].exit_exec_px == pytest.approx(q_ev_chk.exit_exec_px, abs=1e-9)


def test_g3_stopping_trajectory_and_rmb_replacement_conservation() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_wave4_joint_oof.orchestrator import _build_signals_from_predictions

    # 1) 真实轨迹停时 / hazard 逃生
    t1 = 10 * 3600 * 1_000_000_000
    t2 = t1 + 300_000_000_000
    t3 = t1 + 600_000_000_000
    bundle = _make_synthetic_bundle(
        market="XSHE", dates=("2024-06-24",), codes=("000001",), board_ids=(2,),
        decision_ns_list=(t1, t2, t3), trigger_kinds=(0, 0, 0), ref_px=10.0,
    )
    bundle.exit_data_by_horizon["60m"]["exit_at_ns"][:] = t1 + 3600_000_000_000
    lim_u = {"2024-06-24": {"000001": 11.0}}
    lim_d = {"2024-06-24": {"000001": 9.0}}
    traj_esc = {(0, 0): [(1, t2, "grid18", {"15m": 5.0}, 0.25), (2, t3, "grid18", {"15m": 5.0}, 0.01)]}
    sigs_esc, info_esc = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=bundle, pred_entry_lcb_by_h={"60m": np.array([25.0])}, pred_haz_by_h={"60m": np.array([0.01])},
        r7_by_market_board={}, lim_up=lim_u, lim_dn=lim_d, phi_val=0.70,
        traj_index_by_dc=traj_esc,
    )
    assert info_esc["hazard_escape_count"] == 1 and sigs_esc[0].exit_at_ns == min(CLOSE_CUTOFF_NS_145657, t2 + 3_000_000_000)

    traj_hyst = {(0, 0): [(1, t2, "grid18", {"15m": -10.0}, 0.01), (2, t3, "confirmed_wakeup", {"15m": -10.0}, 0.01)]}
    sigs_hyst, info_hyst = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=bundle, pred_entry_lcb_by_h={"60m": np.array([25.0])}, pred_haz_by_h={"60m": np.array([0.01])},
        r7_by_market_board={}, lim_up=lim_u, lim_dn=lim_d, phi_val=0.70,
        stopping_cfg=StoppingAndReplacementConfig(
            bellman_hysteresis_checks_m=2, min_buffer_bp=0.0, min_spread_buffer_mult=0.0
        ),
        traj_index_by_dc=traj_hyst,
    )
    assert info_hyst["hysteresis_stopping_exit_count"] == 1 and sigs_hyst[0].exit_at_ns == min(CLOSE_CUTOFF_NS_145657, t3 + 3_000_000_000)

    # 2) DynamicT1RelayLedger 满仓人民币换仓（关闭时零触发、开启时先平 A 等 t_ack 再发 B，守恒 < 1e-6 RMB）
    def _sig(code: str, t_dec: int, t_ext: int, edge: float, resid: float, suggested: float, locked: bool = False) -> CandidateSignal:
        return CandidateSignal(
            date="2024-06-27", decision_at_ns=t_dec, info_available_at_ns=t_dec - 1_000_000_000,
            exit_at_ns=t_ext, horizon_tag="60m", code=code, market="XSHE", board="00",
            pool_slice="CSI300", regime_source="grid18", side="buy",
            resid_edge_bp=resid, resid_edge_lcb_bp=resid, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=edge + 8.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
            net_edge_lcb_bp=edge, prior_20d_3m_turnover_med_rmb=2_000_000.0,
            pre_opp_l2_depth_rmb=400_000.0, suggested_order_rmb=suggested,
            ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.01, exit_ref_price=10.01,
            order_limit_px=10.05, is_exit_f5_locked=locked,
            f5_settle_date=("2024-06-28" if locked else None),
            f5_settle_clock_ns=((9 * 3600 + 35 * 60) * 1_000_000_000 if locked else None),
            f5_settle_px=(9.5 if locked else None),
        )

    def _mk_tight_ledger() -> DynamicT1RelayLedger:
        return DynamicT1RelayLedger(
            current_date="2024-06-27",
            initial_equity_rmb=250_500.0,
            initial_free_cash_rmb=50_500.0,
            initial_settled_shares={"000001": 10_000, "000002": 10_000},
            initial_marks={"000001": 10.0, "000002": 10.0},
            limit_up_prices={"000001": 11.0, "000002": 11.0},
            limit_down_prices={"000001": 9.0, "000002": 9.0},
            code_boards={"000001": "00", "000002": "00"},
        )

    sig_a = _sig("000001", t1, t1 + 3600_000_000_000, edge=5.0, resid=2.0, suggested=50_000.0)
    sig_b = _sig("000002", t1 + 600_000_000_000, t1 + 3600_000_000_000, edge=45.0, resid=45.0, suggested=50_000.0)

    r_off = _mk_tight_ledger().run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_a, sig_b],
        daily_close_marks={"2024-06-27": {"000001": 10.0, "000002": 10.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=False,
    )
    assert r_off["summary"]["w4_rmb_replacement_triggered_count"] == 0
    assert r_off["summary"]["filled_entries"] == 1

    from research.t0_track_b.panel_v2_schema import FLAG_BOOK_VALID

    quotes_open = {
        ("2024-06-27", "000001"): {
            "decision_at_ns": np.array([t1, t1 + 600_000_000_000], dtype=np.int64),
            "pre_bid1": np.array([10.0, 10.0], dtype=np.float32),
            "pre_ask1": np.array([10.01, 10.01], dtype=np.float32),
            "entry_next_bid1": np.array([10.0, 10.0], dtype=np.float32),
            "entry_next_ask1": np.array([10.01, 10.01], dtype=np.float32),
            "entry_buy_sweep_extra_bp": np.array([0.0, 0.0], dtype=np.float32),
            "entry_sell_sweep_extra_bp": np.array([0.0, 0.0], dtype=np.float32),
            "state_flags": np.array([FLAG_BOOK_VALID, FLAG_BOOK_VALID], dtype=np.uint8),
            "pre_d10_ask_rmb": np.array([400_000.0, 400_000.0], dtype=np.float32),
            "pre_d10_bid_rmb": np.array([400_000.0, 400_000.0], dtype=np.float32),
        }
    }
    quotes_lck = {
        ("2024-06-27", "000001"): {
            "decision_at_ns": np.array([t1, t1 + 600_000_000_000], dtype=np.int64),
            "pre_bid1": np.array([10.0, 9.0], dtype=np.float32),
            "pre_ask1": np.array([10.01, 9.0], dtype=np.float32),
            "entry_next_bid1": np.array([10.0, 9.0], dtype=np.float32),
            "entry_next_ask1": np.array([10.01, 9.0], dtype=np.float32),
            "entry_buy_sweep_extra_bp": np.array([0.0, 0.0], dtype=np.float32),
            "entry_sell_sweep_extra_bp": np.array([0.0, 0.0], dtype=np.float32),
            "state_flags": np.array([FLAG_BOOK_VALID, FLAG_BOOK_VALID], dtype=np.uint8),
            "pre_d10_ask_rmb": np.array([400_000.0, 400_000.0], dtype=np.float32),
            "pre_d10_bid_rmb": np.array([400_000.0, 400_000.0], dtype=np.float32),
        }
    }
    r_on = _mk_tight_ledger().run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_a, sig_b],
        daily_close_marks={"2024-06-27": {"000001": 10.0, "000002": 10.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True, w4_switch_hysteresis_rmb=50.0,
        intraday_panel_quotes=quotes_open,
    )
    assert r_on["summary"]["w4_rmb_replacement_triggered_count"] == 1
    assert r_on["summary"]["w4_rmb_replacement_executed_count"] == 1
    assert r_on["summary"]["filled_entries"] == 2
    assert r_on["summary"]["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB

    sig_a_lck = _sig("000001", t1, t1 + 3600_000_000_000, edge=5.0, resid=2.0, suggested=50_000.0, locked=False)
    r_lck = _mk_tight_ledger().run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_a_lck, sig_b],
        daily_close_marks={"2024-06-27": {"000001": 10.0, "000002": 10.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True, w4_switch_hysteresis_rmb=50.0,
        intraday_panel_quotes=quotes_lck,
    )
    assert r_lck["summary"]["w4_rmb_replacement_blocked_limit_lock_count"] >= 1
    assert r_lck["summary"]["w4_rmb_replacement_executed_count"] == 0
    assert r_lck["summary"]["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_g4_continuous_q_star_high_price_no_cliff_and_legacy_100k_parity() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import resolve_min_notional_rmb, size_sliced_t0_order
    from research.t0_wave4_joint_oof.continuous_sizing import extract_book_impact_curve

    assert resolve_min_notional_rmb(10_000.0, "continuous_q_star") == 0.0
    # 高价股 350 元/股（一手 = 35,000 RMB）在 continuous_q_star 下不断崖
    q_hi = solve_optimal_order_shares_q_star(
        board="00", side="buy", ref_price=350.0, limit_down_px=315.0, limit_up_px=385.0,
        gross_edge_lcb_bp=40.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=600_000.0, prior_20d_3m_turnover_med_rmb=5_000_000.0,
        free_cash_rmb=500_000.0, phi=0.70,
        book_entry_curve=(np.array([0.0, 50_000.0, 200_000.0]), np.array([3.0, 6.0, 12.0])),
        book_exit_curve=(np.array([0.0, 50_000.0, 200_000.0]), np.array([3.0, 6.0, 12.0])),
    )
    assert q_hi.q_star >= 100 and q_hi.planned_notional_rmb <= min(0.25 * 600_000.0 * 0.70, 1_000_000.0) + 1e-6
    assert q_hi.marginal_t0_capacity_bp_per_rmb != 0.0

    s_cont = size_sliced_t0_order(
        board="00", side="buy", ref_price=150.0, target_ticket_rmb=15_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=400_000.0,
        inv_cap_rmb=500_000.0, min_notional_mode="continuous_q_star",
    )
    s_leg = size_sliced_t0_order(
        board="00", side="buy", ref_price=150.0, target_ticket_rmb=15_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=400_000.0,
        inv_cap_rmb=500_000.0, min_notional_mode="legacy_100k_parity",
    )
    assert s_cont.shares == 100
    assert s_leg.shares == 0 and s_leg.reason == "below_min_notional_budget"
    assert extract_book_impact_curve(None, market="XSHE", board="00", native_pool="csi300", clock_ns=0, side="buy", ref_price=10.0) is None


def test_g5_mock_step4b_full_pipeline_offline(tmp_path: Path) -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")

    stage_in = tmp_path / "inputs"
    stage_out = tmp_path / "out"
    stage_in.mkdir()
    stage_out.mkdir()
    for src in (
        RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
        RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
        RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
    ):
        (stage_in / src.name).write_bytes(src.read_bytes())

    # 合成 12 天（覆盖 6 段体制标签日期中首段，验证完整链路与零真实 OOF 读取）
    oof_dates = ("2024-07-01", "2024-07-02", "2024-09-24", "2024-10-16", "2025-01-02", "2025-02-03", "2025-04-01")
    all_dates = ("2024-06-27", "2024-06-28", *oof_dates)
    (stage_in / "wave3_joint_oof_308d_summary.json").write_text(
        json.dumps({"primary_selection_horizon": "60m", "n_oof_days": len(oof_dates), "arms": {}}),
        encoding="utf-8",
    )
    (stage_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(
        json.dumps({"passed": True, "oof_days_touched": 0}), encoding="utf-8"
    )
    (stage_out / "real_warmup117d_w4_capital_curves.json").write_text(
        json.dumps({
            "passed": True, "oof_days_touched": 0, "n_days": 117,
            "locked_oof_knees_by_slice": {"CSI300": {"f_fut_star": 0.20, "credit_star_rmb": 15_000_000.0, "curve_b_spot_ratio": 0.95}},
            "locked_stopping_and_replacement_config": {"kappa": 0.75, "hysteresis_checks_m": 2, "theta_hazard_escape": 0.15, "switch_hysteresis_rmb": 50.0},
            "locked_arch4_dynamic_hedge_min_deadband_rmb": 100_000.0,
        }),
        encoding="utf-8",
    )

    b_sz = _make_synthetic_bundle(market="XSHE", dates=all_dates, codes=("000001", "000002"), board_ids=(2, 2))
    b_sh = _make_synthetic_bundle(market="XSHG", dates=all_dates, codes=("600000", "600001"), board_ids=(0, 0))
    pit_members = {
        "csi300_by_snap": {"2024-06-27": {"000001", "000002", "600000", "600001"}},
        "csi500_by_snap": {"2024-06-27": set()},
        "csi1000_by_snap": {"2024-06-27": set()},
        "csi2000_by_snap": {"2024-06-27": set()},
        "csi2000_weights_by_ym": {},
    }
    fut_bundle = {
        "daily_futures_marks": {d: {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0} for d in all_dates},
        "intraday_futures_marks": {},
        "intraday_1m_series": {},
    }

    def _mock_sigs(mkt: str, code: str) -> list[CandidateSignal]:
        t0 = 34_800_000_000_000
        return [
            CandidateSignal(
                date=oof_dates[0], decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
                exit_at_ns=t0 + 900_000_000_000, horizon_tag="60m", code=code, market=mkt,
                board=("00" if mkt == "XSHE" else "60"), pool_slice="CSI300", regime_source="grid18",
                side="buy", resid_edge_bp=20.0, resid_edge_lcb_bp=18.0, beta_h=1.0, beta_20d_mkt=1.0,
                mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
                gross_edge_lcb_bp=18.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
                net_edge_lcb_bp=10.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
                pre_opp_l2_depth_rmb=300_000.0, suggested_order_rmb=30_000.0,
                ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.03, exit_ref_price=10.03,
            )
        ]

    def _mock_w3_gen(**kw: Any) -> tuple[list[CandidateSignal], dict[str, Any]]:
        b = kw["bundle"]
        return _mock_sigs(b.market, b.codes_vocab[0]), {}

    def _mock_attach(bundle: Any, **kw: Any) -> dict[str, Any]:
        return {"attached_count": 0, "w4_cols_attached": 0, "barra17_cols_attached": 0, "sse340_cols_attached": 0}

    def _mock_w4_runner(**kw: Any) -> dict[str, Any]:
        mkt = kw["mkt"]
        pk = kw["ckpt_dir"] / f"mock_{mkt.lower()}.pkl"
        pk.write_bytes(pickle.dumps({"ok": True}))
        return {
            "fit_seconds": 0.1,
            "train_rows": 100,
            "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}],
            "pkl_paths": [pk],
            "dataset_reused_total": 3,
            "signals": _mock_sigs(mkt, kw["bundle"].codes_vocab[0]),
            "marginal_cap_samples": [1e-6],
            "stop_and_q_telemetry": {"hazard_escape_count": 1},
            "km_audit": {"censored_rows_core_total": 1, "censored_rows_val_total": 0},
        }

    # 四道前置门反例：少授权/短 watch_max_hours (< 9.0h) 必拒
    with pytest.raises(PermissionError):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out, authorize_step4b_exam=False, watch_max_hours=9.0)
    with pytest.raises(ValueError):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out, authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=6.0)

    rcpt = execute_wave4_stage(
        stage="step4-b-joint-oof",
        inputs_dir=stage_in,
        out_dir=stage_out,
        workers=1,
        threads_per_worker=1,
        git_revision="mock_rev",
        authorize_step4b_exam=True,
        allow_formal_trial_ledger_burn=True,
        watch_max_hours=9.0,
        step4b_deps={
            "all_dates": all_dates,
            "oof_dates": oof_dates,
            "pit_members": pit_members,
            "fut_bundle": fut_bundle,
            "market_bundles": {"XSHE": b_sz, "XSHG": b_sh},
            "book_slice_model": BookSliceImpactModel(json.loads((stage_in / "book.json").read_text(encoding="utf-8"))),
            "cost_adapter": object(),
            "w3_signal_gen_fn": _mock_w3_gen,
            "w4_market_runner_fn": _mock_w4_runner,
            "attach_fn": _mock_attach,
            "slices": ("CSI300",),
            "expected_w3_oof_days": len(oof_dates),
            "enforce_w3_parity": False,
        },
    )
    assert rcpt["passed"] is True
    assert rcpt["trial_counts_post"] == {"XSHE": 9, "XSHG": 4}
    summary = json.loads((stage_out / "wave4_joint_oof_308d_summary.json").read_text(encoding="utf-8"))
    assert_zero_security_codes(summary)
    assert "original_wave3_ruler" in summary["w4_p13_dual_ruler_comparison"]
    assert "w4_p16_conservative_xshg_ruler" not in summary["w4_p13_dual_ruler_comparison"]
    assert "w3_w4_matched_entry_exit_ruler" in summary["w4_p13_dual_ruler_comparison"]
    assert "ruler_definitions" in summary
    assert "w4_p16_conservative_xshg_ruler" not in summary["ruler_definitions"]
    assert "total_signals_w3_p16" not in summary
    assert "gate_g2_rule_spec" in summary
    assert summary["gate_g2_triage_verdict"] in {
        "target_achieved_stop",
        "auto_advance_wave5",
        "human_review_pause",
        "branch_circuit_break",
    }
    assert "physical_bottleneck_triage" in summary
    assert "primary_arms_csi1800" in summary
    assert "standalone_markets" in summary
    assert set(summary["standalone_markets"]) == {"XSHE", "XSHG"}
    assert summary["trial_counts"] == {"XSHE": 9, "XSHG": 4}
    assert "data_boundary_disclosures" in summary
    assert "phi_calibration" in summary
    assert "w4_p15_signals_bundle_manifests_sha256" in summary
    assert set(summary["w4_p15_signals_bundle_manifests_sha256"]) == {"XSHE", "XSHG"}
    assert (stage_out / "ckpt_step4b" / "step4b_xshe_signals_bundle.pkl").is_file()
    assert (stage_out / "ckpt_step4b" / "step4b_xshg_signals_bundle.pkl").is_file()
    assert (stage_out / "ckpt_step4b" / "step4b_xshe_w3_signals_bundle.pkl").is_file()
    assert (stage_out / "ckpt_step4b" / "step4b_xshg_w3_signals_bundle.pkl").is_file()
    assert (stage_out / "step4b_exam_started_lock.json").is_file()
    assert json.loads((stage_out / "step4b_exam_started_lock.json").read_text(encoding="utf-8"))["finalized"] is True
    assert summary["w4_p17_daily_futures_limit_states_days"] == len(oof_dates)
    assert summary["wave3_orig_parity_soft_warning_ge_1e4_bp"] is False
    # 6 段体制均存在且含 PURE_SPOT_100_0
    assert len(summary["market_regime_breakdown"]) == 6
    for reg_doc in summary["market_regime_breakdown"].values():
        assert any(k.endswith("__PURE_SPOT_100_0") for k in reg_doc["arms"])
    sample_arm = next(iter(summary["arms"].values()))
    for req_k in (
        "sellable_inventory_insufficiency_rate",
        "inventory_insufficient_rejects",
        "cash_insufficient_rejects",
        "odd_lot_residual_shares",
        "lot_reject_telemetry",
        "daily_pure_t0_net_bp",
    ):
        assert req_k in sample_arm
    assert len(sample_arm["daily_pure_t0_net_bp"]) == len(oof_dates)
    assert (stage_out / "SHA256SUMS.txt").is_file()
    assert (stage_out / "trial_ledger_xshe_wave4.json").is_file()
    assert (stage_out / "trial_ledger_xshg_wave4.json").is_file()

    # 第四道门反例：台账已存在后严禁重复执行 Step 4.B
    with pytest.raises(RuntimeError, match="严禁重复运行"):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
            authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0,
        )


def test_pending_buy_frozen_cash_zero_drift_high_volume() -> None:
    """高频并发买先冻结/成交/确认循环（含小数股价）后，pending_buy_frozen_cash_rmb 必须精确归零且无 CashDeficitError。"""
    t0 = 9 * 3600 * 1_000_000_000 + 35 * 60 * 1_000_000_000
    codes = ("000001", "000002", "000003", "000004")
    prices = (13.37, 27.83, 41.19, 17.61)
    ld = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=150_000_000.0,
        initial_free_cash_rmb=50_000_000.0,
        initial_settled_shares={c: 1_000_000 for c in codes},
        initial_marks={c: p for c, p in zip(codes, prices)},
        limit_up_prices={c: round(p * 1.10, 2) for c, p in zip(codes, prices)},
        limit_down_prices={c: round(p * 0.90, 2) for c, p in zip(codes, prices)},
        code_boards={c: "00" for c in codes},
    )
    for batch in range(650):
        batch_orders: list[tuple[str, str, str, float, float, int]] = []
        ts = t0 + batch * 1_000_000
        for idx, (c, px) in enumerate(zip(codes, prices)):
            k = batch * len(codes) + idx
            lim = round(px * 1.02, 2)
            oid = f"bf_{k}"
            lid = f"lg_{k}"
            ok, rsn = ld.submit_buy_first_entry(
                order_id=oid, leg_id=lid, code=c, qty=300,
                order_limit_px=lim, t_decision_ns=ts, t_order_send_ns=ts, ref_px=px,
            )
            assert ok, rsn
            fill_px = round(px + (0.01 if k % 3 == 0 else -0.01), 2)
            batch_orders.append((oid, lid, c, px, fill_px, k))
        assert ld.pending_buy_frozen_cash_rmb > 0.0
        for oid, lid, c, _px, fill_px, _k in batch_orders:
            ld.on_buy_first_entry_fill(
                FillEvent(
                    order_id=oid, leg_role="buy_first_entry", code=c, side="buy",
                    t_order_send_ns=ts, t_fill_exch_ns=ts + 100_000, t_ack_ns=ts + 200_000,
                    filled_shares=300, fill_px=fill_px, fee_rmb=300.0 * fill_px * ld.buy_fee_rate,
                )
            )
        for oid, _lid, _c, _px, _fill_px, _k in batch_orders:
            ld.on_buy_first_entry_ack(oid, ts + 200_000)
        assert ld.pending_buy_frozen_cash_rmb == 0.0
        for _oid, lid, c, px, fill_px, k in batch_orders:
            ex_oid = f"bx_{k}"
            ok_x, rsn_x = ld.submit_buy_first_exit(
                order_id=ex_oid, leg_id=lid, qty=300, t_order_send_ns=ts + 300_000, ref_px=fill_px,
            )
            assert ok_x, rsn_x
            ld.on_buy_first_exit_fill(
                FillEvent(
                    order_id=ex_oid, leg_role="buy_first_exit", code=c, side="sell",
                    t_order_send_ns=ts + 300_000, t_fill_exch_ns=ts + 400_000, t_ack_ns=ts + 500_000,
                    filled_shares=300, fill_px=px, fee_rmb=300.0 * px * ld.sell_fee_rate,
                )
            )
            ld.on_buy_first_exit_ack(ex_oid, ts + 500_000)
    assert ld.pending_buy_frozen_cash_rmb == 0.0
    assert ld.max_conservation_err_rmb < 1e-7


def test_scan_warmup_capital_curves_parallel_parity() -> None:
    """scan_warmup_capital_curves(max_workers=2) 与 max_workers=1 产出逐点一致。"""
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_relay_ledger.portfolio_templates import scan_warmup_capital_curves

    dates = ("2024-06-24", "2024-06-25")
    codes = ("000001", "600000")
    meta = {
        "000001": {"market": "XSHE", "board": "00", "init_px": 10.0, "beta_20d_mkt": 1.0, "native_pool": "csi300"},
        "600000": {"market": "XSHG", "board": "60", "init_px": 8.0, "beta_20d_mkt": 1.0, "native_pool": "csi300"},
    }
    sw = {"CSI300": {"000001": 0.5, "600000": 0.5}, "CSI1800": {"000001": 0.5, "600000": 0.5}}
    cm = {d: {"000001": 10.0, "600000": 8.0} for d in dates}
    lu = {d: {"000001": 11.0, "600000": 8.8} for d in dates}
    ld = {d: {"000001": 9.0, "600000": 7.2} for d in dates}
    fm = {d: {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0} for d in dates}
    t0 = 10 * 3600 * 1_000_000_000
    sigs = [
        CandidateSignal(
            date="2024-06-24", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
            exit_at_ns=t0 + 900_000_000_000, horizon_tag="15m", code="000001", market="XSHE",
            board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
            resid_edge_bp=20.0, resid_edge_lcb_bp=18.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=18.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
            net_edge_lcb_bp=10.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
            pre_opp_l2_depth_rmb=300_000.0, suggested_order_rmb=30_000.0,
            ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.04, exit_ref_price=10.04,
        )
    ]
    kw: dict[str, Any] = {
        "dates": dates, "universe": meta, "slice_weights": sw, "signals": sigs,
        "daily_close_marks": cm, "daily_limit_ups": lu, "daily_limit_downs": ld,
        "daily_futures_marks": fm, "daily_spot_index_marks": fm,
        "slices": ("CSI300", "CSI1800"),
        "target_ticket_rmb": None, "min_notional_mode": "continuous_q_star",
        "curve_b_objective": "pure_t0_net_bp", "enable_w4_rmb_replacement": True,
    }
    r1 = scan_warmup_capital_curves(**kw, max_workers=1)
    r2 = scan_warmup_capital_curves(**kw, max_workers=2)
    assert r1["locked_oof_knees_by_slice"] == r2["locked_oof_knees_by_slice"]
    assert r1["curve_a_futures_substitution"] == r2["curve_a_futures_substitution"]
    assert r1["curve_b_margin_intraday_credit"] == r2["curve_b_margin_intraday_credit"]
    assert r2["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


# =============================================================================
# F1-F7 专项回归单测
# =============================================================================

def test_f1_derive_futures_limit_states_and_formal_matrix_passthrough() -> None:
    from research.t0_relay_ledger.portfolio_templates import run_formal_oof_evaluation_matrix
    from research.t0_wave4_joint_oof import derive_daily_futures_limit_states

    dates = ("2024-06-24", "2024-06-25", "2024-06-26")
    fut_bundle = {
        "daily_futures_marks": {
            "2024-06-24": {"IF": 3500.0, "IC": 5000.0, "IM": 5000.0},
            "2024-06-25": {"IF": 3850.0, "IC": 5050.0, "IM": 4500.0},  # IF +10%, IM -10%
            "2024-06-26": {"IF": 3860.0, "IC": 5050.0, "IM": 4510.0},
        },
        "intraday_1m_series": {
            "2024-06-25": {
                "IC": (np.array([34_800_000_000_000], dtype=np.int64), np.array([4490.0], dtype=np.float64)),  # -10.2% dip
            },
        },
    }
    st = derive_daily_futures_limit_states(fut_bundle, dates)
    assert st["2024-06-24"]["IF"] == {
        "limit_up_locked": False,
        "limit_down_locked": False,
        "first_limit_up_ns": None,
        "first_limit_down_ns": None,
    }
    assert st["2024-06-25"]["IF"]["limit_up_locked"] is True
    assert st["2024-06-25"]["IF"]["first_limit_up_ns"] == 54_000_000_000_000
    assert st["2024-06-25"]["IM"]["limit_down_locked"] is True
    assert st["2024-06-25"]["IM"]["first_limit_down_ns"] == 54_000_000_000_000
    assert st["2024-06-25"]["IC"]["limit_down_locked"] is True
    assert st["2024-06-25"]["IC"]["first_limit_down_ns"] == 34_800_000_000_000
    assert st["2024-06-26"]["IF"]["limit_up_locked"] is False

    meta = {
        "000001": {"market": "XSHE", "board": "00", "init_px": 10.0, "beta_20d_mkt": 1.0, "native_pool": "csi300"},
    }
    sw = {"CSI300": {"000001": 1.0}}
    cm = {d: {"000001": 10.0} for d in dates}
    lu = {d: {"000001": 11.0} for d in dates}
    ld = {d: {"000001": 9.0} for d in dates}
    kw: dict[str, Any] = {
        "dates": dates, "universe": meta, "slice_weights": sw, "signals": [],
        "daily_close_marks": cm, "daily_limit_ups": lu, "daily_limit_downs": ld,
        "daily_futures_marks": fut_bundle["daily_futures_marks"],
        "daily_spot_index_marks": fut_bundle["daily_futures_marks"],
        "daily_futures_limit_states": st,
        "slices": ("CSI300",),
        "locked_knees_by_slice": {"CSI300": {"f_fut_star": 0.20, "credit_star_rmb": 15_000_000.0, "curve_b_spot_ratio": 0.95}},
        "target_ticket_rmb": None, "min_notional_mode": "continuous_q_star",
        "include_100_0_diagnostic": False,
        "attach_degenerate_structural_refs": False,
        "expected_post_xshe_trials": 8, "expected_post_xshg_trials": 3,
    }
    m1 = run_formal_oof_evaluation_matrix(**kw, max_workers=1)
    m2 = run_formal_oof_evaluation_matrix(**kw, max_workers=2)
    assert m1["arm_names"] == m2["arm_names"]
    assert set(m1["arms"]) == set(m2["arms"])
    for ak in m1["arms"]:
        assert m1["arms"][ak]["daily_pure_t0_net_bp"] == pytest.approx(m2["arms"][ak]["daily_pure_t0_net_bp"], abs=1e-12)
    assert m1["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_f2_w4_p13_excludes_diagnostic_legacy_and_ref_arms() -> None:
    dates = [f"2024-07-{i:02d}" for i in range(1, 11)]
    pos_series = [10.0 + (i % 2) * 0.1 for i in range(10)]
    zero_series = [0.0] * 10

    w4_arms = {
        "CSI300__ARCH1_PURE_SPOT_BASE": zero_series,
        "CSI300__PURE_SPOT_100_0": pos_series,
        "CSI300__WAVE2_LEGACY_100K_TAKER_PARITY": pos_series,
        "CSI300__ARCH2_FIXED_20PCT_REF": pos_series,
        "CSI300__ARCH3_FIXED_30M_REF": pos_series,
    }
    w3_arms = {k: zero_series for k in w4_arms}
    res_trip = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm=w4_arms,
        wave3_pure_t0_daily_bp_by_arm=w3_arms,
        same_family_clean_base_streak_entering=1,
    )
    assert res_trip["deployable_arm_count"] == 1
    assert res_trip["any_deployable_arm_sig_pos_vs_wave3"] is False
    assert res_trip["same_family_clean_base_streak_after"] == 2
    assert res_trip["gate_g2_decision"] == "branch_circuit_break"
    assert res_trip["stagnation_circuit_breaker"] is True
    assert res_trip["hard_stop_before_wave5"] is True
    assert res_trip["target_achieved_stop"] is False
    assert len(res_trip["non_selecting_diagnostic_arms"]) == 4

    w4_pos = dict(w4_arms)
    w4_pos["CSI300__ARCH1_PURE_SPOT_BASE"] = pos_series
    res_ok = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm=w4_pos,
        wave3_pure_t0_daily_bp_by_arm=w3_arms,
        same_family_clean_base_streak_entering=1,
    )
    assert res_ok["any_deployable_arm_sig_pos_vs_wave3"] is True
    assert res_ok["same_family_clean_base_streak_after"] == 0
    assert res_ok["gate_g2_decision"] in ("target_achieved_stop", "auto_advance_wave5")
    assert res_ok["stagnation_circuit_breaker"] is False


def test_f3_w4_p16_uses_raw_bundle_quotes_no_double_slippage() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_wave4_joint_oof.orchestrator import _apply_w4_p16_xshg_ruler_to_wave3_signals

    t0 = 34_800_000_000_000
    bundle = _make_synthetic_bundle(market="XSHG", dates=("2024-07-01",), codes=("600000",), decision_ns_list=(t0,), ref_px=10.0)
    bundle.pre_bid1[:] = 9.99
    bundle.pre_ask1[:] = 10.01
    bundle.entry_1m_vwap[:] = 10.05
    r7 = {"XSHG:60": {"latency_friction_bp": 2.0}}
    lu = {"2024-07-01": {"600000": 11.0}}
    ld = {"2024-07-01": {"600000": 9.0}}
    expected_px, _ = compute_xshg_conservative_entry_px(
        board="60", side="buy",
        pre_bid1=float(bundle.pre_bid1[0]),
        pre_ask1=float(bundle.pre_ask1[0]),
        entry_1m_vwap=float(bundle.entry_1m_vwap[0]),
        limit_down_px=9.0, limit_up_px=11.0, r7_by_market_board=r7,
    )
    # 故意传入含高滑点的 Wave 3 entry_exec_px=10.12，验证不反推也不与 10.12 取 max
    sig = CandidateSignal(
        date="2024-07-01", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
        exit_at_ns=t0 + 900_000_000_000, horizon_tag="60m", code="600000", market="XSHG",
        board="60", pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=20.0, resid_edge_lcb_bp=18.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=18.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
        net_edge_lcb_bp=10.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        pre_opp_l2_depth_rmb=300_000.0, suggested_order_rmb=30_000.0,
        ref_price=10.0, entry_exec_px=10.12, exit_exec_px=10.15, exit_ref_price=10.15,
    )
    out = _apply_w4_p16_xshg_ruler_to_wave3_signals([sig], bundle=bundle, daily_limit_ups=lu, daily_limit_downs=ld, r7_mb=r7)
    assert out[0].entry_exec_px == pytest.approx(expected_px, abs=1e-9)
    assert out[0].entry_exec_px < 10.12

    # 缺失决策时戳须 fail-closed
    sig_miss = CandidateSignal(**{**sig.__dict__, "decision_at_ns": t0 + 1_000})
    with pytest.raises(KeyError, match="W4-P16"):
        _apply_w4_p16_xshg_ruler_to_wave3_signals([sig_miss], bundle=bundle, daily_limit_ups=lu, daily_limit_downs=ld, r7_mb=r7)


def test_f4a_lcb_fallback_not_identity_and_full_d_val_with_post_selection() -> None:
    from research.t0_wave4_joint_oof.decay_curve_engine import _apply_lcb_calibration

    # R1-P0-6: 收缩兜底公式 (1-w)*mu_prior + w*(raw+bias) - sz*se_pred（非恒等式，且不将强正信号硬压成负值）
    raw = np.array([60.0, 60.0, 60.0], dtype=np.float64)
    res_fb = _apply_lcb_calibration(
        raw,
        {"mu_prior_bp": 0.0, "bias_offset_bp": -1.0, "se_pred_bp": 2.0, "sidak_z": 2.44, "shrinkage_w": 0.5},
        None,
    )
    expected_fb = 0.5 * 0.0 + 0.5 * (60.0 - 1.0) - 2.44 * 2.0
    np.testing.assert_allclose(res_fb, expected_fb, atol=1e-12)
    assert np.all(res_fb > 0.0)
    assert np.all(res_fb < (60.0 - 1.0 - 2.44 * 2.0))
    res_zero = _apply_lcb_calibration(
        np.array([0.0], dtype=np.float64),
        {"mu_prior_bp": 0.0, "bias_offset_bp": 0.0, "se_pred_bp": 2.0, "sidak_z": 2.44, "shrinkage_w": 0.5},
        None,
    )
    assert res_zero[0] <= 0.0

    # calibrate_post_selection_horizon_d_val 使用全量有效 D_val 行并支持 > 8 桶 PAVA
    rng = np.random.default_rng(7)
    n_v = 600
    preds_15 = rng.normal(5.0, 10.0, size=n_v)
    preds_60 = rng.normal(15.0, 10.0, size=n_v)  # 故意让 60m 大多数获胜
    y_15 = 0.8 * preds_15 + rng.normal(0.0, 2.0, size=n_v)
    y_60 = 0.8 * preds_60 + rng.normal(0.0, 2.0, size=n_v)
    v_dates = [f"2024-06-{(i % 20) + 1:02d}" for i in range(n_v)]
    cal = calibrate_post_selection_horizon_d_val(
        val_raw_pred_by_h={"15m": preds_15, "60m": preds_60},
        val_true_by_h={"15m": y_15, "60m": y_60},
        val_dates=v_dates,
        min_bin_obs=15,
    )
    assert cal["per_horizon"]["15m"]["n_obs"] == n_v
    assert cal["per_horizon"]["15m"]["n_pava_blocks"] >= 2
    assert cal["post_selection_model"] is not None

    # 非 fallback 时须与 post_selection_model LCB 取保守 min
    probe = np.array([10.0, 10.0], dtype=np.float64)
    lcb_with_ps = _apply_lcb_calibration(
        probe,
        cal["per_horizon"]["15m"],
        cal["per_horizon_models"]["15m"],
        post_selection_model=cal["post_selection_model"],
    )
    lcb_no_ps = _apply_lcb_calibration(
        probe,
        cal["per_horizon"]["15m"],
        cal["per_horizon_models"]["15m"],
        post_selection_model=None,
    )
    assert np.all(np.isfinite(lcb_with_ps))
    assert np.all(lcb_with_ps <= lcb_no_ps + 1e-12)


def test_f4b_q_star_edge_is_base_spread_net_no_double_spread() -> None:
    curve_x = np.array([0.0, 50_000.0, 200_000.0])
    curve_y = np.array([4.0, 4.0, 4.0])  # 全平坦 4 bp 基础半点差，无额外冲击
    kw: dict[str, Any] = {
        "board": "00", "side": "buy", "ref_price": 10.0, "limit_down_px": 9.0, "limit_up_px": 11.0,
        "gross_edge_lcb_bp": 10.0, "horizon_minutes": 15.0, "lambda_t_bp_per_min": 0.0,
        "d10_opp_rmb": 400_000.0, "prior_20d_3m_turnover_med_rmb": 5_000_000.0,
        "free_cash_rmb": 500_000.0, "phi": 0.70, "base_half_spread_bp": 4.0,
        "book_entry_curve": (curve_x, curve_y), "book_exit_curve": (curve_x, curve_y),
    }
    q_legacy = solve_optimal_order_shares_q_star(**kw, edge_is_base_spread_net=False)
    q_w4 = solve_optimal_order_shares_q_star(**kw, edge_is_base_spread_net=True)
    assert q_legacy.q_star == 0  # 10 - 6.8 - 4 - 4 = -4.8 bp
    assert q_w4.q_star > 0       # 仅扣超出 ex_y[0]/ox_y[0] 的边际冲击 0 bp -> +3.2 bp


def test_f4c_beta_neutralization_and_causal_market_drift_head() -> None:
    from research.t0_wave4_joint_oof.orchestrator import _run_market_wave4_engine

    n = 4
    t_c = build_dual_anchor_horizon_targets(
        market="XSHE", side="buy",
        pre_bid1=np.full(n, 9.99), pre_ask1=np.full(n, 10.01),
        entry_next_bid1=np.full(n, 9.99), entry_next_ask1=np.full(n, 10.01),
        entry_buy_sweep_extra_bp=np.zeros(n), entry_sell_sweep_extra_bp=np.zeros(n),
        entry_1m_vwap=np.full(n, 10.0), spread_bp=np.full(n, 20.0),
        limit_down_px=np.full(n, 9.0), limit_up_px=np.full(n, 11.0),
        exit_by_horizon={
            "15m": {"bid1": np.full(n, 10.10), "ask1": np.full(n, 10.12), "locked": np.zeros(n, dtype=bool)},
        },
        horizon_source_types={h: ("r_clock_l10" if h == "15m" else "unavailable") for h in WAVE4_HORIZONS},
        day_idx=np.array([0, 1, 2, 3]), f5_settle_day_idx=np.array([0, 1, 2, 3]),
        is_f5_locked=np.zeros(n, dtype=bool), cutoff_limit_ret_bp=np.full(n, -1000.0),
        realized_f5_ret_bp=np.full(n, np.nan),
        markets=np.full(n, "XSHE", dtype=object), boards=np.full(n, "00", dtype=object),
        boundary_day_idx=4, purge_days=1, r7_by_market_board={},
        beta_20d_mkt=np.array([1.5, 1.5, 0.1, 4.0]),  # clip -> [1.5, 1.5, 0.10, 3.50]
        mkt_mid_ret_bp_by_horizon={"15m": np.full(n, 20.0)},
    )
    assert t_c["beta_neutralized"] is True
    # 延续锚点原始 mid_t=10.00 -> mid_h=10.11 = +110 bp；中性化扣 beta*20 = [30, 30, 2, 70]
    np.testing.assert_allclose(t_c["cont_mid_targets"]["15m"], np.array([80.0, 80.0, 108.0, 40.0]), atol=1e-6)

    # 端到端 _run_market_wave4_engine 输出 mkt_drift_audit 与 signals_by_fold_start
    dates = tuple(f"2024-06-{i:02d}" for i in range(1, 21))
    bundle = _make_synthetic_bundle(
        market="XSHE", dates=dates, codes=("000001", "000002", "000003"), board_ids=(2, 2, 2),
        decision_ns_list=(34_500_000_000_000, 34_800_000_000_000, 35_400_000_000_000),
    )
    bundle.X[:] = np.random.default_rng(42).normal(size=bundle.X.shape).astype(np.float32)
    # 添加真实期指 1m 序列供 MarketDriftHead 在 < b_test - purge_d 拟合
    t_bars = np.array([34_440_000_000_000, 34_500_000_000_000, 34_800_000_000_000, 35_400_000_000_000, 36_300_000_000_000], dtype=np.int64)
    c_bars = np.array([5000.0, 5002.0, 5004.0, 5003.0, 5006.0], dtype=np.float64)
    intraday_1m = {d: {"IF": (t_bars, c_bars), "IC": (t_bars, c_bars), "IM": (t_bars, c_bars)} for d in dates}
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        m_res = _run_market_wave4_engine(
            mkt="XSHE", bundle=bundle, fold_starts=[dates[16]], eval_dates_set=set(dates[16:]),
            stage="phase-a-speed-gate", r7_mb={}, pit_members=None, book_model=None,
            workers=1, threads_per_worker=1, ckpt_dir=Path(td),
            ensemble_specs=((0, 10, 3),), stopping_cfg=StoppingAndReplacementConfig(),
            phi_val=0.70, intraday_1m_series=intraday_1m,
        )
    assert "mkt_drift_audit" in m_res and m_res["mkt_drift_audit"]["folds_x_horizons_fitted"] > 0
    assert dates[16] in m_res["signals_by_fold_start"]


def test_f5_per_horizon_f5_purge_remaining_horizon_hazard_and_cutoff_145657() -> None:
    from research.t0_wave4_joint_oof.orchestrator import _build_signals_from_predictions, _w4_fold_worker_run

    # 1) 逐期限 F5 purge：顶层 60m c_real_f5 已置 NaN，但 15m 越界未置 NaN -> 必须抛 CausalLeakageError
    with pytest.raises(CausalLeakageError, match="D_core\\[15m\\]"):
        _w4_fold_worker_run(
            {
                "threads_per_worker": 1, "idx_core": np.array([0]), "idx_val": np.array([1]),
                "idx_test": np.array([2]), "purge_d": 1, "val_start": 2, "b_test": 3,
                "c_f5": np.array([0]), "c_real_f5": np.array([np.nan]),
                "v_f5": np.array([0]), "v_real_f5": np.array([np.nan]),
                "c_f5_by_h": {"15m": np.array([1])},
                "ex_c": {"15m": {"realized_f5_ret_bp": np.array([-300.0])}},
            },
            direct_X=np.zeros((3, 2), dtype=np.float32),
        )

    # 2) remaining-horizon hazard 过滤 + 14:56:57 强制截断
    from research.t0_wave4_joint_oof.stopping_and_replacement import _remaining_trading_minutes_to_cutoff

    t1 = 10 * 3600 * 1_000_000_000
    t2 = t1 + 300_000_000_000  # +5m, 剩 10m
    assert _remaining_trading_minutes_to_cutoff(t2, t1 + 900_000_000_000) == pytest.approx(10.0)
    assert _remaining_trading_minutes_to_cutoff(
        (11 * 60 + 20) * 60 * 1_000_000_000,
        (13 * 60 + 10) * 60 * 1_000_000_000,
    ) == pytest.approx(20.0)
    bundle = _make_synthetic_bundle(
        market="XSHE", dates=("2024-06-24",), codes=("000001",), board_ids=(2,),
        decision_ns_list=(t1, t2), trigger_kinds=(0, 0), ref_px=10.0,
    )
    bundle.exit_data_by_horizon["15m"]["exit_at_ns"][:] = t1 + 900_000_000_000
    lim_u = {"2024-06-24": {"000001": 11.0}}
    lim_d = {"2024-06-24": {"000001": 9.0}}
    # 仅 60m hazard 高（> 剩 10m）-> 不得触发逃生
    traj_long_haz = {(0, 0): [(1, t2, "grid18", {"5m": 5.0}, {"3m": 0.01, "60m": 0.90})]}
    sigs_no, info_no = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=bundle, pred_entry_lcb_by_h={"15m": np.array([25.0])}, pred_haz_by_h={"15m": np.array([0.01])},
        r7_by_market_board={}, lim_up=lim_u, lim_dn=lim_d, phi_val=0.70, traj_index_by_dc=traj_long_haz,
    )
    assert info_no["hazard_escape_count"] == 0 and sigs_no[0].exit_at_ns == t1 + 900_000_000_000
    # 5m hazard 高（<= 剩 10m）-> 必须触发逃生
    traj_short_haz = {(0, 0): [(1, t2, "grid18", {"5m": 5.0}, {"5m": 0.90})]}
    sigs_yes, info_yes = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=bundle, pred_entry_lcb_by_h={"15m": np.array([25.0])}, pred_haz_by_h={"15m": np.array([0.01])},
        r7_by_market_board={}, lim_up=lim_u, lim_dn=lim_d, phi_val=0.70, traj_index_by_dc=traj_short_haz,
    )
    assert info_yes["hazard_escape_count"] == 1 and sigs_yes[0].exit_at_ns == t2 + 3_000_000_000

    # 计划平仓越过 14:56:57 -> 必截断至 CLOSE_CUTOFF_NS_145657 且计数 +1
    bundle.exit_data_by_horizon["60m"]["exit_at_ns"][:] = CLOSE_CUTOFF_NS_145657 + 60_000_000_000
    sigs_cut, info_cut = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=bundle, pred_entry_lcb_by_h={"60m": np.array([25.0])}, pred_haz_by_h={"60m": np.array([0.01])},
        r7_by_market_board={}, lim_up=lim_u, lim_dn=lim_d, phi_val=0.70,
    )
    assert info_cut["close_cutoff_145657_count"] == 1 and sigs_cut[0].exit_at_ns == CLOSE_CUTOFF_NS_145657


def test_f6_106bit_conservation_sub_1e7_marginal_cap_mark_refresh_and_qfb_zero() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal

    t0 = 9 * 3600 * 1_000_000_000 + 35 * 60 * 1_000_000_000
    codes = ("000001", "000002")
    prices = (13.37, 27.83)
    ld = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=100_000_000.0,
        initial_free_cash_rmb=100_000_000.0 - (1_000_000 * 13.37 + 1_000_000 * 27.83),
        initial_settled_shares={c: 1_000_000 for c in codes},
        initial_marks={c: p for c, p in zip(codes, prices)},
        limit_up_prices={c: round(p * 1.10, 2) for c, p in zip(codes, prices)},
        limit_down_prices={c: round(p * 0.90, 2) for c, p in zip(codes, prices)},
        code_boards={c: "00" for c in codes},
    )
    for step in range(1000):
        ts = t0 + step * 1_000_000
        for idx, (c, px) in enumerate(zip(codes, prices)):
            oid = f"c_{step}_{idx}"
            lid = f"l_{step}_{idx}"
            ok, rsn = ld.submit_buy_first_entry(
                order_id=oid, leg_id=lid, code=c, qty=300,
                order_limit_px=round(px * 1.02, 2), t_decision_ns=ts, t_order_send_ns=ts, ref_px=px,
            )
            assert ok, rsn
            fpx = round(px + (0.01 if step % 2 == 0 else -0.01), 2)
            ld.on_buy_first_entry_fill(FillEvent(
                order_id=oid, leg_role="buy_first_entry", code=c, side="buy",
                t_order_send_ns=ts, t_fill_exch_ns=ts + 100_000, t_ack_ns=ts + 200_000,
                filled_shares=300, fill_px=fpx, fee_rmb=300.0 * fpx * ld.buy_fee_rate,
            ))
            ld.on_buy_first_entry_ack(oid, ts + 200_000)
            xoid = f"x_{step}_{idx}"
            ok_x, rsn_x = ld.submit_buy_first_exit(order_id=xoid, leg_id=lid, qty=300, t_order_send_ns=ts + 300_000, ref_px=fpx)
            assert ok_x, rsn_x
            ld.on_buy_first_exit_fill(FillEvent(
                order_id=xoid, leg_role="buy_first_exit", code=c, side="sell",
                t_order_send_ns=ts + 300_000, t_fill_exch_ns=ts + 400_000, t_ack_ns=ts + 500_000,
                filled_shares=300, fill_px=px, fee_rmb=300.0 * px * ld.sell_fee_rate,
            ))
            ld.on_buy_first_exit_ack(xoid, ts + 500_000)
    assert ld.max_conservation_err_rmb < 1e-7

    # marginal_t0_capacity_bp_per_rmb 透传 + last_mark_px 因果刷新 + q_fb==0 禁递增 executed
    t1 = 10 * 3600 * 1_000_000_000
    ld2 = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=202_000.0,
        initial_free_cash_rmb=2_000.0,
        initial_settled_shares={"000001": 10_000, "000002": 10_000},
        initial_marks={"000001": 10.0, "000002": 10.0},
        limit_up_prices={"000001": 11.0, "000002": 11.0},
        limit_down_prices={"000001": 9.0, "000002": 9.0},
        code_boards={"000001": "00", "000002": "00"},
    )
    sig_m = CandidateSignal(
        date="2024-06-27", decision_at_ns=t1, info_available_at_ns=t1 - 1_000_000_000,
        exit_at_ns=t1 + 900_000_000_000, horizon_tag="60m", code="000001", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=20.0, resid_edge_lcb_bp=18.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=18.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
        net_edge_lcb_bp=10.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        pre_opp_l2_depth_rmb=400_000.0, suggested_order_rmb=1_500.0,
        ref_price=10.25, entry_exec_px=10.25, exit_exec_px=10.30, exit_ref_price=10.30,
        order_limit_px=10.30, marginal_t0_capacity_bp_per_rmb=2.5e-5,
    )
    r2 = ld2.run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_m],
        daily_close_marks={"2024-06-27": {"000001": 10.25, "000002": 10.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True,
    )
    assert ld2.last_mark_px["000001"] == pytest.approx(10.25)
    assert ld2.marginal_t0_capacity_bp_per_rmb["000001"] == pytest.approx(2.5e-5)
    assert r2["summary"]["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB

    # q_fb==0：释放 A 仅够 500 元但 B 需 100 股*10 元 >= 1000 元 -> w4_rmb_replacement_executed_count 保持 0
    ld3 = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=201_200.0,
        initial_free_cash_rmb=1_200.0,
        initial_settled_shares={"000001": 10_000, "000002": 10_000},
        initial_marks={"000001": 10.0, "000002": 10.0},
        limit_up_prices={"000001": 11.0, "000002": 11.0},
        limit_down_prices={"000001": 9.0, "000002": 9.0},
        code_boards={"000001": "00", "000002": "00"},
    )
    sig_a = CandidateSignal(
        date="2024-06-27", decision_at_ns=t1, info_available_at_ns=t1 - 1_000_000_000,
        exit_at_ns=t1 + 3600_000_000_000, horizon_tag="60m", code="000001", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=1.0, resid_edge_lcb_bp=1.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=9.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
        net_edge_lcb_bp=1.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        pre_opp_l2_depth_rmb=400_000.0, suggested_order_rmb=1_000.0,
        ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.01, exit_ref_price=10.01, order_limit_px=10.05,
    )
    sig_b_hi = CandidateSignal(
        date="2024-06-27", decision_at_ns=t1 + 60_000_000_000, info_available_at_ns=t1 + 59_000_000_000,
        exit_at_ns=t1 + 3600_000_000_000, horizon_tag="60m", code="000002", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=500.0, resid_edge_lcb_bp=500.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=508.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
        net_edge_lcb_bp=500.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        pre_opp_l2_depth_rmb=400_000.0, suggested_order_rmb=5_000.0,
        ref_price=30.0, entry_exec_px=30.0, exit_exec_px=30.5, exit_ref_price=30.5, order_limit_px=30.10,
    )
    r3 = ld3.run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_a, sig_b_hi],
        daily_close_marks={"2024-06-27": {"000001": 10.0, "000002": 30.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True, w4_switch_hysteresis_rmb=10.0,
    )
    assert r3["summary"]["w4_rmb_replacement_executed_count"] == 0
    assert r3["summary"]["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_f7_sse340_duplicate_key_rejected_and_step4b_signals_bundle_resume_and_parity_thresholds(tmp_path: Path) -> None:
    from hashlib import sha256 as _sha256
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel
    from research.t0_wave4_joint_oof.feature_mount import (
        S3_SSE340_COLLECTION,
        S3_W4_TRACK2,
        W4_DAILY_COLS,
        W4_MINUTE_COLS,
        attach_wave4_track2_features_to_panel,
    )

    # 1) SSE340 重复 (date, code) 必拒
    dates = ("2024-06-26",)
    codes = ("600000",)
    sse_cols = [f"sse_f_{i:03d}__win_0930_0935" for i in range(SSE340_EXPECTED_COL_COUNT)]
    bundle = _make_synthetic_bundle(market="XSHG", dates=dates, codes=codes, feature_names=("snap_spread_bp",), decision_ns_list=(34_800_000_000_000,))
    store: dict[str, bytes] = {}
    store[f"{S3_W4_TRACK2}/daily_priors_w4_xshg.parquet"] = _parquet_bytes(pd.DataFrame([{"date": "2024-06-26", "code": "600000", **{c: 1.0 for c in W4_DAILY_COLS}}]))
    store[f"{S3_W4_TRACK2}/minute_features_w4_xshg/2024-06-26.parquet"] = _parquet_bytes(pd.DataFrame([{"code": "600000", "bar_end_ns": 34_800_000_000_000, "fut_avail_ns": 34_800_000_000_000, **{c: 1.0 for c in W4_MINUTE_COLS}}]))
    store[S3_SSE340_COLLECTION] = json.dumps({
        "schema_version": 1, "exchange": "XSHG", "columns": sse_cols,
        "banks": [{"root": "/home/wenjie/hdd-store/outputs/sirui/b0", "dates": ["2024-06-26"]}],
    }).encode("utf-8")
    dup_df = pd.DataFrame([{"date": "2024-06-26", "code": "600000", **{c: 2.0 for c in sse_cols}}] * 2)
    raw_dup = _parquet_bytes(dup_df)
    store["outputs/sirui/b0/model328/shards/date=2024-06-26.parquet"] = raw_dup
    store["outputs/sirui/b0/day_receipts/2024-06-26/model328/receipt.json"] = json.dumps({"artifacts": [{"role": "panel", "sha256": _sha256(raw_dup).hexdigest()}]}).encode("utf-8")

    class _FakeS3:
        bucket = "wenjie"
        max_bytes = 256 * 1024 * 1024
        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            return store.get(key)

    with pytest.raises(PITContractError, match="重复"):
        attach_wave4_track2_features_to_panel(
            bundle, s3=_FakeS3(), catalog=DevSealedCatalog(max_date=DEV_MAX_DATE),  # type: ignore[arg-type]
            max_date="2024-06-28", merged_feature_manifest=None, attach_barra17=False, attach_sse340=True, prefetch_workers=1,
        )

    # 2) step4b_*_signals_bundle.pkl 断点续跑 + parity 阈值 (1e-4 软告警 / 0.05 硬失败)
    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")

    def _prep_case(sub: str, ref_mean_bp: float) -> tuple[Path, Path, dict[str, Any], list[str]]:
        s_in = tmp_path / f"{sub}_in"
        s_out = tmp_path / f"{sub}_out"
        s_in.mkdir()
        s_out.mkdir()
        for src in (
            RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
            RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json",
            RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
            RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
            RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json",
            RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
            RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
            RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
            RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
        ):
            (s_in / src.name).write_bytes(src.read_bytes())
        oof_d = ("2024-07-01", "2024-07-02", "2024-09-24", "2024-10-16", "2025-01-02", "2025-02-03", "2025-04-01")
        all_d = ("2024-06-27", "2024-06-28", *oof_d)
        (s_in / "wave3_joint_oof_308d_summary.json").write_text(
            json.dumps({
                "primary_selection_horizon": "60m", "n_oof_days": len(oof_d),
                "arms": {"CSI300__ARCH1_PURE_SPOT_BASE": {"daily_mean_pure_t0_net_bp": ref_mean_bp}},
            }),
            encoding="utf-8",
        )
        (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(json.dumps({"passed": True, "oof_days_touched": 0}), encoding="utf-8")
        (s_out / "real_warmup117d_w4_capital_curves.json").write_text(
            json.dumps({
                "passed": True, "oof_days_touched": 0, "n_days": 117,
                "locked_oof_knees_by_slice": {"CSI300": {"f_fut_star": 0.20, "credit_star_rmb": 15_000_000.0, "curve_b_spot_ratio": 0.95}},
                "locked_stopping_and_replacement_config": {"kappa": 0.75, "hysteresis_checks_m": 2, "theta_hazard_escape": 0.15, "switch_hysteresis_rmb": 50.0},
                "locked_arch4_dynamic_hedge_min_deadband_rmb": 100_000.0,
            }),
            encoding="utf-8",
        )
        calls: list[str] = []
        b_sz = _make_synthetic_bundle(market="XSHE", dates=all_d, codes=("000001",), board_ids=(2,))
        b_sh = _make_synthetic_bundle(market="XSHG", dates=all_d, codes=("600000",), board_ids=(0,))
        pit_m = {"csi300_by_snap": {"2024-06-27": {"000001", "600000"}}, "csi500_by_snap": {"2024-06-27": set()}, "csi1000_by_snap": {"2024-06-27": set()}, "csi2000_by_snap": {"2024-06-27": set()}, "csi2000_weights_by_ym": {}}
        fb = {"daily_futures_marks": {d: {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0} for d in all_d}, "intraday_futures_marks": {}, "intraday_1m_series": {}}

        def _mk_runner(**kw: Any) -> dict[str, Any]:
            mkt = kw["mkt"]
            calls.append(mkt)
            pk = kw["ckpt_dir"] / f"r_{mkt.lower()}.pkl"
            pk.write_bytes(pickle.dumps({"mkt": mkt}))
            return {"fit_seconds": 0.01, "train_rows": 10, "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}], "pkl_paths": [pk], "dataset_reused_total": 0, "signals": [], "marginal_cap_samples": [], "stop_and_q_telemetry": {}, "km_audit": {}}

        deps = {
            "all_dates": all_d, "oof_dates": oof_d, "pit_members": pit_m, "fut_bundle": fb,
            "market_bundles": {"XSHE": b_sz, "XSHG": b_sh},
            "book_slice_model": BookSliceImpactModel(json.loads((s_in / "book.json").read_text(encoding="utf-8"))),
            "cost_adapter": object(),
            "w3_signal_gen_fn": lambda **kw: ([], {}),
            "w4_market_runner_fn": _mk_runner,
            "attach_fn": lambda bundle, **kw: {"attached_count": 0},
            "slices": ("CSI300",), "expected_w3_oof_days": len(oof_d), "enforce_w3_parity": True,
        }
        return s_in, s_out, deps, calls

    # 软告警 (diff = 0.005 bp) 不失败，且先 XSHG 复用内存再 XSHE；二次调用命中断点续跑不再调 runner
    in_soft, out_soft, deps_soft, calls_soft = _prep_case("soft", ref_mean_bp=0.005)
    r_soft = execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=in_soft, out_dir=out_soft, workers=1, threads_per_worker=1, git_revision="rev1", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=deps_soft)
    assert r_soft["passed"] is True
    assert calls_soft == ["XSHG", "XSHE"]
    sum_soft = json.loads((out_soft / "wave4_joint_oof_308d_summary.json").read_text(encoding="utf-8"))
    assert sum_soft["wave3_orig_parity_soft_warning_ge_1e4_bp"] is True
    # 模拟末步转正前崩溃（台账不存在且启动锁 finalized=False、同 git_revision）
    (out_soft / "trial_ledger_xshe_wave4.json").unlink()
    (out_soft / "trial_ledger_xshg_wave4.json").unlink()
    lock_p_soft = out_soft / "step4b_exam_started_lock.json"
    lk_d = json.loads(lock_p_soft.read_text(encoding="utf-8"))
    lk_d["finalized"] = False
    lock_p_soft.write_text(json.dumps(lk_d), encoding="utf-8")
    calls_soft.clear()
    r_resumed = execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=in_soft, out_dir=out_soft, workers=1, threads_per_worker=1, git_revision="rev1", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=deps_soft)
    assert r_resumed["passed"] is True
    assert calls_soft == []  # 命中 signals_bundle.pkl 断点续跑

    # 篡改 signals_bundle.pkl 必抛 CheckpointIntegrityError
    (out_soft / "trial_ledger_xshe_wave4.json").unlink()
    (out_soft / "trial_ledger_xshg_wave4.json").unlink()
    lk_d["finalized"] = False
    lock_p_soft.write_text(json.dumps(lk_d), encoding="utf-8")
    sb_f = out_soft / "ckpt_step4b" / "step4b_xshe_signals_bundle.pkl"
    sb_f.write_bytes(sb_f.read_bytes() + b"TAMPER")
    with pytest.raises(CheckpointIntegrityError):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=in_soft, out_dir=out_soft, workers=1, threads_per_worker=1, git_revision="rev1", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=deps_soft)

    # 硬失败 (diff = 0.06 bp >= 0.05 bp)：必须在调用任何 W4 runner 之前拦截（0 个波次 4 OOF 折被触碰）
    in_hard, out_hard, deps_hard, calls_hard = _prep_case("hard", ref_mean_bp=0.06)
    with pytest.raises(RuntimeError, match="0.05 bp"):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=in_hard, out_dir=out_hard, workers=1, threads_per_worker=1, git_revision="rev1", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=deps_hard)
    assert calls_hard == []


def test_daily_summary_catalog_allows_dev_span_and_blocks_holdout() -> None:
    """跨期单文件日频汇总表允许 <= DEV_MAX_DATE 且按 <= warmup_cutoff_date 过滤，> DEV_MAX_DATE 必抛 CatalogBoundaryError。"""
    from research.t0_eval_fixture.dev_catalog import CatalogBoundaryError, DevSealedCatalog
    from research.t0_wave4_joint_oof.feature_mount import (
        S3_W4_TRACK2,
        W4_DAILY_COLS,
        W4_MINUTE_COLS,
        attach_wave4_track2_features_to_panel,
    )

    dates = ("2024-06-26",)
    codes = ("600000",)
    bundle_dev = _make_synthetic_bundle(
        market="XSHG", dates=dates, codes=codes, feature_names=("snap_spread_bp",), decision_ns_list=(34_800_000_000_000,),
    )
    bundle_hold = _make_synthetic_bundle(
        market="XSHG", dates=dates, codes=codes, feature_names=("snap_spread_bp",), decision_ns_list=(34_800_000_000_000,),
    )
    min_bytes = _parquet_bytes(pd.DataFrame([{
        "code": "600000", "bar_end_ns": 34_800_000_000_000, "fut_avail_ns": 34_800_000_000_000,
        **{c: 1.0 for c in W4_MINUTE_COLS},
    }]))
    dev_df = pd.DataFrame([
        {"date": "2024-06-26", "code": "600000", **{c: 3.0 for c in W4_DAILY_COLS}},
        {"date": "2025-07-15", "code": "600000", **{c: 99.0 for c in W4_DAILY_COLS}},
    ])
    hold_df = pd.DataFrame([
        {"date": "2024-06-26", "code": "600000", **{c: 3.0 for c in W4_DAILY_COLS}},
        {"date": "2025-10-09", "code": "600000", **{c: 99.0 for c in W4_DAILY_COLS}},
    ])

    def _mk_s3(daily_bytes: bytes) -> Any:
        st = {
            f"{S3_W4_TRACK2}/daily_priors_w4_xshg.parquet": daily_bytes,
            f"{S3_W4_TRACK2}/minute_features_w4_xshg/2024-06-26.parquet": min_bytes,
        }
        class _FakeS3:
            bucket = "wenjie"
            max_bytes = 256 * 1024 * 1024
            def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
                return st.get(key)
        return _FakeS3()

    aud = attach_wave4_track2_features_to_panel(
        bundle_dev,
        s3=_mk_s3(_parquet_bytes(dev_df)),
        catalog=DevSealedCatalog(max_date="2024-06-28"),
        max_date="2024-06-28",
        merged_feature_manifest=None,
        attach_barra17=False,
        attach_sse340=False,
        prefetch_workers=1,
    )
    assert aud["w4_cols_attached"] == 10
    j_d = bundle_dev.feature_names.index(W4_DAILY_COLS[0])
    assert float(bundle_dev.X[0, j_d]) == pytest.approx(3.0)

    with pytest.raises(CatalogBoundaryError):
        attach_wave4_track2_features_to_panel(
            bundle_hold,
            s3=_mk_s3(_parquet_bytes(hold_df)),
            catalog=DevSealedCatalog(max_date="2024-06-28"),
            max_date="2024-06-28",
            merged_feature_manifest=None,
            attach_barra17=False,
            attach_sse340=False,
            prefetch_workers=1,
        )


def test_vectorized_xshg_entry_px_parity_exact() -> None:
    """向量化 XSHG entry_px 与标量 compute_xshg_conservative_entry_px 在 60/688 与 buy/sell 全路径保持 1e-12 一致。"""
    pb = np.array([9.99, 50.00, 1.00, 20.00], dtype=np.float64)
    pa = np.array([10.01, 50.05, 1.01, 20.04], dtype=np.float64)
    v1m = np.array([10.05, 49.90, 0.0, np.nan], dtype=np.float64)
    ld = np.array([9.00, 40.00, 0.90, 16.00], dtype=np.float64)
    lu = np.array([11.00, 60.00, 1.10, 24.00], dtype=np.float64)
    boards = np.array(["60", "688", "60", "688"], dtype=object)
    ex_b = np.array([10.10, 50.50, 1.02, 20.20], dtype=np.float64)
    ex_a = np.array([10.11, 50.55, 1.03, 20.25], dtype=np.float64)
    r7 = {
        "XSHG.60": {"adverse_bin_taker_cost_bp": 11.0, "mean_maker_half_spread_bp": 6.0},
        "XSHG.688": {"adverse_bin_taker_cost_bp": 14.0, "mean_maker_half_spread_bp": 7.0},
    }
    n = len(pb)
    for side in ("buy", "sell"):
        res = build_dual_anchor_horizon_targets(
            market="XSHG", side=side, pre_bid1=pb, pre_ask1=pa,
            entry_next_bid1=np.full(n, np.nan), entry_next_ask1=np.full(n, np.nan),
            entry_buy_sweep_extra_bp=np.zeros(n), entry_sell_sweep_extra_bp=np.zeros(n),
            entry_1m_vwap=v1m, spread_bp=np.full(n, 10.0), limit_down_px=ld, limit_up_px=lu,
            exit_by_horizon={"15m": {"bid1": ex_b, "ask1": ex_a, "locked": np.zeros(n, dtype=bool)}},
            horizon_source_types={h: ("r_clock_l10" if h == "15m" else "unavailable") for h in WAVE4_HORIZONS},
            day_idx=np.array([0, 1, 2, 3]), f5_settle_day_idx=np.array([0, 1, 2, 3]),
            is_f5_locked=np.zeros(n, dtype=bool), cutoff_limit_ret_bp=np.full(n, -1000.0),
            realized_f5_ret_bp=np.full(n, np.nan),
            markets=np.full(n, "XSHG", dtype=object), boards=boards,
            boundary_day_idx=4, purge_days=1, r7_by_market_board=r7, fee_bp=0.0,
        )
        expected = np.empty(n, dtype=np.float64)
        for i in range(n):
            px_i, _ = compute_xshg_conservative_entry_px(
                board=str(boards[i]), side=side, pre_bid1=float(pb[i]), pre_ask1=float(pa[i]),
                entry_1m_vwap=(float(v1m[i]) if np.isfinite(v1m[i]) else 0.0),
                limit_down_px=float(ld[i]), limit_up_px=float(lu[i]), r7_by_market_board=r7,
            )
            expected[i] = (ex_b[i] / px_i - 1.0) * 1e4 if side == "buy" else (1.0 - ex_a[i] / px_i) * 1e4
        np.testing.assert_allclose(res["entry_targets"]["15m"], expected, atol=1e-11)


# =============================================================================
# O1-O7：单缓冲 SharedMemory、零拷贝折、q* 出入场对齐、崩溃安全、因果涨跌停、成熟 F5、换仓去重费、Šidák Gate G2
# =============================================================================

def test_o1_single_buffer_shm_inplace_attach_and_w3_prefix_read() -> None:
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_synth.split_regime_lgbm import (
        SplitRegimeSynthPipeline,
        _SharedArrayPool,
        _open_shm_readonly,
    )
    from research.t0_wave4_joint_oof.feature_mount import (
        S3_W4_TRACK2,
        W4_DAILY_COLS,
        W4_MINUTE_COLS,
        attach_wave4_track2_features_to_panel,
        estimate_wave4_attach_extra_cols,
    )

    extra_sz = estimate_wave4_attach_extra_cols("XSHE", None, attach_barra17=True, attach_sse340=False)
    extra_sh = estimate_wave4_attach_extra_cols("XSHG", None, attach_barra17=True, attach_sse340=True)
    assert extra_sz == 10 + 17
    assert extra_sh == 10 + 17 + 340

    dates = ("2024-06-26", "2024-06-27")
    codes = ("000001",)
    base_feats = ("snap_spread_bp", "dup_base_col")
    bundle = _make_synthetic_bundle(
        market="XSHE", dates=dates, codes=codes, feature_names=base_feats,
        decision_ns_list=(34_800_000_000_000,),
    )
    n_rows = int(bundle.X.shape[0])
    alloc_cols = len(base_feats) + 9  # 11: 0 dropped -> need 12 > 11 (reject); 1 dropped -> need 11 <= 11 (accept)
    shm_pool = _SharedArrayPool()
    try:
        buf = np.full((n_rows, alloc_cols), np.nan, dtype=np.float32)
        buf[:, : len(base_feats)] = bundle.X
        shm_spec = shm_pool.put("X", buf)
        bundle.X = buf[:, : len(base_feats)]

        # 预留列不足必抛 ValueError
        store = {
            f"{S3_W4_TRACK2}/daily_priors_w4_xshe.parquet": _parquet_bytes(
                pd.DataFrame([{"date": d, "code": "000001", **{c: 2.5 for c in W4_DAILY_COLS}} for d in dates])
            ),
            f"{S3_W4_TRACK2}/minute_features_w4_xshe/2024-06-26.parquet": _parquet_bytes(
                pd.DataFrame([{"code": "000001", "bar_end_ns": 34_800_000_000_000, "fut_avail_ns": 34_800_000_000_000, **{c: 1.25 for c in W4_MINUTE_COLS}}])
            ),
            f"{S3_W4_TRACK2}/minute_features_w4_xshe/2024-06-27.parquet": _parquet_bytes(
                pd.DataFrame([{"code": "000001", "bar_end_ns": 34_800_000_000_000, "fut_avail_ns": 34_800_000_000_000, **{c: 1.75 for c in W4_MINUTE_COLS}}])
            ),
        }

        class _FakeS3:
            bucket = "wenjie"
            max_bytes = 256 * 1024 * 1024
            def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
                return store.get(key)

        too_small_manifest = {
            "markets": {
                "XSHE": {
                    "w4_p12_dedup": {
                        "kept_features": [*base_feats, *W4_DAILY_COLS, *W4_MINUTE_COLS],
                        "dropped_clones": [],
                    }
                }
            },
        }
        with pytest.raises(ValueError, match="预留列宽"):
            attach_wave4_track2_features_to_panel(
                bundle, s3=_FakeS3(), catalog=DevSealedCatalog(max_date="2024-06-28"),  # type: ignore[arg-type]
                max_date="2024-06-28", merged_feature_manifest=too_small_manifest,
                attach_barra17=False, attach_sse340=False, prefetch_workers=1,
                x_shm_spec=shm_spec,
            )

        # W3 SplitRegimeSynthPipeline 在超配 SHM 下仅读取前 n_feat_x 列（workers=1 与 2）
        rng = np.random.default_rng(7)
        w3_dates = ("2024-06-17", "2024-06-18", "2024-06-19", "2024-06-20", "2024-06-21", "2024-06-24")
        n_w = len(w3_dates) * 20
        d_w = np.repeat(np.arange(len(w3_dates), dtype=np.int32), 20)
        d_strs = [w3_dates[int(di)] for di in d_w]
        X_over = np.full((n_w, 5), np.nan, dtype=np.float32)
        X_over[:, :2] = rng.normal(size=(n_w, 2)).astype(np.float32)
        pool_w3 = _SharedArrayPool()
        try:
            spec_w3 = pool_w3.put("X", X_over)
            y_w = rng.normal(size=n_w).astype(np.float64)
            p1 = SplitRegimeSynthPipeline(
                workers=1, threads_per_worker=1, phase1_warmup_only=True, purge_days=1,
                seed=42, num_boost_round=10, ensemble_specs=((0, 7, 3),),
            )
            p2 = SplitRegimeSynthPipeline(
                workers=2, threads_per_worker=1, phase1_warmup_only=True, purge_days=1,
                seed=42, num_boost_round=10, ensemble_specs=((0, 7, 3),),
            )
            kw_w3: dict[str, Any] = {
                "X": np.empty((0, 2), dtype=np.float32),
                "y_resid_bp": y_w,
                "feature_names": ("snap_spread_bp", "snap_l10_imb"),
                "dates": d_strs,
                "day_idx": d_w,
                "maturity_day_idx": d_w,
                "trigger_kind": np.zeros(n_w, dtype=np.int8),
                "confirmed_wakeup_mask": np.zeros(n_w, dtype=bool),
                "fold_first_day_indices": (4,),
                "x_shm_spec": spec_w3,
            }
            r1 = p1.fit_predict_expanding_folds(**kw_w3)
            r2 = p2.fit_predict_expanding_folds(**kw_w3)
            np.testing.assert_allclose(r1["resid_edge_buy_bp"], r2["resid_edge_buy_bp"], atol=1e-9, equal_nan=True)
        finally:
            pool_w3.close_and_unlink_all()

        # 正常原地挂载 + 剔除 clone 压缩（alloc_cols=2-1+10=11 <= 11）
        ok_manifest = {
            "markets": {
                "XSHE": {
                    "w4_p12_dedup": {
                        "kept_features": ["snap_spread_bp", *W4_DAILY_COLS, *W4_MINUTE_COLS],
                        "dropped_clones": [{"dropped": "dup_base_col", "kept": "snap_spread_bp", "abs_corr": 0.999}],
                    }
                }
            }
        }
        aud = attach_wave4_track2_features_to_panel(
            bundle, s3=_FakeS3(), catalog=DevSealedCatalog(max_date="2024-06-28"),  # type: ignore[arg-type]
            max_date="2024-06-28", merged_feature_manifest=ok_manifest,
            attach_barra17=False, attach_sse340=False, prefetch_workers=1,
            x_shm_spec=shm_spec,
        )
        assert aud["x_in_place_shm"] is True
        assert aud["x_shm_alloc_cols"] == alloc_cols
        assert aud["x_shm_used_cols"] == 11
        assert "dup_base_col" not in bundle.feature_names
        assert bundle.X.shape == (0, 11)
        j_d = bundle.feature_names.index(W4_DAILY_COLS[0])
        sh = _open_shm_readonly(shm_spec[0])
        try:
            shm_v = np.ndarray(shm_spec[1], dtype=np.float32, buffer=sh.buf)
            assert float(shm_v[0, j_d]) == pytest.approx(2.5)
            del shm_v
        finally:
            sh.close()
    finally:
        shm_pool.close_and_unlink_all()


def test_o1_zero_copy_index_only_fold_worker_and_projection_floor(tmp_path: Path) -> None:
    from research.t0_wave4_joint_oof.orchestrator import (
        MIN_STEP4B_WATCH_MAX_HOURS,
        _run_market_wave4_engine,
        compute_step4b_full_pipeline_projection,
    )
    from scripts import run_t0_wave4_joint_oof as cli_mod

    assert MIN_STEP4B_WATCH_MAX_HOURS == 9.0
    proj = compute_step4b_full_pipeline_projection(
        nl_proj={
            "projected_load_seconds": 600.0,
            "projected_fit_seconds": 3600.0,
            "projected_ledger_seconds": 120.0,
        },
        gate_ensemble_size=1,
        full_ensemble_size=3,
        gate_max_core_rows=80_000,
        full_max_core_rows=300_000,
    )
    assert proj["recommended_watch_max_hours"] >= 9.0
    assert proj["recommended_watch_max_hours"] >= 2.0 * proj["projected_total_step4b_hours"] - 0.1

    # verify-guard CLI 默认 resident_linear 并透传两点外推参数
    g_p = tmp_path / "guard.json"
    g_p.write_text(
        json.dumps({
            "resource_usage": {
                "cpu_usage_seconds": 200.0,
                "cpu_system_seconds": 10.0,
                "wall_seconds": 25.0,
                "memory_peak_bytes": int(14 * 1024 ** 3),
                "swap_peak_bytes": 0,
            },
            "scope": {"events_delta": {"max": 0, "oom": 0, "oom_kill": 0, "oom_group_kill": 0}},
            "exit_code": 0,
        }),
        encoding="utf-8",
    )
    out_g = tmp_path / "vg.json"
    rc = cli_mod.main([
        "verify-guard",
        "--guard-json", str(g_p),
        "--gate-memory-units", "117",
        "--full-memory-units", "425",
        "--second-gate-memory-bytes", str(int(10 * 1024 ** 3)),
        "--second-gate-memory-units", "60",
        "--out-json", str(out_g),
    ])
    assert rc == 0
    vg = json.loads(out_g.read_text(encoding="utf-8"))
    assert vg["metrics"]["memory_scaling"] == "resident_linear"
    assert vg["passed"] is True
    assert vg["metrics"]["projected_peak_memory_gib"] < 85.0

    # 零拷贝 index-only 多进程折任务（workers=2）
    dates = tuple(f"2024-06-{d:02d}" for d in range(3, 15))
    bundle = _make_synthetic_bundle(
        market="XSHE", dates=dates, codes=("000001", "000002"), board_ids=(2, 3),
        decision_ns_list=(34_800_000_000_000, 36_000_000_000_000),
    )
    res = _run_market_wave4_engine(
        mkt="XSHE",
        bundle=bundle,
        fold_starts=(dates[8],),
        eval_dates_set=set(dates[8:]),
        stage="unit-test-zc",
        r7_mb={},
        pit_members=None,
        book_model=None,
        workers=2,
        threads_per_worker=1,
        ckpt_dir=tmp_path / "ckpt_zc",
        ensemble_specs=((0, 5, 3),),
        stopping_cfg=StoppingAndReplacementConfig(),
        phi_val=0.70,
        max_core_rows=100,
        max_val_rows=100,
    )
    assert res["zero_copy_index_only_tasks"] is True
    assert len(res["fold_audits"]) >= 1


def test_o2_o6_q_star_entry_exit_alignment_concavity_and_matched_ruler() -> None:
    from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel
    from research.t0_wave4_joint_oof.orchestrator import (
        _apply_w4_matched_entry_exit_ruler_to_wave3_signals,
        _build_signals_from_predictions,
        _causal_sweep_exit_px,
        _compute_xshe_q_sweep_scale,
    )

    curve = (np.array([0.0, 30_000.0, 100_000.0, 300_000.0]), np.array([1.0, 3.0, 6.0, 16.0]))
    assert _compute_xshe_q_sweep_scale(curve, 300_000.0, 1.0) == pytest.approx(2.0)  # clipped at 2.0
    assert _compute_xshe_q_sweep_scale(curve, 30_000.0, 1.0) == pytest.approx(0.4)
    flat_curve = (np.array([0.0, 100_000.0]), np.array([1.0, 1.0]))
    assert _compute_xshe_q_sweep_scale(flat_curve, 50_000.0, 1.0) == pytest.approx(0.5)

    # O6: _build_signals_from_predictions 填充含 q* 冲击的 cost_est_bp / cost_ucb_bp 且 ex_px 扣除平仓冲击
    dates = ("2024-06-24", "2024-06-25")
    b_sz = _make_synthetic_bundle(market="XSHE", dates=dates, codes=("000001",), board_ids=(2,), decision_ns_list=(35_400_000_000_000,))
    b_sh = _make_synthetic_bundle(market="XSHG", dates=dates, codes=("600000",), board_ids=(0,), decision_ns_list=(35_400_000_000_000,))

    # 提前停时 _causal_sweep_exit_px 随 q* 增大更保守
    p_small = _causal_sweep_exit_px(
        market="XSHE", side="buy", board="00", bundle=b_sz, row_idx=0,
        ld_px=9.0, lu_px=11.0, r7_by_market_board={},
        q_notional_rmb=30_000.0, phi_val=1.0, exit_book_curve=curve,
    )
    p_large = _causal_sweep_exit_px(
        market="XSHE", side="buy", board="00", bundle=b_sz, row_idx=0,
        ld_px=9.0, lu_px=11.0, r7_by_market_board={},
        q_notional_rmb=300_000.0, phi_val=1.0, exit_book_curve=curve,
    )
    assert p_small is not None and p_large is not None and p_large < p_small
    lim_up = {d: {"000001": 11.0, "600000": 11.0} for d in dates}
    lim_dn = {d: {"000001": 9.0, "600000": 9.0} for d in dates}
    book_doc = json.loads((RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json").read_text(encoding="utf-8")) if (RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json").is_file() else {}
    bm = BookSliceImpactModel(book_doc) if book_doc else None
    sigs_sz, _ = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=b_sz, pred_entry_lcb_by_h={"60m": np.array([25.0])},
        pred_haz_by_h={"60m": np.array([0.01])}, r7_by_market_board={},
        lim_up=lim_up, lim_dn=lim_dn, phi_val=0.70, book_model=bm,
    )
    assert len(sigs_sz) == 1
    assert sigs_sz[0].cost_ucb_bp >= sigs_sz[0].cost_est_bp > 0.0
    # 平仓价 <= 原始 bid1（扣除了 exit impact UCB 且不含 FEE_BP）
    assert sigs_sz[0].exit_exec_px <= float(b_sz.exit_data_by_horizon["60m"]["bid1"][0]) + 1e-12

    sigs_sh, _ = _build_signals_from_predictions(
        market="XSHG", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=b_sh, pred_entry_lcb_by_h={"60m": np.array([25.0])},
        pred_haz_by_h={"60m": np.array([0.01])}, r7_by_market_board={"XSHG.60": {"adverse_bin_taker_cost_bp": 11.0, "mean_maker_half_spread_bp": 6.0}},
        lim_up=lim_up, lim_dn=lim_dn, phi_val=0.70, book_model=bm,
    )
    assert len(sigs_sh) == 1
    matched_sh = _apply_w4_matched_entry_exit_ruler_to_wave3_signals(
        sigs_sh, bundle=b_sh, daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
        r7_mb={"XSHG.60": {"adverse_bin_taker_cost_bp": 11.0, "mean_maker_half_spread_bp": 6.0}},
        book_model=bm, phi_val=0.70, target_ticket_rmb=30_000.0,
    )
    assert len(matched_sh) == 1
    assert matched_sh[0].exit_exec_px <= float(b_sh.exit_data_by_horizon["60m"]["bid1"][0]) + 1e-12

    # O6: 换仓主动扫单价 sw_px 不再重复扣 0.5 * FEE_BP
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_eval_fixture.execution import FEE_BP

    led_src = (Path(__file__).resolve().parents[2] / "t0_relay_ledger" / "dynamic_t1_ledger.py").read_text(encoding="utf-8")
    assert "sig_a.is_exit_f5_locked" not in led_src
    assert "calibrated_maker_cap_rmb=0.0" in led_src
    assert "evaluate_q_execution_and_objective" in led_src
    assert FEE_BP > 0.0
    _ = CandidateSignal


def test_o3_start_lock_atomic_commit_and_w3_warmup_parity_helper(tmp_path: Path) -> None:
    from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel
    from research.t0_wave4_joint_oof.orchestrator import _compare_w3_warmup_curves

    # _compare_w3_warmup_curves 正反例
    ref = {
        "slices": ["CSI300"],
        "curve_a_futures_substitution": {"CSI300": {"points": [{"f_fut": 0.0, "pure_t0_net_bp": -1.0, "filled_entries": 10, "max_conservation_err_rmb": 1e-8}]}},
        "curve_b_margin_intraday_credit": {"CSI300": {"points": [{"intraday_margin_credit_rmb": 0.0, "pure_t0_net_bp": -1.0, "net_after_interest_bp": -1.0, "filled_entries": 10, "max_conservation_err_rmb": 1e-8}]}},
        "locked_oof_knees_by_slice": {"CSI300": {"f_fut_star": 0.0, "credit_star_rmb": 0.0, "spot_ratio_star": 1.0}},
    }
    assert _compare_w3_warmup_curves(ref, ref)["passed"] is True
    bad = json.loads(json.dumps(ref))
    bad["curve_a_futures_substitution"]["CSI300"]["points"][0]["pure_t0_net_bp"] = -1.0005
    assert _compare_w3_warmup_curves(bad, ref)["passed"] is False
    bad_k = json.loads(json.dumps(ref))
    bad_k["locked_oof_knees_by_slice"]["CSI300"]["f_fut_star"] = 0.2
    assert _compare_w3_warmup_curves(bad_k, ref)["passed"] is False

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")
    s_in = tmp_path / "in"
    s_out = tmp_path / "out"
    s_in.mkdir()
    s_out.mkdir()
    for src in (
        RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
        RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
        RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
    ):
        (s_in / src.name).write_bytes(src.read_bytes())
    oof_d = ("2024-07-01", "2024-07-02", "2024-09-24", "2024-10-16", "2025-01-02", "2025-02-03", "2025-04-01")
    all_d = ("2024-06-27", "2024-06-28", *oof_d)
    (s_in / "wave3_joint_oof_308d_summary.json").write_text(json.dumps({"primary_selection_horizon": "60m", "n_oof_days": len(oof_d), "arms": {}}), encoding="utf-8")
    (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(json.dumps({"passed": True, "oof_days_touched": 0}), encoding="utf-8")
    (s_out / "real_warmup117d_w4_capital_curves.json").write_text(
        json.dumps({"passed": True, "oof_days_touched": 0, "n_days": 117, "locked_oof_knees_by_slice": {"CSI300": {"f_fut_star": 0.2, "credit_star_rmb": 15e6, "curve_b_spot_ratio": 0.95}}}),
        encoding="utf-8",
    )
    b_sz = _make_synthetic_bundle(market="XSHE", dates=all_d, codes=("000001",), board_ids=(2,))
    b_sh = _make_synthetic_bundle(market="XSHG", dates=all_d, codes=("600000",), board_ids=(0,))
    pit_m = {"csi300_by_snap": {"2024-06-27": {"000001", "600000"}}, "csi500_by_snap": {"2024-06-27": set()}, "csi1000_by_snap": {"2024-06-27": set()}, "csi2000_by_snap": {"2024-06-27": set()}, "csi2000_weights_by_ym": {}}
    fb = {"daily_futures_marks": {d: {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0} for d in all_d}, "intraday_futures_marks": {}, "intraday_1m_series": {}}

    def _mk_r(**kw: Any) -> dict[str, Any]:
        pk = kw["ckpt_dir"] / f"c_{kw['mkt'].lower()}.pkl"
        pk.write_bytes(pickle.dumps({"ok": True}))
        return {"fit_seconds": 0.01, "train_rows": 1, "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}], "pkl_paths": [pk], "dataset_reused_total": 0, "signals": [], "marginal_cap_samples": [], "stop_and_q_telemetry": {}, "km_audit": {}}

    deps = {
        "all_dates": all_d, "oof_dates": oof_d, "pit_members": pit_m, "fut_bundle": fb,
        "market_bundles": {"XSHE": b_sz, "XSHG": b_sh},
        "book_slice_model": BookSliceImpactModel(json.loads((s_in / "book.json").read_text(encoding="utf-8"))),
        "cost_adapter": object(),
        "w3_signal_gen_fn": lambda **kw: ([], {}),
        "w4_market_runner_fn": _mk_r,
        "attach_fn": lambda bundle, **kw: {"attached_count": 0},
        "slices": ("CSI300",), "expected_w3_oof_days": len(oof_d), "enforce_w3_parity": False,
        "fail_before_atomic_commit": True,
    }
    with pytest.raises(RuntimeError, match="injected crash"):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=s_in, out_dir=s_out, workers=1, threads_per_worker=1, git_revision="rev_a", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=deps)
    # 崩溃在原子转正之前：零台账落盘、零 .tmp 残留、启动锁仍为 finalized=False
    assert not (s_out / "trial_ledger_xshe_wave4.json").exists()
    assert not (s_out / "trial_ledger_xshg_wave4.json").exists()
    assert not (s_out / "wave4_joint_oof_308d_summary.json").exists()
    assert list(s_out.glob("*.tmp")) == []
    assert json.loads((s_out / "step4b_exam_started_lock.json").read_text(encoding="utf-8"))["finalized"] is False

    # 异 git_revision 严拒续跑
    with pytest.raises(RuntimeError, match="git_revision"):
        execute_wave4_stage(stage="step4-b-joint-oof", inputs_dir=s_in, out_dir=s_out, workers=1, threads_per_worker=1, git_revision="rev_b", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=deps)


def test_o4_intraday_futures_limit_causal_blocking() -> None:
    ld = DynamicT1RelayLedger(
        current_date="2024-06-25",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=INITIAL_EQUITY_RMB,
        initial_settled_shares={},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"},
    )
    lim_st = {"IF": {"limit_up_locked": True, "limit_down_locked": False, "first_limit_up_ns": 36_000_000_000_000, "first_limit_down_ns": None}}
    # 盘中 09:40 (< 10:00 首次触板时刻) 不应阻断买平空头 (delta > 0)
    assert ld._is_futures_trade_blocked("IF", 1.0, lim_st, now_clock_ns=34_800_000_000_000) is False
    # 盘中 10:00 及以后应阻断买平空头
    assert ld._is_futures_trade_blocked("IF", 1.0, lim_st, now_clock_ns=36_000_000_000_000) is True
    assert ld._is_futures_trade_blocked("IF", 1.0, lim_st, now_clock_ns=37_000_000_000_000) is True
    # 卖出平多 (delta < 0) 不受涨停阻断
    assert ld._is_futures_trade_blocked("IF", -1.0, lim_st, now_clock_ns=37_000_000_000_000) is False


def test_o5_mature_f5_locked_label_replacement_and_immature_invariance() -> None:
    n = 2
    kw: dict[str, Any] = {
        "market": "XSHE",
        "side": "buy",
        "pre_bid1": np.array([10.0, 10.0]),
        "pre_ask1": np.array([10.0, 10.0]),
        "entry_next_bid1": np.array([10.0, 10.0]),
        "entry_next_ask1": np.array([10.02, 10.02]),  # +20 bp entry slippage
        "entry_buy_sweep_extra_bp": np.array([0.0, 0.0]),
        "entry_sell_sweep_extra_bp": np.array([0.0, 0.0]),
        "entry_1m_vwap": np.array([0.0, 0.0]),
        "spread_bp": np.array([0.0, 0.0]),
        "limit_down_px": np.array([8.0, 8.0]),
        "limit_up_px": np.array([12.0, 12.0]),
        "exit_by_horizon": {"60m": {"bid1": np.array([9.0, 9.0]), "ask1": np.array([9.0, 9.0]), "locked": np.array([True, True])}},
        "horizon_source_types": {h: ("r_clock_l10" if h == "60m" else "unavailable") for h in WAVE4_HORIZONS},
        "day_idx": np.array([0, 2]),
        "f5_settle_day_idx": np.array([1, 4]),  # row 0 mature (< 4-1=3), row 1 immature (>= 3)
        "is_f5_locked": np.array([True, True]),
        "cutoff_limit_ret_bp": np.array([-1000.0, -1000.0]),
        "markets": np.array(["XSHE", "XSHE"], dtype=object),
        "boards": np.array(["00", "00"], dtype=object),
        "boundary_day_idx": 4,
        "purge_days": 1,
        "r7_by_market_board": {},
        "fee_bp": 5.0,
    }
    r_a = build_dual_anchor_horizon_targets(**kw, realized_f5_ret_bp=np.array([-1500.0, -1500.0]))
    r_b = build_dual_anchor_horizon_targets(**kw, realized_f5_ret_bp=np.array([-1500.0, -9000.0]))
    # row 0 mature -> replaced with real reopening return (-1500 bp cont; entry_px-reanchored without fee_bp pre-deduction)
    assert float(r_a["cont_mid_targets"]["60m"][0]) == pytest.approx(-1500.0, abs=1e-6)
    expected_entry_0 = ((10.0 * (1.0 - 0.15)) / 10.02 - 1.0) * 1e4
    assert float(r_a["entry_targets"]["60m"][0]) == pytest.approx(expected_entry_0, abs=1e-6)
    assert r_a["entry_label_fee_pre_deducted"] is False
    assert r_a["entry_label_100k_sweep_pre_deducted"] is False
    # row 1 immature -> strictly KM-censored (cutoff -1000 bp minus mature KM tail prior 250 bp = -1250 bp) and invariant to poisoning
    assert float(r_a["cont_mid_targets"]["60m"][1]) == pytest.approx(-1250.0, abs=1e-6)
    assert float(r_b["cont_mid_targets"]["60m"][1]) == pytest.approx(float(r_a["cont_mid_targets"]["60m"][1]), abs=1e-9)


def test_o7_sidak_dual_ruler_conjunction_and_standalone_non_degradation() -> None:
    from research.t0_eval_fixture.eval_kernel import paired_daily_hac
    from research.t0_wave4_joint_oof.contracts import (
        SECONDARY_ALL28_SIDAK_Z,
        evaluate_correlated_arm_mbb_max_t,
    )

    dates = [f"2024-07-{d:02d}" for d in range(1, 21)]
    rng = np.random.default_rng(1)
    raw = rng.normal(0.0, 1.0, 20)
    raw = (raw - raw.mean()) / raw.std()
    zeros = [0.0] * 20
    hac_base = paired_daily_hac(dates, zeros, raw.tolist(), lag=5)
    se_unit = float(hac_base["se_bp"])

    # 1) 干净底座首轮同尺 t ≈ 2.22（> 1.96、不过原 2.4977/3.1268 Šidák）-> auto_advance_wave5 且不熔断
    w4_t222 = (2.22 * se_unit + raw).tolist()
    g_auto = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": w4_t222},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": zeros},
        standalone_w4_daily_mean_bp_by_market={"XSHE": 0.1, "XSHG": 0.1},
        standalone_w3_daily_mean_bp_by_market={"XSHE": 0.0, "XSHG": 0.0},
    )
    arm_auto = g_auto["arms"]["CSI1800__ARCH1_PURE_SPOT_BASE"]["delta_vs_wave3_paired_hac"]
    assert g_auto["schema"] == "t0fp.wave4.gate_g2_first_principles_triage.v3"
    assert g_auto["clean_base_consecutive_nonpositive_entering"] == 0
    assert g_auto["sidak_abolished_as_rd_kill_switch"] is True
    assert g_auto["dual_ruler_conjunction_enforced"] is False
    assert arm_auto["ci95_low_gt_zero"] is True
    assert arm_auto["sidak_ci95_low_gt_zero"] is False
    assert g_auto["gate_g2_decision"] == "auto_advance_wave5"
    assert g_auto["auto_advance_wave5"] is True
    assert g_auto["stagnation_circuit_breaker"] is False
    assert g_auto["hard_stop_before_wave5"] is False

    # 2) 同尺点估计为正但 0 < t <= 1.96 -> human_review_pause（暂停非死刑，含 4 项物理拆账）
    w4_t120 = (1.20 * se_unit + raw).tolist()
    g_pause = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": w4_t120},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": zeros},
        physical_metrics={"pre_fee_gross_bp_per_trade": 9.5, "f5_locked_events": 2, "filled_entries": 50},
    )
    assert g_pause["gate_g2_decision"] == "human_review_pause"
    assert g_pause["human_review_pause"] is True
    assert g_pause["hard_stop_before_wave5"] is True
    assert g_pause["stagnation_circuit_breaker"] is False
    triage = g_pause["physical_bottleneck_triage"]
    for req_sub in (
        "gross_vs_rigid_fee_and_slippage",
        "f5_limit_lock_tail_loss_share",
        "inventory_and_cash_reject_rate",
        "portfolio_turnover_and_capacity_gap",
    ):
        assert req_sub in triage

    # 3) 旧乐观尺未胜出但同尺显著胜出 -> 不因已废除双尺合取误拦
    g_no_dual = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": w4_t222},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": zeros},
        original_ruler_wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": [6.0] * 20},
        standalone_w4_daily_mean_bp_by_market={"XSHE": 0.1, "XSHG": 0.1},
        standalone_w3_daily_mean_bp_by_market={"XSHE": 0.0, "XSHG": 0.0},
    )
    assert g_no_dual["gate_g2_decision"] == "auto_advance_wave5"
    assert g_no_dual["stagnation_circuit_breaker"] is False
    assert g_no_dual["arms"]["CSI1800__ARCH1_PURE_SPOT_BASE"]["delta_vs_wave3_paired_hac"]["original_ruler_nominal_gt_zero"] is False

    # 4) 仅同族干净底座连续 2 波无正向增量、或毛利 < 6.8bp 且机制无改善才真熔断；机制有改善仍暂停复核
    g_streak2 = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": (-0.2 * se_unit + raw).tolist()},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": zeros},
        same_family_clean_base_streak_entering=1,
    )
    assert g_streak2["same_family_clean_base_streak_after"] == 2
    assert g_streak2["gate_g2_decision"] == "branch_circuit_break"
    assert g_streak2["stagnation_circuit_breaker"] is True

    g_gross_bad = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": w4_t120},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": zeros},
        physical_metrics={"pre_fee_gross_bp_per_trade": 5.2, "core_physical_mechanism_improved": False},
    )
    assert g_gross_bad["gate_g2_decision"] == "branch_circuit_break"
    assert g_gross_bad["stagnation_circuit_breaker"] is True

    g_gross_mech_ok = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": w4_t120},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": zeros},
        physical_metrics={"pre_fee_gross_bp_per_trade": 5.2, "core_physical_mechanism_improved": True},
    )
    assert g_gross_mech_ok["gate_g2_decision"] == "human_review_pause"
    assert g_gross_mech_ok["stagnation_circuit_breaker"] is False

    # 5) MBB max-t 在 28 臂高相关矩阵上可复现且临界值显著低于独立 Šidák 3.1268，且达标 >=4.1bp/d 时启用
    from datetime import date as _d, timedelta as _td

    mbb_dates: list[str] = []
    cur_d = _d(2024, 7, 1)
    while len(mbb_dates) < 120:
        if cur_d.weekday() < 5:
            mbb_dates.append(cur_d.isoformat())
        cur_d += _td(days=1)
    rng_m = np.random.default_rng(20261224)
    common_f = rng_m.normal(0.0, 1.0, 120)
    corr_arms = {
        f"ARM_{i:02d}__ARCH1_PURE_SPOT_BASE": (common_f + 0.10 * rng_m.normal(0.0, 1.0, 120)).tolist()
        for i in range(28)
    }
    mbb_1 = evaluate_correlated_arm_mbb_max_t(
        dates=mbb_dates, delta_daily_bp_by_arm=corr_arms, block_length_days=5, n_resamples=1000, seed=42,
    )
    mbb_2 = evaluate_correlated_arm_mbb_max_t(
        dates=mbb_dates, delta_daily_bp_by_arm=corr_arms, block_length_days=5, n_resamples=1000, seed=42,
    )
    assert mbb_1 == mbb_2
    assert mbb_1["critical_t_two_sided"] < SECONDARY_ALL28_SIDAK_Z - 0.30

    g_target = evaluate_w4_p13_stagnation_gate(
        dates=mbb_dates,
        wave4_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": (5.0 + common_f * 0.5).tolist()},
        wave3_pure_t0_daily_bp_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": [0.0] * 120},
        regime_breakdown_by_arm={"CSI1800__ARCH1_PURE_SPOT_BASE": {"r1": {"max_dd_pure_t0_bp": 50.0}}},
        mbb_n_resamples=1000,
    )
    assert g_target["gate_g2_decision"] == "target_achieved_stop"
    assert g_target["target_achieved_stop"] is True
    assert g_target["hard_stop_before_wave5"] is True
    assert g_target["stagnation_circuit_breaker"] is False
    assert g_target["mbb_max_t_audit"]["applied"] is True
    assert g_target["mbb_max_t_audit"]["passed"] is True


def test_streaming_chunked_test_prediction_matches_dense_path() -> None:
    rng = np.random.default_rng(20261224)
    n_tot = 220
    fnames = ("l2_pre60s_imb", "snap_spread_bp", "snap_l10_imb", "w4_s1_price_vol_elasticity_5m")
    X_full = rng.normal(size=(n_tot, len(fnames))).astype(np.float32)
    X_full[::17, 1] = np.nan
    idx_core = np.arange(0, 120, dtype=np.int64)
    idx_val = np.arange(120, 175, dtype=np.int64)
    idx_test = np.array([175, 176, 178, 180, 185, 186, 187, 190, 195, 200, 205, 210, 215, 218, 219], dtype=np.int64)

    y_core = 8.0 * X_full[idx_core, 1] - 5.0 * X_full[idx_core, 2] + 3.0 * X_full[idx_core, 3] + rng.normal(0.0, 2.0, len(idx_core))
    y_core = np.nan_to_num(y_core, nan=0.0)
    y_val = 8.0 * X_full[idx_val, 1] - 5.0 * X_full[idx_val, 2] + 3.0 * X_full[idx_val, 3] + rng.normal(0.0, 2.0, len(idx_val))
    y_val = np.nan_to_num(y_val, nan=0.0)
    haz_c = (X_full[idx_core, 2] > 0.2).astype(np.float64)
    haz_v = (X_full[idx_val, 2] > 0.2).astype(np.float64)

    def _mk_targets(yc: np.ndarray, hc: np.ndarray) -> dict[str, Any]:
        return {
            "available_horizon_mask": {"15m": True, "60m": True},
            "entry_targets": {"15m": yc, "60m": yc * 1.1},
            "cont_mid_targets": {"15m": yc * 0.9, "60m": yc},
            "hazard_targets": {"15m": hc, "60m": hc},
            "cost_weights": np.ones(len(yc), dtype=np.float64),
        }

    tc = _mk_targets(y_core, haz_c)
    tv = _mk_targets(y_val, haz_v)
    val_dates = [f"2024-06-{(i // 10) + 10:02d}" for i in range(len(idx_val))]

    for reg_name in ("grid18", "confirmed_wakeup"):
        common_kw: dict[str, Any] = {
            "market": "XSHE",
            "regime": reg_name,
            "side": "buy",
            "feature_names": fnames,
            "X_core": X_full[idx_core],
            "X_val": X_full[idx_val],
            "targets_core": tc,
            "targets_val": tv,
            "val_dates": val_dates,
            "threads_per_worker": 1,
            "num_boost_round": 12,
            "early_stopping_rounds": 5,
            "ensemble_specs": ((0, 7, 3), (101, 7, 3)),
            "min_bin_obs": 15,
        }
        dense_out = fit_predict_wave4_asymmetric_fold(**common_kw, X_test=X_full[idx_test])
        stream_out = fit_predict_wave4_asymmetric_fold(
            **common_kw,
            X_test=np.empty((0, len(fnames)), dtype=np.float32),
            X_test_src=X_full,
            idx_test=idx_test,
            test_chunk_rows=7,
        )
        assert stream_out["fold_audit"]["admitted_count"] == dense_out["fold_audit"]["admitted_count"]
        for key in ("pred_entry_lcb_test", "pred_cont_mid_lcb_test", "pred_hazard_test"):
            assert set(stream_out[key].keys()) == set(dense_out[key].keys())
            for h_k in dense_out[key]:
                np.testing.assert_allclose(
                    stream_out[key][h_k],
                    dense_out[key][h_k],
                    atol=1e-12,
                    rtol=1e-12,
                    equal_nan=True,
                )


def test_attach_wave4_track2_features_single_shm_view_no_buffer_error() -> None:
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_synth.split_regime_lgbm import _SharedArrayPool
    from research.t0_wave4_joint_oof.feature_mount import (
        S3_W4_TRACK2,
        W4_DAILY_COLS,
        W4_MINUTE_COLS,
        attach_wave4_track2_features_to_panel,
    )

    dates = ("2024-06-26", "2024-06-27")
    base_feats = ("snap_spread_bp", "snap_l10_imb")
    bundle = _make_synthetic_bundle(
        market="XSHE",
        dates=dates,
        codes=("000001",),
        feature_names=base_feats,
        decision_ns_list=(34_800_000_000_000,),
    )
    n_rows = int(bundle.X.shape[0])
    alloc_cols = len(base_feats) + len(W4_DAILY_COLS) + len(W4_MINUTE_COLS)
    shm_pool = _SharedArrayPool()
    try:
        shm_x, spec_x = shm_pool.allocate_empty("X", (n_rows, alloc_cols), np.float32)
        shm_obj = shm_pool.get_shm("X")
        assert shm_obj is shm_x
        x_view = np.ndarray(spec_x[1], dtype=np.dtype(spec_x[2]), buffer=shm_obj.buf)
        x_view[:, : len(base_feats)] = bundle.X
        x_view[:, len(base_feats) :] = np.nan
        bundle.X = np.empty((0, len(base_feats)), dtype=np.float32)

        store = {
            f"{S3_W4_TRACK2}/daily_priors_w4_xshe.parquet": _parquet_bytes(
                pd.DataFrame([{"date": d, "code": "000001", **{c: 3.25 for c in W4_DAILY_COLS}} for d in dates])
            ),
            f"{S3_W4_TRACK2}/minute_features_w4_xshe/2024-06-26.parquet": _parquet_bytes(
                pd.DataFrame([{"code": "000001", "bar_end_ns": 34_800_000_000_000, "fut_avail_ns": 34_800_000_000_000, **{c: 1.5 for c in W4_MINUTE_COLS}}])
            ),
            f"{S3_W4_TRACK2}/minute_features_w4_xshe/2024-06-27.parquet": _parquet_bytes(
                pd.DataFrame([{"code": "000001", "bar_end_ns": 34_800_000_000_000, "fut_avail_ns": 34_800_000_000_000, **{c: 2.0 for c in W4_MINUTE_COLS}}])
            ),
        }

        class _FakeS3:
            bucket = "wenjie"
            max_bytes = 256 * 1024 * 1024

            def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
                return store.get(key)

        manifest = {
            "markets": {
                "XSHE": {
                    "w4_p12_dedup": {
                        "kept_features": [*base_feats, *W4_DAILY_COLS, *W4_MINUTE_COLS],
                        "dropped_clones": [],
                    }
                }
            }
        }
        try:
            aud = attach_wave4_track2_features_to_panel(
                bundle,
                s3=_FakeS3(),  # type: ignore[arg-type]
                catalog=DevSealedCatalog(max_date="2024-06-28"),
                max_date="2024-06-28",
                merged_feature_manifest=manifest,
                attach_barra17=False,
                attach_sse340=False,
                prefetch_workers=1,
                x_shm_spec=spec_x,
                x_shm_view=x_view,
            )
            assert aud["x_in_place_shm"] is True
            assert aud["x_shm_used_cols"] == alloc_cols
            j_d = bundle.feature_names.index(W4_DAILY_COLS[0])
            j_m = bundle.feature_names.index(W4_MINUTE_COLS[0])
            assert float(x_view[0, j_d]) == pytest.approx(3.25)
            assert float(x_view[0, j_m]) == pytest.approx(1.5)
        finally:
            del x_view
    finally:
        shm_pool.close_and_unlink_all()
        assert shm_pool.get_shm("X") is None


def test_wave3_frozen_loco_constants_and_step4b_passthrough(tmp_path: Path) -> None:
    from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel
    from research.t0_wave4_joint_oof.orchestrator import (
        WAVE3_FROZEN_LOCO_MAX_CORE_ROWS,
        WAVE3_FROZEN_LOCO_MAX_VAL_ROWS,
    )

    assert WAVE3_FROZEN_LOCO_MAX_CORE_ROWS == 150_000
    assert WAVE3_FROZEN_LOCO_MAX_VAL_ROWS == 75_000

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")
    s_in = tmp_path / "in"
    s_out = tmp_path / "out"
    s_in.mkdir()
    s_out.mkdir()
    for src in (
        RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
        RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
        RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
    ):
        (s_in / src.name).write_bytes(src.read_bytes())
    oof_d = ("2024-07-01", "2024-07-02", "2024-09-24", "2024-10-16", "2025-01-02", "2025-02-03", "2025-04-01")
    all_d = ("2024-06-27", "2024-06-28", *oof_d)
    (s_in / "wave3_joint_oof_308d_summary.json").write_text(
        json.dumps({"primary_selection_horizon": "60m", "n_oof_days": len(oof_d), "arms": {}}),
        encoding="utf-8",
    )
    (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(
        json.dumps({"passed": True, "oof_days_touched": 0}), encoding="utf-8"
    )
    (s_out / "real_warmup117d_w4_capital_curves.json").write_text(
        json.dumps({
            "passed": True,
            "oof_days_touched": 0,
            "n_days": 117,
            "locked_oof_knees_by_slice": {"CSI300": {"f_fut_star": 0.2, "credit_star_rmb": 15e6, "curve_b_spot_ratio": 0.95}},
        }),
        encoding="utf-8",
    )
    b_sz = _make_synthetic_bundle(market="XSHE", dates=all_d, codes=("000001",), board_ids=(2,))
    b_sh = _make_synthetic_bundle(market="XSHG", dates=all_d, codes=("600000",), board_ids=(0,))
    pit_m = {
        "csi300_by_snap": {"2024-06-27": {"000001", "600000"}},
        "csi500_by_snap": {"2024-06-27": set()},
        "csi1000_by_snap": {"2024-06-27": set()},
        "csi2000_by_snap": {"2024-06-27": set()},
        "csi2000_weights_by_ym": {},
    }
    fb = {
        "daily_futures_marks": {d: {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0} for d in all_d},
        "intraday_futures_marks": {},
        "intraday_1m_series": {},
    }
    seen_w3_kw: list[dict[str, Any]] = []

    def _cap_w3(**kw: Any) -> tuple[list[Any], dict[str, Any]]:
        seen_w3_kw.append(dict(kw))
        return [], {}

    def _mk_r(**kw: Any) -> dict[str, Any]:
        pk = kw["ckpt_dir"] / f"c_{kw['mkt'].lower()}.pkl"
        pk.write_bytes(pickle.dumps({"ok": True}))
        return {
            "fit_seconds": 0.01,
            "train_rows": 1,
            "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}],
            "pkl_paths": [pk],
            "dataset_reused_total": 0,
            "signals": [],
            "marginal_cap_samples": [],
            "stop_and_q_telemetry": {},
            "km_audit": {},
        }

    deps = {
        "all_dates": all_d,
        "oof_dates": oof_d,
        "pit_members": pit_m,
        "fut_bundle": fb,
        "market_bundles": {"XSHE": b_sz, "XSHG": b_sh},
        "book_slice_model": BookSliceImpactModel(json.loads((s_in / "book.json").read_text(encoding="utf-8"))),
        "cost_adapter": object(),
        "w3_signal_gen_fn": _cap_w3,
        "w4_market_runner_fn": _mk_r,
        "attach_fn": lambda bundle, **kw: {"attached_count": 0},
        "slices": ("CSI300",),
        "expected_w3_oof_days": len(oof_d),
        "enforce_w3_parity": False,
    }
    rcpt = execute_wave4_stage(
        stage="step4-b-joint-oof",
        inputs_dir=s_in,
        out_dir=s_out,
        workers=1,
        threads_per_worker=1,
        git_revision="rev_loco",
        authorize_step4b_exam=True,
        allow_formal_trial_ledger_burn=True,
        watch_max_hours=9.0,
        step4b_deps=deps,
    )
    assert rcpt["passed"] is True
    assert len(seen_w3_kw) == 2
    for kw in seen_w3_kw:
        assert kw["loco_max_core_rows"] == 150_000
        assert kw["loco_max_val_rows"] == 75_000


# =============================================================================
# Wave 4 Route A P0 v3：Layer-0 三大防呆门禁（L0-1..L0-3）与 P0-8..P0-17 专项单测
# =============================================================================

def test_v1_blackbox_future_poisoning_invariance() -> None:
    from research.t0_wave4_joint_oof.physical_invariants_harness import (
        run_blackbox_future_poisoning_invariance_check,
    )

    clean_res = run_blackbox_future_poisoning_invariance_check(inject_leak=False)
    assert clean_res["passed"] is True
    assert clean_res["zero_diffs"] is True
    # 正控制：人为把未来投毒写入 <= t0 特征/盘口，必须立刻被 L0-1 拦截
    with pytest.raises(CausalLeakageError, match="L0-1"):
        run_blackbox_future_poisoning_invariance_check(inject_leak=True)


def test_v1_zero_alpha_single_ledger_identity() -> None:
    from research.t0_wave4_joint_oof.physical_invariants_harness import (
        run_zero_alpha_single_ledger_identity_check,
    )

    res = run_zero_alpha_single_ledger_identity_check(tol_rmb=1e-6)
    assert res["passed"] is True
    assert res["zero_alpha_q_star"] == 0
    assert res["zero_alpha_err_opt_vs_real_rmb"] < 1e-6
    assert res["zero_alpha_err_opt_vs_ledger_rmb"] < 1e-6
    assert res["positive_edge_q_star"] > 0
    assert res["positive_edge_err_opt_vs_real_rmb"] < 1e-6
    assert res["positive_edge_err_opt_vs_ledger_rmb"] < 1e-6
    assert res["ack_lag_ns_enforced"] >= 50_000_000


def test_p0_v3_pit_limits_corp_action_rollover_arch2_and_seam_table() -> None:
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_joint_oof.data_loader import load_authoritative_pit_daily_limits_and_adj
    from research.t0_wave4_joint_oof.continuous_sizing import select_cage_base_price
    from research.t0_wave4_joint_oof.orchestrator import _W4IntradayPanelIndex, _resolve_w4_f5_settlement_per_horizon
    from research.t0_wave4_joint_oof.physical_invariants_harness import build_wave4_seam_attribution_table

    # 1) P0-15 价格笼子基准：买取 ask1、卖取 bid1，而非 mid
    assert select_cage_base_price("buy", 9.98, 10.02, 10.00) == pytest.approx(10.02)
    assert select_cage_base_price("sell", 9.98, 10.02, 10.00) == pytest.approx(9.98)

    # 2) P0-11 权威 PIT daily_ref（含前置月 2023-12、ST 5% 涨跌停、停牌沿用严格 < T 前收、除权除息）
    df_2312 = pd.DataFrame([
        {"date": "2023-12-29", "code": "000001", "market": "XSHE", "close": 10.00, "prev_close": 9.90, "limit_up": 10.89, "limit_down": 8.91, "is_suspended": False, "is_st": True},
        {"date": "2023-12-29", "code": "000002", "market": "XSHE", "close": 20.00, "prev_close": 20.00, "limit_up": 22.00, "limit_down": 18.00, "is_suspended": False, "is_st": False},
    ])
    df_2401 = pd.DataFrame([
        # 000001 停牌且缺权威涨跌停：严禁回退当日 close=99.0，应沿用 2023-12-29 收 10.00 + ST 5% -> [9.50, 10.50]
        {"date": "2024-01-02", "code": "000001", "market": "XSHE", "close": 99.00, "prev_close": None, "limit_up": None, "limit_down": None, "is_suspended": True, "is_st": True},
        # 000002 10 送 10 除权：prev_close=10.00 vs last_known_close=20.00 -> share_mult=2.0
        {"date": "2024-01-02", "code": "000002", "market": "XSHE", "close": 10.10, "prev_close": 10.00, "limit_up": 11.00, "limit_down": 9.00, "is_suspended": False, "is_st": False},
    ])
    blobs = {
        "outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/2023-12.parquet": _parquet_bytes(df_2312),
        "outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/2024-01.parquet": _parquet_bytes(df_2401),
    }

    class _S3Stub:
        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            return blobs.get(key)

    pit = load_authoritative_pit_daily_limits_and_adj(
        s3=_S3Stub(), catalog=DevSealedCatalog(max_date=DEV_MAX_DATE),
        dates=("2024-01-02",), markets=("XSHE",),
    )
    assert pit["limit_up"]["2024-01-02"]["000001"] == pytest.approx(10.50)
    assert pit["limit_down"]["2024-01-02"]["000001"] == pytest.approx(9.50)
    assert pit["daily_corp_actions"]["2024-01-02"]["000002"]["share_mult"] == pytest.approx(2.0)

    # 3) 跨夜除权复权与月度 PIT 自由底仓调仓十项守恒 < 1e-6 RMB 且零 T0 盈亏跳变
    ld = DynamicT1RelayLedger(
        current_date="2024-01-02",
        initial_equity_rmb=1_000_000.0,
        initial_free_cash_rmb=200_000.0,
        initial_settled_shares={"000001": 40_000, "000002": 20_000},
        initial_marks={"000001": 10.0, "000002": 20.0},
        limit_up_prices={"000001": 11.0, "000002": 22.0},
        limit_down_prices={"000001": 9.0, "000002": 18.0},
        code_boards={"000001": "00", "000002": "00"},
    )
    ld.end_of_day_rollover(
        "2024-01-03",
        corp_actions={"000002": {"share_mult": 2.0, "cash_div_per_share": 0.0}},
        next_limit_ups={"000001": 11.0, "000002": 11.0},
        next_limit_downs={"000001": 9.0, "000002": 9.0},
    )
    assert ld.settled_live_shares["000002"] == 40_000
    assert ld.last_mark_px["000002"] == pytest.approx(10.0)
    assert ld.max_conservation_err_rmb < 1e-6
    assert ld.assert_exact_spot_mv_audit() < 1e-6
    eq_before_reb = ld.total_equity_net_rmb
    ld.apply_monthly_pit_base_rebalance(
        delta_shares={"000001": -10_000, "000002": 10_000},
        ref_marks={"000001": 10.0, "000002": 10.0},
        ts_abs_ns=1_000_000_000,
    )
    assert abs(ld.total_equity_net_rmb - eq_before_reb) < 1e-6
    assert ld.max_conservation_err_rmb < 1e-6
    assert ld.assert_exact_spot_mv_audit() < 1e-6

    # 4) P0-10 F5 窗口末仍封死返回 s_di = n_d（严禁 min(di+1, n_d-1) 截断）
    t_ex = 10 * 3600 * 1_000_000_000
    pidx = _W4IntradayPanelIndex(
        dates=("2024-06-24", "2024-06-25"),
        codes_vocab=("000001",),
        by_dc={
            (0, 0): (np.array([t_ex + 60_000_000_000], dtype=np.int64), np.array([9.0], dtype=np.float32), np.array([9.0], dtype=np.float32), np.array([0], dtype=np.uint8)),
            (1, 0): (np.array([t_ex], dtype=np.int64), np.array([8.1], dtype=np.float32), np.array([8.1], dtype=np.float32), np.array([0], dtype=np.uint8)),
        },
    )
    s_di_u, s_d_u, s_clk_u, s_px_u = _resolve_w4_f5_settlement_per_horizon(
        di=0, ci=0, exit_at_ns=t_ex, dates=("2024-06-24", "2024-06-25"), code="000001", side="buy",
        panel_index=pidx,
        daily_limit_ups={"2024-06-24": {"000001": 11.0}, "2024-06-25": {"000001": 9.9}},
        daily_limit_downs={"2024-06-24": {"000001": 9.0}, "2024-06-25": {"000001": 8.1}},
    )
    assert s_di_u == 2 and s_d_u is None and s_clk_u is None and np.isnan(s_px_u)

    # 5) L0-3 接缝表零证券代码校验
    seam_doc = build_wave4_seam_attribution_table()
    assert len(seam_doc["rows"]) == 9
    assert seam_doc["revision"] == "v4_merged_b1_fix"
    assert_zero_security_codes(seam_doc)


def test_p0_v3_hazard_no_cliff_dval_split_and_arch2_floor() -> None:
    from research.t0_relay_ledger.portfolio_templates import scan_warmup_capital_curves
    from research.t0_wave4_joint_oof.orchestrator import _build_signals_from_predictions

    # 1) P0-13：废除 haz_p >= 0.15 硬悬崖，haz_p=0.16 且风险调整后净利仍为正时正常发单
    t1 = 10 * 3600 * 1_000_000_000
    bundle = _make_synthetic_bundle(
        market="XSHE", dates=("2024-06-24",), codes=("000001",), board_ids=(2,),
        decision_ns_list=(t1,), trigger_kinds=(0,), ref_px=10.0,
    )
    sigs_no_cliff, info_nc = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=bundle,
        pred_entry_lcb_by_h={"60m": np.array([120.0])},
        pred_haz_by_h={"60m": np.array([0.16])},
        r7_by_market_board={},
        lim_up={"2024-06-24": {"000001": 11.0}},
        lim_dn={"2024-06-24": {"000001": 9.0}},
        phi_val=0.70,
        stopping_cfg=StoppingAndReplacementConfig(theta_hazard_escape=0.15),
    )
    assert info_nc["hazard_entry_blocked"] == 0
    assert len(sigs_no_cliff) == 1
    assert sigs_no_cliff[0].gross_edge_lcb_bp < 120.0

    # 2) R1-P0-6：仅当 >= 18 个唯一日时执行 D_val 40% / 1d purge / 60% 净化切分；< 18 日改用固定保守 80 轮无早停复用
    rng = np.random.default_rng(7)
    n_c, n_v = 120, 120
    Xc = rng.normal(size=(n_c, 3)).astype(np.float32)
    Xv = rng.normal(size=(n_v, 3)).astype(np.float32)
    y_c = (Xc[:, 0] * 10.0).astype(np.float64)
    y_v = (Xv[:, 0] * 10.0).astype(np.float64)
    t_core = {
        "available_horizon_mask": {"15m": True},
        "cost_weights": np.ones(n_c),
        "entry_targets": {"15m": y_c},
        "cont_mid_targets": {"15m": y_c},
        "hazard_targets": {"15m": np.zeros(n_c)},
    }
    t_val = {
        "available_horizon_mask": {"15m": True},
        "cost_weights": np.ones(n_v),
        "entry_targets": {"15m": y_v},
        "cont_mid_targets": {"15m": y_v},
        "hazard_targets": {"15m": np.zeros(n_v)},
    }
    val_days_20 = np.repeat(np.array([f"2024-06-{i:02d}" for i in range(1, 21)], dtype=object), 6)
    r_split = fit_predict_wave4_asymmetric_fold(
        market="XSHE", regime="unified_intraday", side="buy", feature_names=("f0", "f1", "f2"),
        X_core=Xc, X_val=Xv, X_test=Xv[:5], targets_core=t_core, targets_val=t_val,
        val_dates=val_days_20, threads_per_worker=1, num_boost_round=120, early_stopping_rounds=5,
        ensemble_specs=((0, 7, 3),), min_bin_obs=10,
    )
    assert r_split["fold_audit"]["d_val_split_mode"] == "purged_40_1d_60"
    assert r_split["fold_audit"]["early_stopping_enabled"] is True
    assert r_split["fold_audit"]["d_val_es_days"] == 8
    assert r_split["fold_audit"]["d_val_purge_days"] == 1
    assert r_split["fold_audit"]["d_val_cal_days"] == 11
    assert r_split["fold_audit"]["pava_uses_marginal_per_horizon"] is True

    val_days_12 = np.repeat(np.array([f"2024-06-{i:02d}" for i in range(11, 23)], dtype=object), 10)
    r_fb = fit_predict_wave4_asymmetric_fold(
        market="XSHE", regime="unified_intraday", side="buy", feature_names=("f0", "f1", "f2"),
        X_core=Xc, X_val=Xv, X_test=Xv[:5], targets_core=t_core, targets_val=t_val,
        val_dates=val_days_12, threads_per_worker=1, num_boost_round=120, early_stopping_rounds=5,
        ensemble_specs=((0, 7, 3),), min_bin_obs=10,
    )
    assert r_fb["fold_audit"]["d_val_split_mode"] == "fixed_80_rounds_full_dval_cal_lt18_days"
    assert r_fb["fold_audit"]["early_stopping_enabled"] is False
    assert r_fb["fold_audit"]["eff_num_boost_round"] == 80
    assert r_fb["fold_audit"]["d_val_cal_days"] == 12

    # 3) P0-17(a)：ARCH2 arch2_min_f_fut=0.10 保留 f=0.0 诊断点且拐点严格 >= 0.10
    curves = scan_warmup_capital_curves(
        dates=("2024-06-24",),
        universe={"000001": {"market": "XSHE", "board": "00", "init_px": 10.0, "native_pool": "CSI300", "beta_20d": 1.0}},
        slice_weights={"CSI300": {"000001": 1.0}},
        signals=[],
        daily_close_marks={"2024-06-24": {"000001": 10.0}},
        daily_limit_ups={"2024-06-24": {"000001": 11.0}},
        daily_limit_downs={"2024-06-24": {"000001": 9.0}},
        slices=("CSI300",),
        f_fut_grid=(0.0, 0.10, 0.20, 0.30, 0.40),
        credit_grid_rmb=(0.0,),
        arch2_min_f_fut=0.10,
    )
    pts_a = curves["curve_a_futures_substitution"]["CSI300"]["points"]
    assert any(p["f_fut"] == 0.0 for p in pts_a)
    assert curves["curve_a_futures_substitution"]["CSI300"]["f_fut_star"] >= 0.10
    assert curves["locked_oof_knees_by_slice"]["CSI300"]["f_fut_star"] >= 0.10


def _stage_mock_step4b_env(tmp_path: Path, tag: str) -> tuple[Path, Path, dict[str, Any]]:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel

    s_in = tmp_path / f"{tag}_in"
    s_out = tmp_path / f"{tag}_out"
    s_in.mkdir(parents=True, exist_ok=True)
    s_out.mkdir(parents=True, exist_ok=True)
    for src in (
        RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json",
        RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
        RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
        RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
    ):
        (s_in / src.name).write_bytes(src.read_bytes())

    oof_dates = ("2024-07-01", "2024-07-02", "2024-09-24", "2024-10-16", "2025-01-02", "2025-02-03", "2025-04-01")
    all_dates = ("2024-06-27", "2024-06-28", *oof_dates)
    (s_in / "wave3_joint_oof_308d_summary.json").write_text(
        json.dumps({"primary_selection_horizon": "60m", "n_oof_days": len(oof_dates), "arms": {}}),
        encoding="utf-8",
    )
    (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(
        json.dumps({"passed": True, "oof_days_touched": 0}), encoding="utf-8"
    )
    (s_out / "real_warmup117d_w4_capital_curves.json").write_text(
        json.dumps({
            "passed": True, "oof_days_touched": 0, "n_days": 117,
            "locked_oof_knees_by_slice": {"CSI1800": {"f_fut_star": 0.20, "credit_star_rmb": 15_000_000.0, "curve_b_spot_ratio": 0.95}},
            "locked_stopping_and_replacement_config": {"kappa": 0.75, "hysteresis_checks_m": 2, "theta_hazard_escape": 0.15, "switch_hysteresis_rmb": 50.0},
            "locked_arch4_dynamic_hedge_min_deadband_rmb": 100_000.0,
        }),
        encoding="utf-8",
    )

    b_sz = _make_synthetic_bundle(market="XSHE", dates=all_dates, codes=("000001", "000002"), board_ids=(2, 2))
    b_sh = _make_synthetic_bundle(market="XSHG", dates=all_dates, codes=("600000", "600001"), board_ids=(0, 0))
    pit_members = {
        "csi300_by_snap": {"2024-06-27": {"000001", "000002", "600000", "600001"}},
        "csi500_by_snap": {"2024-06-27": set()},
        "csi1000_by_snap": {"2024-06-27": set()},
        "csi2000_by_snap": {"2024-06-27": set()},
        "csi2000_weights_by_ym": {},
    }
    fut_bundle = {
        "daily_futures_marks": {d: {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0} for d in all_dates},
        "intraday_futures_marks": {},
        "intraday_1m_series": {},
    }

    def _mk_sig(mkt: str, code: str, d_s: str, exit_px: float) -> CandidateSignal:
        t0 = 34_800_000_000_000
        return CandidateSignal(
            date=d_s, decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
            exit_at_ns=t0 + 900_000_000_000, horizon_tag="60m", code=code, market=mkt,
            board=("00" if mkt == "XSHE" else "60"), pool_slice="CSI300", regime_source="grid18",
            side="buy", resid_edge_bp=20.0, resid_edge_lcb_bp=18.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=18.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
            net_edge_lcb_bp=10.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
            pre_opp_l2_depth_rmb=300_000.0, suggested_order_rmb=30_000.0,
            ref_price=10.0, entry_exec_px=10.0, exit_exec_px=exit_px, exit_ref_price=exit_px,
        )

    deps = {
        "all_dates": all_dates,
        "oof_dates": oof_dates,
        "pit_members": pit_members,
        "fut_bundle": fut_bundle,
        "market_bundles": {"XSHE": b_sz, "XSHG": b_sh},
        "book_slice_model": BookSliceImpactModel(json.loads((s_in / "book.json").read_text(encoding="utf-8"))),
        "cost_adapter": object(),
        "slices": ("CSI1800",),
        "expected_w3_oof_days": len(oof_dates),
        "enforce_w3_parity": False,
        "mk_sig_fn": _mk_sig,
    }
    return s_in, s_out, deps


def test_a2_1_exit_decision_ns_v4_strict_parity_with_panel_v4_and_cpp() -> None:
    from research.t0_track_b.panel_v2_schema import AM_CLOSE_NS, AM_EXIT_SESS_NS, AM_OPEN_NS, AM_WAKE_MAX_NS, MINUTE_NS, PM_EXIT_SESS_NS, PM_OPEN_NS, SECOND_NS
    from research.t0_track_b.panel_v4_schema import PM_WAKE_MAX_V4_NS, exit_decision_ns_v4
    from research.t0_wave3_joint_oof.data_loader import AM_EXIT_SESS_V4_NS, _exit_decision_ns_v4

    assert AM_EXIT_SESS_V4_NS == AM_EXIT_SESS_NS == 689 * MINUTE_NS
    # AM grid including 11:25 (685m), cross-lunch (11:20+15m -> 13:05), and (11:29, 11:30] -> 11:29:00
    t_arr = np.array([
        AM_OPEN_NS,
        (11 * 60 + 14) * MINUTE_NS + 30 * SECOND_NS,  # +15m -> 11:29:30 in (11:29, 11:30] -> 11:29:00
        (11 * 60 + 15) * MINUTE_NS,                   # +15m -> 11:30:00 -> 11:29:00
        (11 * 60 + 20) * MINUTE_NS,                   # +15m -> 13:05:00
        AM_WAKE_MAX_NS,                               # 11:25:00: +3m -> 11:28, +5m -> 11:29, +15m -> 13:10
        PM_OPEN_NS,
        (14 * 60 + 45) * MINUTE_NS,
        PM_WAKE_MAX_V4_NS,                            # 14:55:00 -> 14:56:00 for all h=0..5
    ], dtype=np.int64)
    for hi in range(6):
        got = _exit_decision_ns_v4(t_arr, hi)
        ref = np.asarray(exit_decision_ns_v4(t_arr, hi), dtype=np.int64)
        np.testing.assert_array_equal(got, ref)

    # h==5 explicit AM/PM
    assert int(_exit_decision_ns_v4(np.array([AM_WAKE_MAX_NS]), 5)[0]) == AM_EXIT_SESS_NS
    assert int(_exit_decision_ns_v4(np.array([PM_WAKE_MAX_V4_NS]), 5)[0]) == PM_EXIT_SESS_NS
    # h==2 (+15m) lunch-edge clamping (11:29, 11:30] -> 11:29:00
    assert int(_exit_decision_ns_v4(np.array([(11 * 60 + 14) * MINUTE_NS + 30 * SECOND_NS]), 2)[0]) == AM_EXIT_SESS_NS
    assert int(_exit_decision_ns_v4(np.array([(11 * 60 + 15) * MINUTE_NS]), 2)[0]) == AM_EXIT_SESS_NS
    # cross-lunch
    assert int(_exit_decision_ns_v4(np.array([(11 * 60 + 20) * MINUTE_NS]), 2)[0]) == (13 * 60 + 5) * MINUTE_NS
    # out-of-range raises ValueError
    with pytest.raises(ValueError):
        _exit_decision_ns_v4(np.array([AM_CLOSE_NS]), 0)
    with pytest.raises(ValueError):
        _exit_decision_ns_v4(np.array([PM_WAKE_MAX_V4_NS + SECOND_NS]), 0)
    with pytest.raises(ValueError):
        _exit_decision_ns_v4(np.array([AM_OPEN_NS]), 6)


def test_a2_2_zou_report_renderer_strict_integration() -> None:
    import importlib.util

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")
    renderer_p = RUNTIME_ROOT / "wave4_specs" / "zou_report_20261224_staging" / "render_zou_report_20261224.py"
    tpl_p = RUNTIME_ROOT / "wave4_specs" / "zou_report_20261224_staging" / "2026-12-24-overview.template.md"
    if not (renderer_p.is_file() and tpl_p.is_file()):
        pytest.skip("zou report staging files unavailable")

    import tempfile

    with tempfile.TemporaryDirectory() as td:
        s_in, s_out, base_deps = _stage_mock_step4b_env(Path(td), "zou")
        mk_sig = base_deps.pop("mk_sig_fn")
        base_deps["w3_signal_gen_fn"] = lambda **kw: ([mk_sig(kw["bundle"].market, kw["bundle"].codes_vocab[0], "2024-07-01", 10.02)], {})
        base_deps["attach_fn"] = lambda bundle, **kw: {"attached_count": 0}

        def _w4_r(**kw: Any) -> dict[str, Any]:
            mkt = kw["mkt"]
            pk = kw["ckpt_dir"] / f"zou_{mkt.lower()}.pkl"
            pk.write_bytes(pickle.dumps({"mkt": mkt}))
            return {
                "fit_seconds": 0.01, "train_rows": 10,
                "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}],
                "pkl_paths": [pk], "dataset_reused_total": 0,
                "signals": [mk_sig(mkt, kw["bundle"].codes_vocab[0], "2024-07-01", 10.05)],
                "marginal_cap_samples": [], "stop_and_q_telemetry": {}, "km_audit": {},
            }

        base_deps["w4_market_runner_fn"] = _w4_r
        rcpt = execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=s_in, out_dir=s_out, workers=1, threads_per_worker=1,
            git_revision="zou_rev", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=base_deps,
        )
        assert rcpt["passed"] is True
        summary = json.loads((s_out / "wave4_joint_oof_308d_summary.json").read_text(encoding="utf-8"))
        spec = importlib.util.spec_from_file_location("render_zou_report_20261224", renderer_p)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rendered = mod.render_report(summary, tpl_p.read_text(encoding="utf-8"), strict=True)
        assert "{{" not in rendered and "待补" not in rendered
        assert_zero_security_codes(rendered, path="zou_report_rendered.md")


def test_a2_3_capped_per_fold_projection_no_double_counting() -> None:
    from research.t0_wave4_joint_oof.orchestrator import (
        compute_step4b_full_pipeline_projection,
        compute_wave4_capped_308d_oof_projection,
    )

    nl_capped = compute_wave4_capped_308d_oof_projection(
        load_seconds=120.0,
        ledger_replay_seconds=30.0,
        fit_seconds_by_market={"XSHE": 100.0, "XSHG": 80.0},
        gate_train_rows_by_market={"XSHE": 300_000, "XSHG": 300_000},
        n_gate_load_days=30,
        n_gate_eval_days=4,
        n_gate_mature_days=26,
        oof_fold_mature_days=[117 + 21 * k for k in range(15)],
        n_gate_folds=1,
        gate_horizons_by_market={"XSHE": 6, "XSHG": 6},
        full_horizons_by_market={"XSHE": 6, "XSHG": 6},
        gate_max_core_rows=300_000,
        full_max_core_rows=300_000,
    )
    assert nl_capped["row_cap_applied"] is True
    assert nl_capped["projected_fit_seconds"] == pytest.approx(180.0 * 15.0)
    proj = compute_step4b_full_pipeline_projection(
        nl_proj=nl_capped,
        gate_ensemble_size=1,
        full_ensemble_size=3,
        gate_max_core_rows=300_000,
        full_max_core_rows=300_000,
    )
    assert proj["n_eval_matrices"] == 3
    assert proj["core_subsample_scale_factor"] == 1.0
    assert proj["projected_w4_15fold_300k_150k_fit_seconds"] == pytest.approx(180.0 * 15.0 * 3.0)

    # 即使传入旧无上限 152.3x 字典，也不允许再叠乘 core_mult 制造 10 倍双重计费
    proj_legacy = compute_step4b_full_pipeline_projection(
        nl_proj={
            "projected_load_seconds": 1000.0,
            "projected_fit_seconds": 27414.0,  # 180s * 152.3
            "projected_ledger_seconds": 500.0,
            "workload_multiplier": 152.3,
            "oof_fold_count": 15,
            "by_market": {"XSHE": {"gate_fit_seconds": 100.0}, "XSHG": {"gate_fit_seconds": 80.0}},
        },
        gate_ensemble_size=1,
        full_ensemble_size=3,
        gate_max_core_rows=80_000,
        full_max_core_rows=300_000,
        gate_n_folds=1,
    )
    assert proj_legacy["projected_w4_15fold_300k_150k_fit_seconds"] == pytest.approx(180.0 * 15.0 * 3.0 * (300_000 / 80_000))
    assert proj_legacy["projected_w4_15fold_300k_150k_fit_seconds"] < 27414.0 * 3.0 * (300_000 / 80_000) / 5.0


def test_a3_cgroup_memory_stat_admission_and_verify_v4_unlock_cli(tmp_path: Path) -> None:
    import subprocess
    from scripts import run_t0_wave4_joint_oof as cli_mod
    from scripts.verify_guard_efficiency import (
        evaluate_cgroup_component_memory_admission,
        read_linux_cgroup_memory_stat,
    )

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")

    cg_dir = tmp_path / "cg"
    cg_dir.mkdir()
    (cg_dir / "memory.stat").write_text("anon 10737418240\nshmem 8589934592\nfile 4294967296\n", encoding="utf-8")
    (cg_dir / "memory.peak").write_text("21474836480\n", encoding="utf-8")
    st = read_linux_cgroup_memory_stat(cgroup_dir=cg_dir)
    assert st["available"] is True and st["shmem_bytes"] == 8 * 1024 ** 3 and st["anon_bytes"] == 10 * 1024 ** 3

    adm_ok = evaluate_cgroup_component_memory_admission(8 * 1024 ** 3, 10 * 1024 ** 3, gate_days=117, full_days=425, limit_gib=85.0)
    assert adm_ok["passed"] is True and adm_ok["projected_total_gib"] < 85.0
    adm_bad = evaluate_cgroup_component_memory_admission(22 * 1024 ** 3, 10 * 1024 ** 3, gate_days=117, full_days=425, limit_gib=85.0)
    assert adm_bad["passed"] is False and adm_bad["projected_total_gib"] > 85.0

    # Prepare clean fake git repo for zero-git-diff check
    clean_repo = tmp_path / "repo"
    clean_repo.mkdir()
    subprocess.run(["git", "init", str(clean_repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(clean_repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(clean_repo), "config", "user.name", "t"], check=True)
    (clean_repo / "README.md").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(clean_repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(clean_repo), "commit", "-m", "init"], check=True, capture_output=True)
    head_sha = subprocess.check_output(["git", "-C", str(clean_repo), "rev-parse", "HEAD"], text=True).strip()

    s_in = tmp_path / "in"
    s_out = tmp_path / "out"
    s_in.mkdir()
    s_out.mkdir()
    for fn in ("trial_ledger_xshe_wave3.json", "trial_ledger_xshg_wave3.json"):
        (s_in / fn).write_bytes((RUNTIME_ROOT / "wave3-joint-oof-verdict" / fn).read_bytes())

    def _write_valid_artifacts() -> None:
        (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(json.dumps({
            "git_revision": head_sha, "passed": True, "oof_days_touched": 0,
            "warmup_capital_curves_passed": True,
            "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
            "ledger_summary": {"max_conservation_err_rmb": 1e-10},
            "w4_p15_stress_suite": {"max_conservation_err_rmb": 1e-10},
            "cgroup_component_memory_admission": adm_ok,
        }), encoding="utf-8")
        (s_out / "real_warmup117d_w4_capital_curves.json").write_text(json.dumps({
            "passed": True, "oof_days_touched": 0, "n_days": 117, "max_conservation_err_rmb": 1e-10,
        }), encoding="utf-8")
        (s_out / "wenjie_w4_phase_a_w3_warmup_parity_receipt.json").write_text(json.dumps({
            "passed": True, "oof_days_touched": 0, "max_conservation_err_rmb": 1e-10,
            "max_abs_pure_t0_bp_diff": 0.001, "max_abs_curve_b_bp_diff": 0.001,
        }), encoding="utf-8")

    _write_valid_artifacts()
    rc_ok = cli_mod.main([
        "verify-v4-and-unlock-step4b",
        "--inputs-dir", str(s_in), "--out-dir", str(s_out), "--repo-root", str(clean_repo),
    ])
    assert rc_ok == 0
    un_ok = json.loads((s_out / "v4_deterministic_unlock_receipt.json").read_text(encoding="utf-8"))
    assert un_ok["step4b_unlocked"] is True and un_ok["passed"] is True

    # 反例：memory.stat 超 85 GiB
    assert cli_mod.main([
        "verify-v4-and-unlock-step4b",
        "--inputs-dir", str(s_in), "--out-dir", str(s_out), "--repo-root", str(clean_repo),
        "--cgroup-shmem-bytes", str(25 * 1024 ** 3), "--cgroup-peak-anon-bytes", str(10 * 1024 ** 3),
    ]) == 2
    assert json.loads((s_out / "v4_deterministic_unlock_receipt.json").read_text(encoding="utf-8"))["step4b_unlocked"] is False

    # 反例：波次 3 对拍偏差 >= 0.05 bp
    (s_out / "wenjie_w4_phase_a_w3_warmup_parity_receipt.json").write_text(json.dumps({
        "passed": True, "oof_days_touched": 0, "max_conservation_err_rmb": 1e-10,
        "max_abs_pure_t0_bp_diff": 0.06, "max_abs_curve_b_bp_diff": 0.001,
    }), encoding="utf-8")
    assert cli_mod.main([
        "verify-v4-and-unlock-step4b",
        "--inputs-dir", str(s_in), "--out-dir", str(s_out), "--repo-root", str(clean_repo),
    ]) == 2

    # 反例：脏工作区
    _write_valid_artifacts()
    (clean_repo / "dirty.txt").write_text("x\n", encoding="utf-8")
    assert cli_mod.main([
        "verify-v4-and-unlock-step4b",
        "--inputs-dir", str(s_in), "--out-dir", str(s_out), "--repo-root", str(clean_repo),
    ]) == 2


def test_a4_step4b_dual_server_split_roundtrip_matches_all(tmp_path: Path) -> None:
    import shutil as _shutil

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")

    def _make_deps(tag: str) -> tuple[Path, Path, dict[str, Any], list[str], list[str]]:
        s_in, s_out, deps = _stage_mock_step4b_env(tmp_path, tag)
        mk_sig = deps.pop("mk_sig_fn")
        w3_calls: list[str] = []
        w4_calls: list[str] = []

        def _w3_gen(**kw: Any) -> tuple[list[Any], dict[str, Any]]:
            m = kw["bundle"].market
            w3_calls.append(m)
            return [mk_sig(m, kw["bundle"].codes_vocab[0], "2024-07-01", 10.02)], {}

        def _w4_run(**kw: Any) -> dict[str, Any]:
            m = kw["mkt"]
            w4_calls.append(m)
            pk = kw["ckpt_dir"] / f"split_{m.lower()}.pkl"
            pk.write_bytes(pickle.dumps({"m": m}))
            return {
                "fit_seconds": 0.01, "train_rows": 10,
                "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}],
                "pkl_paths": [pk], "dataset_reused_total": 1,
                "signals": [mk_sig(m, kw["bundle"].codes_vocab[0], "2024-07-01", 10.05)],
                "marginal_cap_samples": [], "stop_and_q_telemetry": {}, "km_audit": {},
            }

        deps["w3_signal_gen_fn"] = _w3_gen
        deps["w4_market_runner_fn"] = _w4_run
        deps["attach_fn"] = lambda bundle, **kw: {"attached_count": 0}
        return s_in, s_out, deps, w3_calls, w4_calls

    in_all, out_all, d_all, _, _ = _make_deps("a4_all")
    r_all = execute_wave4_stage(
        stage="step4-b-joint-oof", inputs_dir=in_all, out_dir=out_all, workers=1, threads_per_worker=1,
        git_revision="split_rev", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=d_all,
        step4b_phase="all",
    )
    assert r_all["passed"] is True
    sum_all = json.loads((out_all / "wave4_joint_oof_308d_summary.json").read_text(encoding="utf-8"))

    # Node A: XSHE signals-only --skip-w3-signals (no TrialLedger touched)
    in_sz, out_sz, d_sz, w3_sz, w4_sz = _make_deps("a4_sz")
    r_sz = execute_wave4_stage(
        stage="step4-b-joint-oof", inputs_dir=in_sz, out_dir=out_sz, workers=1, threads_per_worker=1,
        git_revision="split_rev", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=d_sz,
        step4b_phase="signals-only", step4b_markets="XSHE", include_w3_signals=False,
    )
    assert r_sz["passed"] is True and r_sz["trial_ledger_incremented"] is False
    assert w3_sz == [] and w4_sz == ["XSHE"]
    assert not (out_sz / "trial_ledger_xshe_wave4.json").exists()
    assert not (out_sz / "wave4_joint_oof_308d_summary.json").exists()
    assert (out_sz / "ckpt_step4b" / "step4b_xshe_signals_bundle.pkl").is_file()

    # Node B: XSHG + both W3 signals-only (no TrialLedger touched)
    in_sh, out_sh, d_sh, w3_sh, w4_sh = _make_deps("a4_sh")
    r_sh = execute_wave4_stage(
        stage="step4-b-joint-oof", inputs_dir=in_sh, out_dir=out_sh, workers=1, threads_per_worker=1,
        git_revision="split_rev", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=d_sh,
        step4b_phase="signals-only", step4b_markets="XSHG", include_w3_signals=True,
    )
    assert r_sh["passed"] is True and r_sh["trial_ledger_incremented"] is False
    assert sorted(w3_sh) == ["XSHE", "XSHG"] and w4_sh == ["XSHG"]
    assert not (out_sh / "trial_ledger_xshg_wave4.json").exists()

    # Merge the 4 bundles + 4 manifests (without remote fold pkls) into ledgers-only dir
    in_m, out_m, d_m, w3_m, w4_m = _make_deps("a4_merged")
    ck_m = out_m / "ckpt_step4b"
    ck_m.mkdir(parents=True, exist_ok=True)
    for src_ck, pat in (
        (out_sz / "ckpt_step4b", "step4b_xshe_signals_bundle*"),
        (out_sh / "ckpt_step4b", "step4b_xshg_signals_bundle*"),
        (out_sh / "ckpt_step4b", "step4b_xshe_w3_signals_bundle*"),
        (out_sh / "ckpt_step4b", "step4b_xshg_w3_signals_bundle*"),
    ):
        for fp in src_ck.glob(pat):
            _shutil.copy2(fp, ck_m / fp.name)

    # Tamper check before ledgers-only
    sz_pkl = ck_m / "step4b_xshe_signals_bundle.pkl"
    orig_bytes = sz_pkl.read_bytes()
    sz_pkl.write_bytes(orig_bytes + b"BAD")
    with pytest.raises(CheckpointIntegrityError):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=in_m, out_dir=out_m, workers=1, threads_per_worker=1,
            git_revision="split_rev", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=d_m,
            step4b_phase="ledgers-only",
        )
    assert not (out_m / "trial_ledger_xshe_wave4.json").exists()
    sz_pkl.write_bytes(orig_bytes)

    r_led = execute_wave4_stage(
        stage="step4-b-joint-oof", inputs_dir=in_m, out_dir=out_m, workers=1, threads_per_worker=1,
        git_revision="split_rev", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=d_m,
        step4b_phase="ledgers-only",
    )
    assert r_led["passed"] is True
    assert w3_m == [] and w4_m == []
    assert r_led["trial_counts_post"] == {"XSHE": 9, "XSHG": 4}
    sum_m = json.loads((out_m / "wave4_joint_oof_308d_summary.json").read_text(encoding="utf-8"))
    assert sum_m["gate_g2_triage_verdict"] == sum_all["gate_g2_triage_verdict"]
    assert sum_m["standalone_markets"] == sum_all["standalone_markets"]
    assert sum_m["primary_arms_csi1800"] == sum_all["primary_arms_csi1800"]
    assert sum_m["max_conservation_err_rmb"] == sum_all["max_conservation_err_rmb"]
    assert sum_m["trial_counts"] == {"XSHE": 9, "XSHG": 4}


def test_b1_reachable_panel_quotes_pruning_matches_full_quotes_across_f5_lock() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal
    from research.t0_wave4_joint_oof.orchestrator import (
        _replay_pure_spot_ledger,
        build_intraday_panel_quotes,
        estimate_ledger_shared_ctx_bytes,
    )

    dates = ("2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27")
    codes = ("000001", "000002", "000003")
    bundle = _make_synthetic_bundle(market="XSHE", dates=dates, codes=codes, board_ids=(2, 2, 2))
    # 让 000001 在 day 0 与 day 1 跌停锁死，day 2 开板，day 3 无需再保留
    mask_01 = bundle.code_id == 0
    for di_lck in (0, 1):
        m_d = mask_01 & (bundle.day_idx == di_lck)
        bundle.state_flags[m_d] |= np.uint8(1 << 6)
        bundle.entry_next_snap_bid1[m_d] = np.float32(9.00)
        bundle.pre_bid1[m_d] = np.float32(9.00)
        bundle.pre_ask1[m_d] = np.float32(9.00)
    m_d2 = mask_01 & (bundle.day_idx == 2)
    bundle.state_flags[m_d2] &= np.uint8(0xFF ^ (1 << 6))
    bundle.entry_next_snap_bid1[m_d2] = np.float32(9.35)
    bundle.pre_bid1[m_d2] = np.float32(9.35)
    bundle.pre_ask1[m_d2] = np.float32(9.36)

    lim_up = {d: {c: 11.00 for c in codes} for d in dates}
    lim_dn = {d: {c: 9.00 for c in codes} for d in dates}
    close_marks = {d: {c: 10.00 for c in codes} for d in dates}
    close_marks["2024-06-24"]["000001"] = 9.00
    close_marks["2024-06-25"]["000001"] = 9.00
    close_marks["2024-06-26"]["000001"] = 9.35
    t0 = 36_000_000_000_000
    sigs = [
        CandidateSignal(
            date="2024-06-24", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
            exit_at_ns=t0 + 900_000_000_000, horizon_tag="15m", code="000001", market="XSHE",
            board="00", pool_slice="CSI1800", regime_source="grid18",
            side="buy", resid_edge_bp=27.0, resid_edge_lcb_bp=25.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=25.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
            net_edge_lcb_bp=17.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
            pre_opp_l2_depth_rmb=300_000.0, suggested_order_rmb=50_000.0,
            ref_price=9.05, entry_exec_px=9.05, exit_exec_px=9.00, exit_ref_price=9.00,
            is_exit_f5_locked=True,
            f5_settle_date="2024-06-26",
            f5_settle_clock_ns=34_200_000_000_000,
            f5_settle_px=9.35,
        ),
        CandidateSignal(
            date="2024-06-24", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
            exit_at_ns=t0 + 900_000_000_000, horizon_tag="15m", code="000002", market="XSHE",
            board="00", pool_slice="CSI1800", regime_source="grid18",
            side="buy", resid_edge_bp=22.0, resid_edge_lcb_bp=20.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=20.0, exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0,
            net_edge_lcb_bp=12.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
            pre_opp_l2_depth_rmb=300_000.0, suggested_order_rmb=30_000.0,
            ref_price=10.00, entry_exec_px=10.00, exit_exec_px=10.03, exit_ref_price=10.03,
            is_exit_f5_locked=False,
        ),
    ]
    full_q = build_intraday_panel_quotes(bundle)
    pruned_q = build_intraday_panel_quotes(
        bundle, signals=sigs, eval_dates_set=set(dates), daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
    )
    assert len(pruned_q) < len(full_q)
    assert ("2024-06-24", "000001") in pruned_q
    assert ("2024-06-25", "000001") in pruned_q
    assert ("2024-06-26", "000001") in pruned_q
    assert ("2024-06-27", "000001") not in pruned_q
    assert ("2024-06-24", "000003") not in pruned_q
    assert all(arr.base is None for rec in pruned_q.values() for arr in rec.values())
    assert estimate_ledger_shared_ctx_bytes(sigs, pruned_q, matrix_workers=8) < estimate_ledger_shared_ctx_bytes(sigs, full_q, matrix_workers=8)

    r_full = _replay_pure_spot_ledger(
        eval_dates=dates, signals=sigs, close_marks=close_marks, lim_up=lim_up, lim_dn=lim_dn,
        code_boards={c: "00" for c in codes}, enable_w4_rmb_replacement=True,
        switch_hysteresis_rmb=50.0, intraday_panel_quotes=full_q,
    )
    r_pruned = _replay_pure_spot_ledger(
        eval_dates=dates, signals=sigs, close_marks=close_marks, lim_up=lim_up, lim_dn=lim_dn,
        code_boards={c: "00" for c in codes}, enable_w4_rmb_replacement=True,
        switch_hysteresis_rmb=50.0, intraday_panel_quotes=pruned_q,
    )
    assert r_pruned["daily_pure_t0_net_bp"] == r_full["daily_pure_t0_net_bp"]
    assert r_pruned["summary"]["pure_t0_net_pnl_rmb"] == r_full["summary"]["pure_t0_net_pnl_rmb"]
    assert r_pruned["summary"]["max_conservation_err_rmb"] == r_full["summary"]["max_conservation_err_rmb"]


def test_a4_local_mirror_native_s3_roundtrip_and_traversal_blocked(tmp_path: Path) -> None:
    from research.t0_wave3_joint_oof.data_loader import LocalMirrorNativeS3, make_wave4_readonly_s3

    p1 = tmp_path / "outputs" / "sirui" / "trials" / "demo" / "2024-06-24.parquet"
    p1.parent.mkdir(parents=True)
    p1.write_bytes(b"PAR1DEMO")
    (p1.parent / "_ledger.json").write_bytes(b"{}")

    cli = make_wave4_readonly_s3(tmp_path)
    assert isinstance(cli, LocalMirrorNativeS3)
    assert cli.get_large("outputs/sirui/trials/demo/2024-06-24.parquet") == b"PAR1DEMO"
    assert cli.get("outputs/sirui/trials/demo/missing.parquet", missing=True) is None
    hd = cli.head("outputs/sirui/trials/demo/2024-06-24.parquet")
    assert hd is not None and hd["bytes"] == 8
    files, dirs, tok = cli.list_level("outputs/sirui/trials/demo/")
    assert tok is None and dirs == []
    assert "outputs/sirui/trials/demo/2024-06-24.parquet" in files
    assert cli.list_all_parquet_keys("outputs/sirui/trials/demo/") == ["outputs/sirui/trials/demo/2024-06-24.parquet"]
    with pytest.raises(ValueError):
        cli.get("../outside.bin")


def test_obs3_mbb_max_t_checks_candidate_arms_only() -> None:
    from research.t0_wave4_joint_oof.contracts import evaluate_correlated_arm_mbb_max_t

    n_d = 120
    dates = pd.bdate_range("2024-07-01", periods=n_d).strftime("%Y-%m-%d").tolist()
    rng = np.random.default_rng(7)
    noise = rng.normal(0.0, 1.0, size=n_d)
    # 非候选臂有极大 t 与零方差正序列，但候选臂本身仅微弱正向 (t<crit)
    res_weak = evaluate_correlated_arm_mbb_max_t(
        dates=dates,
        delta_daily_bp_by_arm={
            "CSI1800__ARCH1_PURE_SPOT_BASE": 0.10 + noise,
            "CSI1800__ARCH2_FUTURES_CUSHION_KNEE": 5.0 + 0.1 * noise,
            "CSI1800__ARCH3_MARGIN_INTRADAY_CREDIT": [1.0] * n_d,
        },
        candidate_arms=["CSI1800__ARCH1_PURE_SPOT_BASE"],
        block_length_days=5,
        n_resamples=1000,
        seed=42,
    )
    assert res_weak["passed"] is False
    assert res_weak["passed_candidate_arms"] == []
    assert res_weak["zero_variance_positive_arm"] is False

    res_strong = evaluate_correlated_arm_mbb_max_t(
        dates=dates,
        delta_daily_bp_by_arm={
            "CSI1800__ARCH1_PURE_SPOT_BASE": 0.10 + noise,
            "CSI1800__ARCH2_FUTURES_CUSHION_KNEE": 5.0 + 0.1 * noise,
        },
        candidate_arms=["CSI1800__ARCH2_FUTURES_CUSHION_KNEE"],
        block_length_days=5,
        n_resamples=1000,
        seed=42,
    )
    assert res_strong["passed"] is True
    assert res_strong["passed_candidate_arms"] == ["CSI1800__ARCH2_FUTURES_CUSHION_KNEE"]


def test_obs2_extract_physical_metrics_baseline_comparison() -> None:
    from research.t0_wave4_joint_oof.orchestrator import _extract_physical_metrics_for_gate

    w4_good = {
        "CSI1800__ARCH1_PURE_SPOT_BASE": {
            "daily_pure_t0_net_bp": [1.0, 2.0],
            "summary": {
                "filled_entries": 100, "filled_exits": 100, "f5_locked_events": 2,
                "total_notional_rmb": 2_000_000.0, "pure_t0_net_pnl_rmb": 500.0,
                "cum_stock_fees_rmb": 680.0, "sellable_inventory_insufficiency_rate": 0.05,
            },
        }
    }
    w3_base = {
        "CSI1800__ARCH1_PURE_SPOT_BASE": {
            "daily_pure_t0_net_bp": [0.5, 0.5],
            "summary": {
                "filled_entries": 100, "filled_exits": 100, "f5_locked_events": 10,
                "sellable_inventory_insufficiency_rate": 0.15,
            },
        }
    }
    pm_imp = _extract_physical_metrics_for_gate(w4_good, w3_base)
    assert pm_imp["f5_improved_vs_baseline"] is True
    assert pm_imp["core_physical_mechanism_improved"] is True
    assert pm_imp["core_physical_mechanism_worsened"] is False

    w4_bad = {
        "CSI1800__ARCH1_PURE_SPOT_BASE": {
            "daily_pure_t0_net_bp": [0.1, 0.1],
            "summary": {
                "filled_entries": 100, "filled_exits": 100, "f5_locked_events": 20,
                "total_notional_rmb": 2_000_000.0, "pure_t0_net_pnl_rmb": 100.0,
                "cum_stock_fees_rmb": 680.0, "sellable_inventory_insufficiency_rate": 0.25,
            },
        }
    }
    pm_wor = _extract_physical_metrics_for_gate(w4_bad, w3_base)
    assert pm_wor["f5_improved_vs_baseline"] is False
    assert pm_wor["core_physical_mechanism_improved"] is False
    assert pm_wor["core_physical_mechanism_worsened"] is True


def test_obs1_obs5_obs7_unlock_unknown_rev_and_bundle_binding_rejected(tmp_path: Path) -> None:
    from research.t0_wave4_joint_oof.orchestrator import execute_wave4_stage, verify_v4_and_unlock_step4b

    if not (RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json").is_file():
        pytest.skip("local runtime root unavailable")

    s_in = tmp_path / "in"
    s_out = tmp_path / "out"
    s_in.mkdir()
    s_out.mkdir()
    for fn in ("trial_ledger_xshe_wave3.json", "trial_ledger_xshg_wave3.json"):
        (s_in / fn).write_bytes((RUNTIME_ROOT / "wave3-joint-oof-verdict" / fn).read_bytes())
    (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(json.dumps({
        "git_revision": "unknown", "passed": True, "oof_days_touched": 0,
        "warmup_capital_curves_passed": True,
        "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
        "ledger_summary": {"max_conservation_err_rmb": 1e-10},
        "cgroup_component_memory_admission": {"shmem_bytes": 4 * 1024 ** 3, "peak_anon_bytes": 4 * 1024 ** 3},
    }), encoding="utf-8")
    (s_out / "real_warmup117d_w4_capital_curves.json").write_text(json.dumps({
        "passed": True, "oof_days_touched": 0, "n_days": 117, "max_conservation_err_rmb": 1e-10,
    }), encoding="utf-8")
    (s_out / "wenjie_w4_phase_a_w3_warmup_parity_receipt.json").write_text(json.dumps({
        "passed": True, "oof_days_touched": 0, "max_conservation_err_rmb": 1e-10,
        "max_abs_pure_t0_bp_diff": 0.001, "max_abs_curve_b_bp_diff": 0.001,
    }), encoding="utf-8")
    res_unk = verify_v4_and_unlock_step4b(
        inputs_dir=s_in, out_dir=s_out,
        git_status_fn=lambda: "", git_head_fn=lambda: "abc123",
    )
    assert res_unk["step4b_unlocked"] is False
    assert res_unk["checks"]["zero_git_diff"]["passed"] is False

    # Step 4.B 若存在未解锁回执则必须拒止
    in_b, out_b, d_b = _stage_mock_step4b_env(tmp_path, "unlock_gate")
    (out_b / "v4_deterministic_unlock_receipt.json").write_text(
        json.dumps({"step4b_unlocked": False, "git_revision": "rev_x"}), encoding="utf-8"
    )
    with pytest.raises(PermissionError):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=in_b, out_dir=out_b, workers=1, threads_per_worker=1,
            git_revision="rev_x", authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=d_b,
        )


def test_corp_actions_and_monthly_rebalance_exact_share_and_side_conservation() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import CandidateSignal, SECOND, _offset

    def _mk_sig(
        *,
        date: str,
        code: str,
        side: str,
        f5_settle_date: str,
        f5_settle_px: float,
        suggested_rmb: float = 20_000.0,
    ) -> CandidateSignal:
        t_dec = 10 * 3600 * SECOND
        return CandidateSignal(
            date=date,
            decision_at_ns=t_dec,
            info_available_at_ns=t_dec,
            exit_at_ns=t_dec + 1800 * SECOND,
            horizon_tag="30m",
            code=code,
            market="XSHE",
            board="00",
            pool_slice="CSI1000",
            regime_source="grid18",
            side=side,
            resid_edge_bp=25.0,
            resid_edge_lcb_bp=25.0,
            beta_h=1.0,
            beta_20d_mkt=1.0,
            mkt_drift_bp=0.0,
            mkt_drift_lcb_bp=0.0,
            mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=25.0,
            exec_mode="ioc_sweep",
            cost_est_bp=5.0,
            cost_ucb_bp=5.0,
            net_edge_lcb_bp=20.0,
            prior_20d_3m_turnover_med_rmb=10_000_000.0,
            pre_opp_l2_depth_rmb=10_000_000.0,
            suggested_order_rmb=suggested_rmb,
            ref_price=10.0,
            entry_exec_px=10.0,
            exit_exec_px=10.0,
            order_limit_px=(10.20 if side == "buy" else 9.80),
            exit_ref_price=f5_settle_px,
            is_exit_f5_locked=True,
            f5_settle_date=f5_settle_date,
            f5_settle_clock_ns=10 * 3600 * SECOND,
            f5_settle_px=f5_settle_px,
        )

    # (i) 非整数 share_mult=1.0106 + 现金分红下同时承载 F5 买先/卖先跨夜腿、欠配股、多空零股残余
    codes5 = ("000001", "000002", "000003", "000004", "000005")
    ld = DynamicT1RelayLedger(
        current_date="2024-06-24",
        initial_equity_rmb=530_000.0,
        initial_free_cash_rmb=30_000.0,
        initial_settled_shares={c: 10_000 for c in codes5},
        initial_marks={c: 10.0 for c in codes5},
        limit_up_prices={c: 11.0 for c in codes5},
        limit_down_prices={c: 9.0 for c in codes5},
        code_boards={c: "00" for c in codes5},
    )
    t_pre = _offset("2024-06-24") + (9 * 3600 + 35 * 60) * SECOND
    ok, rsn = ld.submit_buy_first_entry(
        order_id="rb_b_e", leg_id="rb_b_l", code="000004", qty=200,
        order_limit_px=10.20, t_decision_ns=t_pre, t_order_send_ns=t_pre + 1_000_000,
    )
    assert ok, rsn
    ld.on_buy_first_entry_fill(
        FillEvent(
            order_id="rb_b_e", leg_role="buy_first_entry", code="000004", side="buy",
            t_order_send_ns=t_pre + 1_000_000, t_fill_exch_ns=t_pre + 2_000_000,
            t_ack_ns=t_pre + 52_000_000, filled_shares=137, fill_px=10.0, fee_rmb=0.0,
        )
    )
    ld.on_buy_first_entry_ack("rb_b_e", t_pre + 52_000_000)
    ok, rsn = ld.submit_buy_first_exit(order_id="rb_b_x", leg_id="rb_b_l", qty=100, t_order_send_ns=t_pre + 60 * SECOND)
    assert ok, rsn
    ld.on_buy_first_exit_fill(
        FillEvent(
            order_id="rb_b_x", leg_role="buy_first_exit", code="000004", side="sell",
            t_order_send_ns=t_pre + 60 * SECOND, t_fill_exch_ns=t_pre + 60 * SECOND + 1_000_000,
            t_ack_ns=t_pre + 60 * SECOND + 51_000_000, filled_shares=100, fill_px=10.0, fee_rmb=0.0,
        )
    )
    ld.on_buy_first_exit_ack("rb_b_x", t_pre + 60 * SECOND + 51_000_000)
    ld.route_odd_lot_residual_to_rebalance_pending("rb_b_l", 37, t_pre + 60 * SECOND + 51_000_000)

    ok, rsn = ld.submit_sell_first_entry(
        order_id="rb_s_e", leg_id="rb_s_l", code="000005", qty=200,
        order_limit_px=9.80, t_decision_ns=t_pre, t_order_send_ns=t_pre + 1_000_000,
    )
    assert ok, rsn
    ld.on_sell_first_entry_fill(
        FillEvent(
            order_id="rb_s_e", leg_role="sell_first_entry", code="000005", side="sell",
            t_order_send_ns=t_pre + 1_000_000, t_fill_exch_ns=t_pre + 2_000_000,
            t_ack_ns=t_pre + 52_000_000, filled_shares=137, fill_px=10.0, fee_rmb=0.0,
        )
    )
    ld.on_sell_first_entry_ack("rb_s_e", t_pre + 52_000_000)
    ok, rsn = ld.submit_sell_first_exit(order_id="rb_s_x", leg_id="rb_s_l", qty=100, t_order_send_ns=t_pre + 60 * SECOND)
    assert ok, rsn
    ld.on_sell_first_exit_fill(
        FillEvent(
            order_id="rb_s_x", leg_role="sell_first_exit", code="000005", side="buy",
            t_order_send_ns=t_pre + 60 * SECOND, t_fill_exch_ns=t_pre + 60 * SECOND + 1_000_000,
            t_ack_ns=t_pre + 60 * SECOND + 51_000_000, filled_shares=100, fill_px=10.0, fee_rmb=0.0,
        )
    )
    ld.on_sell_first_exit_ack("rb_s_x", t_pre + 60 * SECOND + 51_000_000)
    ld.route_odd_lot_residual_to_rebalance_pending("rb_s_l", 37, t_pre + 60 * SECOND + 51_000_000)

    dates4 = ["2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27"]
    sigs = [
        _mk_sig(date="2024-06-24", code="000001", side="buy", f5_settle_date="2024-06-27", f5_settle_px=10.15),
        _mk_sig(date="2024-06-24", code="000002", side="sell", f5_settle_date="2024-06-27", f5_settle_px=9.85),
        _mk_sig(date="2024-06-24", code="000003", side="sell", f5_settle_date="2024-06-25", f5_settle_px=28.0),
    ]
    res = ld.run_signal_stream(
        trading_dates=dates4,
        signals=sigs,
        daily_close_marks={
            "2024-06-24": {"000001": 10.05, "000002": 9.95, "000003": 10.20, "000004": 10.10, "000005": 9.90},
            "2024-06-25": {"000001": 10.10, "000002": 9.90, "000003": 10.40, "000004": 10.15, "000005": 9.85},
            "2024-06-26": {"000001": 10.00, "000002": 9.80, "000003": 10.30, "000004": 10.02, "000005": 9.75},
            "2024-06-27": {"000001": 10.18, "000002": 9.82, "000003": 10.25, "000004": 10.08, "000005": 9.70},
        },
        daily_limit_ups={d: {c: 11.0 for c in codes5} for d in dates4},
        daily_limit_downs={d: {c: 9.0 for c in codes5} for d in dates4},
        daily_corp_actions={
            "2024-06-26": {c: {"share_mult": 1.0106, "cash_div_per_share": 0.05} for c in codes5}
        },
        strict_audit_each_day=True,
    )
    assert ld.base_underweight_shares.get("000003", 0) > 0
    assert ld.rebalance_pending_shares.get("000004", 0) > 0
    assert ld.rebalance_pending_shares.get("000005", 0) < 0
    assert res["summary"]["corp_actions_applied_count"] == 5
    assert ld.assert_exact_spot_mv_audit() < 1e-6
    assert res["summary"]["max_conservation_err_rmb"] < 1e-6
    assert res["summary"]["four_column_reconciliation_err_rmb"] < 1e-6
    assert res["summary"]["account_total_four_col_reconciliation_err_rmb"] < 1e-6
    assert res["summary"]["by_side"]["d1_summary"]["side_reconciliation_err_rmb"] < 1e-6

    # 直接跨除权后显式调用 submit_buy_first_exit 不报预留股不足
    ld2 = DynamicT1RelayLedger(
        current_date="2024-06-24",
        initial_equity_rmb=130_000.0,
        initial_free_cash_rmb=30_000.0,
        initial_settled_shares={"000001": 10_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"},
    )
    t2 = _offset("2024-06-24") + 10 * 3600 * SECOND
    ok2, rsn2 = ld2.submit_buy_first_entry(
        order_id="b2", leg_id="l2", code="000001", qty=1_000,
        order_limit_px=10.20, t_decision_ns=t2, t_order_send_ns=t2 + 1_000_000,
    )
    assert ok2, rsn2
    ld2.on_buy_first_entry_fill(
        FillEvent(
            order_id="b2", leg_role="buy_first_entry", code="000001", side="buy",
            t_order_send_ns=t2 + 1_000_000, t_fill_exch_ns=t2 + 2_000_000,
            t_ack_ns=t2 + 52_000_000, filled_shares=1_000, fill_px=10.0, fee_rmb=0.9,
        )
    )
    ld2.on_buy_first_entry_ack("b2", t2 + 52_000_000)
    ld2.end_of_day_rollover(
        "2024-06-25",
        corp_actions={"000001": {"share_mult": 1.0106, "cash_div_per_share": 0.0}},
    )
    ok_ex, rsn_ex = ld2.submit_buy_first_exit(
        order_id="b2_x", leg_id="l2", t_order_send_ns=_offset("2024-06-25") + 10 * 3600 * SECOND,
    )
    assert (ok_ex, rsn_ex) == (True, "ok")
    assert ld2.assert_exact_spot_mv_audit() < 1e-6

    # 零现金诊断臂（free_cash_rmb + adj_cash < 0）在非整数复权 + 欠配股下保持四项守恒
    ld_zc = DynamicT1RelayLedger(
        current_date="2024-06-24",
        initial_equity_rmb=100_000.0,
        initial_free_cash_rmb=0.0,
        initial_settled_shares={"000001": 10_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"},
        sell_first_mode="locked_proceeds_no_relay",
    )
    t_zc = _offset("2024-06-24") + 10 * 3600 * SECOND
    ok_s, rsn_s = ld_zc.submit_sell_first_entry(
        order_id="zc_e", leg_id="zc_l", code="000001", qty=5_000,
        order_limit_px=9.80, t_decision_ns=t_zc, t_order_send_ns=t_zc + 1_000_000,
    )
    assert ok_s, rsn_s
    ld_zc.on_sell_first_entry_fill(
        FillEvent(
            order_id="zc_e", leg_role="sell_first_entry", code="000001", side="sell",
            t_order_send_ns=t_zc + 1_000_000, t_fill_exch_ns=t_zc + 2_000_000,
            t_ack_ns=t_zc + 52_000_000, filled_shares=5_000, fill_px=10.0, fee_rmb=0.0,
        )
    )
    ld_zc.on_sell_first_entry_ack("zc_e", t_zc + 52_000_000)
    ok_sx, rsn_sx = ld_zc.submit_sell_first_exit(
        order_id="zc_x", leg_id="zc_l", t_order_send_ns=t_zc + 60 * SECOND,
    )
    assert ok_sx, rsn_sx
    ld_zc.on_sell_first_exit_fill(
        FillEvent(
            order_id="zc_x", leg_role="sell_first_exit", code="000001", side="buy",
            t_order_send_ns=t_zc + 60 * SECOND, t_fill_exch_ns=t_zc + 60 * SECOND + 1_000_000,
            t_ack_ns=t_zc + 60 * SECOND + 51_000_000, filled_shares=5_000, fill_px=20.0, fee_rmb=0.0,
        )
    )
    ld_zc.on_sell_first_exit_ack("zc_x", t_zc + 60 * SECOND + 51_000_000)
    assert ld_zc.base_underweight_shares.get("000001", 0) > 0
    assert ld_zc.free_cash_rmb == 0.0
    ld_zc.end_of_day_rollover(
        "2024-06-25",
        corp_actions={"000001": {"share_mult": 1.0106, "cash_div_per_share": 0.0}},
    )
    assert ld_zc.assert_exact_spot_mv_audit() < 1e-6
    assert ld_zc.max_conservation_err_rmb < 1e-6
    assert ld_zc.get_by_side_breakdown(
        total_t0_excess_pnl_rmb=ld_zc.total_equity_net_rmb - ld_zc.initial_equity_rmb
    )["d1_summary"]["side_reconciliation_err_rmb"] < 1e-6

    # (ii) 自然月切换同日发生 2.0x 除权 + monthly_pit_rebalance（减持旧股 + 调入除权新股），零虚假 MTM 跳变
    ld_m = DynamicT1RelayLedger(
        current_date="2024-06-28",
        initial_equity_rmb=1_000_000.0,
        initial_free_cash_rmb=200_000.0,
        initial_settled_shares={"000001": 20_000, "000002": 40_000},
        initial_marks={"000001": 20.0, "000002": 10.0},
        limit_up_prices={"000001": 22.0, "000002": 11.0},
        limit_down_prices={"000001": 18.0, "000002": 9.0},
        code_boards={"000001": "00", "000002": "00", "000003": "00"},
    )
    res2 = ld_m.run_signal_stream(
        trading_dates=["2024-06-28", "2024-07-01"],
        signals=[],
        daily_close_marks={
            "2024-06-28": {"000001": 20.0, "000002": 10.0, "000003": 20.0},
            "2024-07-01": {"000001": 10.0, "000002": 10.0, "000003": 10.0},
        },
        daily_limit_ups={
            "2024-06-28": {"000001": 22.0, "000002": 11.0, "000003": 22.0},
            "2024-07-01": {"000001": 11.0, "000002": 11.0, "000003": 11.0},
        },
        daily_limit_downs={
            "2024-06-28": {"000001": 18.0, "000002": 9.0, "000003": 18.0},
            "2024-07-01": {"000001": 9.0, "000002": 9.0, "000003": 9.0},
        },
        daily_corp_actions={
            "2024-07-01": {
                "000001": {"share_mult": 2.0, "cash_div_per_share": 0.0},
                "000003": {"share_mult": 2.0, "cash_div_per_share": 0.0},
            }
        },
        monthly_pit_rebalance=True,
        monthly_target_weights_by_date={
            "2024-07-01": {"000001": 0.4, "000002": 0.2, "000003": 0.4}
        },
        strict_audit_each_day=True,
    )
    assert res2["summary"]["monthly_pit_rebalance_events"] == 1
    assert ld_m.settled_live_shares.get("000003", 0) > 0
    assert ld_m.last_mark_px["000003"] == pytest.approx(10.0)
    assert abs(res2["daily_records"][1]["day_total_pnl_rmb"]) < 1e-6
    assert abs(res2["daily_records"][1]["day_pure_t0_net_pnl_rmb"]) < 1e-6
    assert ld_m.assert_exact_spot_mv_audit() < 1e-6
    assert res2["summary"]["max_conservation_err_rmb"] < 1e-6
    assert res2["summary"]["four_column_reconciliation_err_rmb"] < 1e-6
    assert res2["summary"]["account_total_four_col_reconciliation_err_rmb"] < 1e-6
    assert res2["summary"]["by_side"]["d1_summary"]["side_reconciliation_err_rmb"] < 1e-6

    # (iii) 窗口末日右截尾未开板 F5 锁死腿（f5_settle_date/clock_ns/px 全为 None）保持锁仓盯市且四项对账闭合；半残缺事件仍硬拒
    ld_u = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=250_000.0,
        initial_free_cash_rmb=50_000.0,
        initial_settled_shares={"000001": 10_000, "000002": 10_000},
        initial_marks={"000001": 10.0, "000002": 10.0},
        limit_up_prices={"000001": 11.0, "000002": 11.0},
        limit_down_prices={"000001": 9.0, "000002": 9.0},
        code_boards={"000001": "00", "000002": "00"},
    )
    t_dec_u = 10 * 3600 * SECOND
    sigs_u = [
        CandidateSignal(
            date="2024-06-27",
            decision_at_ns=t_dec_u,
            info_available_at_ns=t_dec_u,
            exit_at_ns=t_dec_u + 1800 * SECOND,
            horizon_tag="30m",
            code=c,
            market="XSHE",
            board="00",
            pool_slice="CSI1000",
            regime_source="grid18",
            side=sd,
            resid_edge_bp=25.0,
            resid_edge_lcb_bp=25.0,
            beta_h=1.0,
            beta_20d_mkt=1.0,
            mkt_drift_bp=0.0,
            mkt_drift_lcb_bp=0.0,
            mkt_drift_ucb_bp=0.0,
            gross_edge_lcb_bp=25.0,
            exec_mode="ioc_sweep",
            cost_est_bp=5.0,
            cost_ucb_bp=5.0,
            net_edge_lcb_bp=20.0,
            prior_20d_3m_turnover_med_rmb=10_000_000.0,
            pre_opp_l2_depth_rmb=10_000_000.0,
            suggested_order_rmb=20_000.0,
            ref_price=10.0,
            entry_exec_px=10.0,
            exit_exec_px=10.0,
            order_limit_px=(10.20 if sd == "buy" else 9.80),
            exit_ref_price=10.0,
            is_exit_f5_locked=True,
            f5_settle_date=None,
            f5_settle_clock_ns=None,
            f5_settle_px=None,
        )
        for c, sd in (("000001", "buy"), ("000002", "sell"))
    ]
    res3 = ld_u.run_signal_stream(
        trading_dates=["2024-06-27"],
        signals=sigs_u,
        daily_close_marks={"2024-06-27": {"000001": 9.0, "000002": 11.0}},
        daily_limit_ups={"2024-06-27": {"000001": 11.0, "000002": 11.0}},
        daily_limit_downs={"2024-06-27": {"000001": 9.0, "000002": 9.0}},
        strict_audit_each_day=True,
    )
    assert res3["summary"]["unresolved_open_legs"] == 2
    assert res3["summary"]["f5_locked_events"] == 2
    assert ld_u.assert_exact_spot_mv_audit() < 1e-6
    assert res3["summary"]["max_conservation_err_rmb"] < 1e-6
    assert res3["summary"]["four_column_reconciliation_err_rmb"] < 1e-6
    assert res3["summary"]["account_total_four_col_reconciliation_err_rmb"] < 1e-6
    assert res3["summary"]["by_side"]["d1_summary"]["side_reconciliation_err_rmb"] < 1e-6

    with pytest.raises(ValueError, match="F5 锁死事件必须提供"):
        FillEvent(
            order_id="bad_f5",
            leg_role="buy_first_exit",
            code="000001",
            side="sell",
            t_order_send_ns=t_dec_u,
            t_fill_exch_ns=t_dec_u + 1_000_000,
            t_ack_ns=t_dec_u + 51_000_000,
            filled_shares=0,
            fill_px=0.0,
            fee_rmb=0.0,
            is_f5_locked=True,
            f5_settle_date="2024-06-28",
            f5_settle_clock_ns=None,
            f5_settle_px=10.0,
        )
