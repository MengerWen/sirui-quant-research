"""波次 4 连续化引擎全量正反例单测（覆盖 AC1-AC5、W4-P1..W4-P19 与契约守门）。"""
from __future__ import annotations

import io
import json
from pathlib import Path
import pickle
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

    q_cap = solve_optimal_order_shares_q_star(
        board="688", side="buy", ref_price=2000.0, limit_down_px=1600.0, limit_up_px=2400.0,
        gross_edge_lcb_bp=50.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=10_000_000.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
        free_cash_rmb=5_000_000.0, phi=0.70,
    )
    assert q_cap.q_star == 0 and q_cap.reason == "below_star_200_min_lot"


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
    assert gate["hypothesis_family_renamed"] is True
    assert gate["reset_counter_on_rename"] is False
    assert gate["global_consecutive_nonpositive_waves_after"] == 2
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
