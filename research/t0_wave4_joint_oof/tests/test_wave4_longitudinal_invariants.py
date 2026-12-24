"""波次 4 路线 A P0 跨模块纵向穿透不变量单测（V1，纯本地零 SQL / 零 SSH / 零 OOF）。

覆盖 6 类跨模块纵向不变量：
1. 共享成交/目标计价函数 evaluate_q_execution_and_objective 与 DynamicT1RelayLedger 实结
   FillEvent PnL 逐项相等（< 1e-9 RMB），且 Π(q) 在合法股数网格（含跨标定额度拐点）上严格凹；
2. 彻底根除 7 万元/10 万元隐形死上限（大盘股与科创板 >350 元高价股放宽至 1,000,000 RMB）、
   book.json 深度代理按成交额比例放缩无 400k 封顶、Snap v3 pre_d10_* 优先、分段保守混合平仓、
   以及 P1-B v2 分层 phi JSON 加载与 v1 回退；
3. 同刻 10 只好票共享 300,000 RMB 现金时注水分配 q*(Λ_t) 满足 Λ_t > 0、资金硬顶、
   KKT 一手离散等边际收益条件、十项权益守恒 < 1e-7 RMB、拒单数显著低于关闭态，
   且默认 enable_w4_waterfilling_q_star=False 保持波次 3 行为一致；
4. 统一人民币 Bellman 净延续价值方程 ΔV_RMB(t, h) 消除 p_hazard=0.15 硬悬崖
   （p_lock=0.14 叠加 400bp 尾损平滑逃生）、随 (c_sweep - c_maker) 严格单调、
   waiting_option_buffer_rmb 迟滞抗抖、拒收非零沉没成本；
5. Snap v3 防守型唤醒位掩码（0x38）禁开新仓且不混入进攻入场训练样本但驱动 Bellman 逃生、
   1m 移出开仓期限池（对称 6 档）、合成 60 列 Snap v3 Parquet 经 load_market_panel_compact
   加载且 entry_next_d10_* 绝不进入 X、300k/300k 速度门 scale==1.0、CLI phase-a-mem-point-90d；
6. Step 4.B 崩溃重入启动锁（同版本续跑、异版本拒绝、已落定拒绝）与原子提交前注入崩溃
   保障 trial_ledger_*_wave4.json 零落盘、.tmp 零残留、波次 3 8/3 完整保留。
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import pickle
import subprocess
import sys
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.eval_kernel import CausalLeakageError
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FillEvent,
    INITIAL_EQUITY_RMB,
    W4ConcaveSizingSpec,
)
from research.t0_relay_ledger.portfolio_templates import BookSliceImpactModel
from research.t0_track_b.panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    ETF_159_LEAD_COLS,
    FLAG_BOOK_VALID,
    HORIZON_NAMES_V2,
)
from research.t0_wave1_xshg.panel_schema import CAUSAL_SNAPSHOT_FEATURE_COLS
from research.t0_wave3_joint_oof.data_loader import (
    S3_XSHG_SNAP_V3,
    SNAP_V3_POST_ENTRY_FORBIDDEN_FEATURE_COLS,
    assert_no_post_entry_depth_leakage,
    load_market_panel_compact,
)
from research.t0_wave3_joint_oof.data_loader import MarketPanelBundle
from research.t0_wave3_synth.split_regime_lgbm import build_default_feature_registry
from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
from research.t0_wave4_joint_oof.continuous_sizing import (
    DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB,
    DEFAULT_CALIBRATED_MAKER_CAP_V2_RMB,
    EXEC_COST_PHI_V2_FILENAME,
    MAX_ENTRY_SWEEP_NOTIONAL_RMB,
    classify_flow_regime,
    evaluate_q_execution_and_objective,
    extract_book_impact_curve,
    load_exec_cost_and_phi_table,
    solve_optimal_order_shares_q_star,
)
from research.t0_wave4_joint_oof.decay_curve_engine import (
    WAVE4_ENTRY_HORIZONS,
    WAVE4_HORIZONS,
)
from research.t0_wave4_joint_oof.orchestrator import (
    _build_signals_from_predictions,
    _build_trajectory_index_for_side,
    _compute_causal_prior_depth_proxy,
    _resolve_bundle_exit_key,
    compute_step4b_full_pipeline_projection,
    execute_wave4_stage,
)
from research.t0_wave4_joint_oof.stopping_and_replacement import (
    HORIZON_MINUTES_GRID,
    StoppingAndReplacementConfig,
    evaluate_bellman_continuation_rmb,
    is_defensive_only_wakeup,
)

RUNTIME_ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222")
BOOK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"
V1_COST_PATH = RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json"


def _make_panel_bundle(
    *,
    market: str = "XSHE",
    dates: tuple[str, ...] = ("2024-06-24",),
    codes: tuple[str, ...] = ("000001",),
    board_ids: tuple[int, ...] = (2,),
    decision_ns_list: tuple[int, ...] = (36_000_000_000_000,),
    trigger_kinds: tuple[int, ...] = (0,),
    ref_px: float = 10.0,
    pre_d10_ask_rmb: np.ndarray | None = None,
    pre_d10_bid_rmb: np.ndarray | None = None,
    entry_next_d10_ask_rmb: np.ndarray | None = None,
    entry_next_d10_bid_rmb: np.ndarray | None = None,
    horizons: tuple[str, ...] = WAVE4_HORIZONS,
) -> MarketPanelBundle:
    n_rows = len(codes) * len(dates) * len(decision_ns_list)
    day_idx = np.repeat(np.arange(len(dates), dtype=np.int32), len(codes) * len(decision_ns_list))
    cid = np.tile(np.repeat(np.arange(len(codes), dtype=np.int32), len(decision_ns_list)), len(dates))
    bcode = np.asarray([board_ids[int(c)] for c in cid], dtype=np.uint8)
    dec_ns = np.tile(np.asarray(decision_ns_list, dtype=np.int64), len(dates) * len(codes))
    tk = np.tile(np.asarray(trigger_kinds, dtype=np.uint8), len(dates) * len(codes))
    pb = np.full(n_rows, ref_px - 0.01, dtype=np.float32)
    pa_q = np.full(n_rows, ref_px + 0.01, dtype=np.float32)
    ex_map: dict[str, dict[str, np.ndarray]] = {}
    for h in horizons:
        dur_s = {"3m": 180, "5m": 300, "15m": 900, "30m": 1800, "60m": 3600, "session_end": 7200}.get(h, 900)
        ex_map[h] = {
            "bid1": np.full(n_rows, ref_px + 0.03, dtype=np.float32),
            "ask1": np.full(n_rows, ref_px + 0.05, dtype=np.float32),
            "vwap_1m": np.full(n_rows, ref_px + 0.04, dtype=np.float32),
            "next_bid1": np.full(n_rows, ref_px + 0.03, dtype=np.float32),
            "next_ask1": np.full(n_rows, ref_px + 0.05, dtype=np.float32),
            "buy_locked": np.zeros(n_rows, dtype=bool),
            "sell_locked": np.zeros(n_rows, dtype=bool),
            "exit_at_ns": dec_ns + dur_s * 1_000_000_000,
        }
    return MarketPanelBundle(
        market=market,
        dates=dates,
        feature_names=("f0", "f1"),
        X=np.zeros((n_rows, 2), dtype=np.float32),
        l2_valid_mask=np.ones(n_rows, dtype=np.float32),
        day_idx=day_idx,
        code_id=cid,
        codes_vocab=codes,
        board_code=bcode,
        slot_id=np.zeros(n_rows, dtype=np.uint8),
        trigger_kind=tk,
        decision_at_ns=dec_ns,
        state_flags=np.full(n_rows, FLAG_BOOK_VALID, dtype=np.uint8),
        pre_bid1=pb,
        pre_ask1=pa_q,
        last_price=np.full(n_rows, ref_px, dtype=np.float32),
        turnover_1m_rmb=np.full(n_rows, 5_000_000.0, dtype=np.float32),
        turnover_3m_rmb=np.full(n_rows, 15_000_000.0, dtype=np.float32),
        entry_1m_vwap=np.full(n_rows, ref_px + 0.01, dtype=np.float32),
        entry_1m_volume=np.full(n_rows, 100_000.0, dtype=np.float32),
        entry_next_snap_bid1=pb.copy(),
        entry_next_snap_ask1=pa_q.copy(),
        entry_buy_sweep_extra_bp=np.zeros(n_rows, dtype=np.float32),
        entry_sell_sweep_extra_bp=np.zeros(n_rows, dtype=np.float32),
        spread_bp=np.full(n_rows, 10.0, dtype=np.float32),
        snap_l10_imb=np.zeros(n_rows, dtype=np.float32),
        snap_flow_signed_15s=np.full(n_rows, 1000.0, dtype=np.float32),
        snap_flow_signed_60s=np.full(n_rows, 1000.0, dtype=np.float32),
        snap_book_slope_buy=np.ones(n_rows, dtype=np.float32),
        snap_book_slope_sell=np.ones(n_rows, dtype=np.float32),
        dist_to_limit_up_bp=np.full(n_rows, 500.0, dtype=np.float32),
        dist_to_limit_down_bp=np.full(n_rows, 500.0, dtype=np.float32),
        beta_20d_mkt=np.ones(n_rows, dtype=np.float32),
        beta_h_by_horizon={h: np.ones(n_rows, dtype=np.float32) for h in horizons},
        exit_data_by_horizon=ex_map,
        daily_close_marks={d: {c: ref_px for c in codes} for d in dates},
        daily_turnover_3m={d: {c: 15_000_000.0 for c in codes} for d in dates},
        daily_vol_bp={d: {c: 20.0 for c in codes} for d in dates},
        daily_depth_proxy_rmb={d: {c: 1_500_000.0 for c in codes} for d in dates},
        pre_d10_ask_rmb=pre_d10_ask_rmb,
        pre_d10_bid_rmb=pre_d10_bid_rmb,
        entry_next_d10_ask_rmb=entry_next_d10_ask_rmb,
        entry_next_d10_bid_rmb=entry_next_d10_bid_rmb,
    )


def _parquet_bytes(tbl: pa.Table) -> bytes:
    buf = io.BytesIO()
    pq.write_table(tbl, buf)
    return buf.getvalue()


# =============================================================================
# ① 共享成交/目标计价函数与账簿 FillEvent PnL 逐项相等 + Π(q) 严格凹性
# =============================================================================

@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("qty", [1_000, 10_000, 25_000])
def test_inv1_shared_pricing_matches_ledger_fill_pnl_and_strict_concavity(
    side: str,
    qty: int,
) -> None:
    """目标函数入场/分段平仓冲击、费用与 DynamicT1RelayLedger 实结 FillEvent PnL 误差 < 1e-9 RMB。"""
    cap_rmb = 100_000.0
    ref_px = 20.0
    entry_base = 20.01 if side == "buy" else 19.99
    exit_base = 20.12 if side == "buy" else 19.88
    spec = W4ConcaveSizingSpec(
        board="00",
        side=side,
        ref_price=ref_px,
        limit_down_px=18.0,
        limit_up_px=22.0,
        gross_edge_lcb_bp=55.0,
        horizon_minutes=15.0,
        d10_opp_rmb=3_000_000.0,
        prior_20d_3m_turnover_med_rmb=20_000_000.0,
        phi=0.80,
        base_half_spread_bp=5.0,
        calibrated_maker_cap_rmb=cap_rmb,
        max_entry_notional_rmb=MAX_ENTRY_SWEEP_NOTIONAL_RMB,
        edge_is_base_spread_net=True,
        entry_base_px=entry_base,
        realized_exit_base_px=exit_base,
        book_entry_curve_xs=(0.0, 50_000.0, 200_000.0, 1_000_000.0),
        book_entry_curve_ys=(5.0, 6.5, 10.0, 24.0),
        book_exit_curve_xs=(0.0, 50_000.0, 200_000.0, 1_000_000.0),
        book_exit_curve_ys=(5.0, 7.0, 13.0, 32.0),
        maker_exit_curve_xs=(0.0, 50_000.0, 100_000.0),
        maker_exit_curve_ys=(5.0, 5.5, 6.5),
    )
    ev = evaluate_q_execution_and_objective(spec=spec, qty=qty, exit_base_px=exit_base)
    if qty * ref_px <= cap_rmb:
        assert ev.exit_taker_excess_impact_rmb == 0.0
    else:
        assert ev.exit_taker_excess_impact_rmb > 0.0

    t0 = 10 * 3600 * 1_000_000_000
    sig = CandidateSignal(
        date="2024-06-27",
        decision_at_ns=t0,
        info_available_at_ns=t0 - 1_000_000_000,
        exit_at_ns=t0 + 900_000_000_000,
        horizon_tag="15m",
        code="000001",
        market="XSHE",
        board="00",
        pool_slice="CSI300",
        regime_source="grid18",
        side=side,
        resid_edge_bp=55.0,
        resid_edge_lcb_bp=55.0,
        beta_h=1.0,
        beta_20d_mkt=1.0,
        mkt_drift_bp=0.0,
        mkt_drift_lcb_bp=0.0,
        mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=55.0,
        exec_mode="ioc_sweep",
        cost_est_bp=12.0,
        cost_ucb_bp=12.0,
        net_edge_lcb_bp=43.0,
        prior_20d_3m_turnover_med_rmb=20_000_000.0,
        pre_opp_l2_depth_rmb=3_000_000.0,
        suggested_order_rmb=float(qty) * ref_px,
        ref_price=ref_px,
        entry_exec_px=ev.entry_exec_px,
        exit_exec_px=ev.exit_exec_px,
        exit_ref_price=ev.exit_exec_px,
        order_limit_px=ev.price_cage_limit_px,
        w4_sizing_spec=spec,
    )
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=10_000_000.0,
        initial_free_cash_rmb=8_000_000.0,
        initial_settled_shares={"000001": 100_000},
        initial_marks={"000001": ref_px},
        limit_up_prices={"000001": 22.0},
        limit_down_prices={"000001": 18.0},
        code_boards={"000001": "00"},
    )
    # 用固定 qty 精确比对（避免 cash 约束缩减股数）
    if side == "buy":
        ok_e, rsn_e = ledger.submit_buy_first_entry(
            order_id="e1", leg_id="l1", code="000001", qty=qty,
            order_limit_px=ev.price_cage_limit_px, t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
        )
        assert ok_e, rsn_e
        ledger.on_buy_first_entry_fill(
            FillEvent(
                order_id="e1", leg_role="buy_first_entry", code="000001", side="buy",
                t_order_send_ns=t0 + 1_000_000, t_fill_exch_ns=t0 + 2_000_000, t_ack_ns=t0 + 52_000_000,
                filled_shares=qty, fill_px=ev.entry_exec_px, fee_rmb=qty * ev.entry_exec_px * DEFAULT_BUY_FEE_RATE,
            )
        )
        ledger.on_buy_first_entry_ack("e1", t0 + 52_000_000)
        ok_x, rsn_x = ledger.submit_buy_first_exit(order_id="x1", leg_id="l1", qty=qty, t_order_send_ns=t0 + 900_000_000_000)
        assert ok_x, rsn_x
        ledger.on_buy_first_exit_fill(
            FillEvent(
                order_id="x1", leg_role="buy_first_exit", code="000001", side="sell",
                t_order_send_ns=t0 + 900_000_000_000, t_fill_exch_ns=t0 + 900_001_000_000, t_ack_ns=t0 + 900_051_000_000,
                filled_shares=qty, fill_px=ev.exit_exec_px, fee_rmb=qty * ev.exit_exec_px * DEFAULT_SELL_FEE_RATE,
            )
        )
        ledger.on_buy_first_exit_ack("x1", t0 + 900_051_000_000)
    else:
        ok_e, rsn_e = ledger.submit_sell_first_entry(
            order_id="e1", leg_id="l1", code="000001", qty=qty,
            order_limit_px=ev.price_cage_limit_px, t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
        )
        assert ok_e, rsn_e
        ledger.on_sell_first_entry_fill(
            FillEvent(
                order_id="e1", leg_role="sell_first_entry", code="000001", side="sell",
                t_order_send_ns=t0 + 1_000_000, t_fill_exch_ns=t0 + 2_000_000, t_ack_ns=t0 + 52_000_000,
                filled_shares=qty, fill_px=ev.entry_exec_px, fee_rmb=qty * ev.entry_exec_px * DEFAULT_SELL_FEE_RATE,
            )
        )
        ledger.on_sell_first_entry_ack("e1", t0 + 52_000_000)
        ok_x, rsn_x = ledger.submit_sell_first_exit(order_id="x1", leg_id="l1", qty=qty, t_order_send_ns=t0 + 900_000_000_000)
        assert ok_x, rsn_x
        ledger.on_sell_first_exit_fill(
            FillEvent(
                order_id="x1", leg_role="sell_first_exit", code="000001", side="buy",
                t_order_send_ns=t0 + 900_000_000_000, t_fill_exch_ns=t0 + 900_001_000_000, t_ack_ns=t0 + 900_051_000_000,
                filled_shares=qty, fill_px=ev.exit_exec_px, fee_rmb=qty * ev.exit_exec_px * DEFAULT_BUY_FEE_RATE,
            )
        )
        ledger.on_sell_first_exit_ack("x1", t0 + 900_051_000_000)

    realized_net_pnl = float(ledger.snapshot().total_equity_net_rmb) - 10_000_000.0
    assert abs(realized_net_pnl - ev.expected_net_pnl_rmb) < 1e-9
    assert abs(float(ledger.cum_fees_rmb) - ev.total_fee_rmb) < 1e-9
    assert float(ledger.snapshot().conservation_err_rmb) < EQUITY_CONSERVATION_TOL_RMB

    # 同时验证 Π(q) 跨 cap 拐点严格凹（二阶差分 < 0）
    qs = list(range(1_000, 20_001, 1_000))
    pis = [evaluate_q_execution_and_objective(spec=spec, qty=q, exit_base_px=exit_base).objective_rmb for q in qs]
    second_diffs = np.diff(pis, n=2)
    assert np.all(second_diffs < 0.0), f"Π(q) 非严格凹: max_d2={np.max(second_diffs)}"


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_inv1b_waterfilling_stream_matches_shared_pricing_exact(side: str) -> None:
    """端到端 run_signal_stream(enable_w4_waterfilling_q_star=True) 实结净利/费用与共享计价函数误差 < 1e-9 RMB。"""
    ref_px = 20.0
    entry_base = 20.01 if side == "buy" else 19.99
    exit_base = 20.14 if side == "buy" else 19.86
    spec = W4ConcaveSizingSpec(
        board="00",
        side=side,
        ref_price=ref_px,
        limit_down_px=18.0,
        limit_up_px=22.0,
        gross_edge_lcb_bp=65.0,
        horizon_minutes=15.0,
        d10_opp_rmb=3_000_000.0,
        prior_20d_3m_turnover_med_rmb=20_000_000.0,
        phi=0.80,
        base_half_spread_bp=5.0,
        calibrated_maker_cap_rmb=100_000.0,
        max_entry_notional_rmb=MAX_ENTRY_SWEEP_NOTIONAL_RMB,
        edge_is_base_spread_net=True,
        entry_base_px=entry_base,
        realized_exit_base_px=exit_base,
        book_entry_curve_xs=(0.0, 50_000.0, 200_000.0, 1_000_000.0),
        book_entry_curve_ys=(5.0, 6.5, 10.0, 24.0),
        book_exit_curve_xs=(0.0, 50_000.0, 200_000.0, 1_000_000.0),
        book_exit_curve_ys=(5.0, 7.0, 13.0, 32.0),
        maker_exit_curve_xs=(0.0, 50_000.0, 100_000.0),
        maker_exit_curve_ys=(5.0, 5.5, 6.5),
    )
    from research.t0_wave4_joint_oof.continuous_sizing import solve_batch_waterfilling_q_star

    wf = solve_batch_waterfilling_q_star(
        candidates=[{"spec": spec, "code": "000001", "uncommitted_sellable_shares": 100_000}],
        avail_purchasing_power_rmb=8_000_000.0,
    )
    q_star = int(wf["allocations"][0]["q_star"])
    assert q_star > 0
    ev = evaluate_q_execution_and_objective(spec=spec, qty=q_star, exit_base_px=exit_base)

    t0 = 10 * 3600 * 1_000_000_000
    sig = CandidateSignal(
        date="2024-06-27",
        decision_at_ns=t0,
        info_available_at_ns=t0 - 1_000_000_000,
        exit_at_ns=t0 + 900_000_000_000,
        horizon_tag="15m",
        code="000001",
        market="XSHE",
        board="00",
        pool_slice="CSI300",
        regime_source="grid18",
        side=side,
        resid_edge_bp=65.0,
        resid_edge_lcb_bp=65.0,
        beta_h=1.0,
        beta_20d_mkt=1.0,
        mkt_drift_bp=0.0,
        mkt_drift_lcb_bp=0.0,
        mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=65.0,
        exec_mode="ioc_sweep",
        cost_est_bp=12.0,
        cost_ucb_bp=12.0,
        net_edge_lcb_bp=53.0,
        prior_20d_3m_turnover_med_rmb=20_000_000.0,
        pre_opp_l2_depth_rmb=3_000_000.0,
        suggested_order_rmb=float(q_star) * ref_px,
        ref_price=ref_px,
        entry_exec_px=ev.entry_exec_px,
        exit_exec_px=ev.exit_exec_px,
        exit_ref_price=ev.exit_exec_px,
        order_limit_px=ev.price_cage_limit_px,
        w4_sizing_spec=spec,
    )
    ld = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=10_000_000.0,
        initial_free_cash_rmb=8_000_000.0,
        initial_settled_shares={"000001": 100_000},
        initial_marks={"000001": ref_px},
        limit_up_prices={"000001": 22.0},
        limit_down_prices={"000001": 18.0},
        code_boards={"000001": "00"},
    )
    res = ld.run_signal_stream(
        trading_dates=["2024-06-27"],
        signals=[sig],
        daily_close_marks={"2024-06-27": {"000001": ref_px}},
        target_ticket_rmb=None,
        min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_waterfilling_q_star=True,
    )
    sm = res["summary"]
    assert sm["filled_entries"] == 1
    assert abs(float(sm["pure_t0_net_pnl_rmb"]) - ev.expected_net_pnl_rmb) < 1e-9
    assert abs(float(ld.cum_fees_rmb) - ev.total_fee_rmb) < 1e-9
    assert float(sm["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB


# =============================================================================
# ② 根除 7 万元死上限 + 分层 phi v2/v1 回退 + 分段保守混合平仓
# =============================================================================

def test_inv2_no_70k_dead_cap_stratified_phi_and_piecewise_exit(tmp_path: Path) -> None:
    if not BOOK_JSON_PATH.is_file():
        pytest.skip("book.json unavailable locally")
    book_doc = json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))
    book_model = BookSliceImpactModel(book_doc)

    # 1) book.json 深度代理无 400k 硬封顶，且曲线直达 1,000,000 RMB
    grp_d10_big = book_model.lookup_group_d10_depth_proxy_rmb(
        market="XSHG", board="60", native_pool="csi300",
        clock_ns=36_000_000_000_000, side="buy", slice_name="CSI300",
    )
    assert grp_d10_big > 400_000.0
    ent_curve = extract_book_impact_curve(
        book_model, market="XSHG", board="688", native_pool="csi300",
        clock_ns=36_000_000_000_000, side="buy", ref_price=420.0, slice_name="CSI300",
    )
    assert ent_curve is not None and float(ent_curve[0][-1]) >= 1_000_000.0

    # 2) _compute_causal_prior_depth_proxy 默认不封顶 400k
    pd_mat = _compute_causal_prior_depth_proxy(
        ("2024-06-24", "2024-06-25"),
        {"2024-06-24": {"688001": 2_500_000.0}},
        {"2024-06-24": {"688001": 6_000_000.0}},
        ("688001",),
        cap_at_400k=False,
    )
    assert float(pd_mat[1, 0]) == pytest.approx(2_500_000.0)

    # 3) 构造 P1-B v2 分层 phi JSON 并验查表 / fallback / 300k cap / 预热防火墙
    v2_doc = {
        "schema": "t0fp.track_b.asymmetric_exec_cost_and_phi_table.v2",
        "max_calibration_date": "2024-06-28",
        "oof_days_touched": 0,
        "maker_exit_notional_buckets_rmb": [20000, 30000, 50000, 100000, 200000, 300000],
        "max_calibrated_maker_exit_notional_rmb": 300000.0,
        "stratified_phi_table": {
            "quantile": 0.2,
            "clip_range": [0.1, 1.0],
            "global_phi_p20": 0.62,
            "board_fallback": {"688": 0.78, "00": 0.68},
            "tercile_edges_by_board": {"688": [20.0, 40.0]},
            "cells": {
                "688__momentum_chase__high": 0.90,
                "688__contrarian_absorb__low": 0.55,
            },
        },
        "r7_by_ticket_rmb": {
            "50k": {"always_maker_cost_bp": 4.0},
            "100k": {"always_maker_cost_bp": 5.0},
            "200k": {"always_maker_cost_bp": 6.5},
            "300k": {"always_maker_cost_bp": 8.0},
        },
    }
    v2_p = tmp_path / EXEC_COST_PHI_V2_FILENAME
    v2_p.write_text(json.dumps(v2_doc), encoding="utf-8")
    tbl_v2 = load_exec_cost_and_phi_table(tmp_path, warmup_cutoff_date="2024-06-28")
    assert tbl_v2.is_v2 is True
    assert tbl_v2.max_calibrated_maker_exit_notional_rmb == pytest.approx(DEFAULT_CALIBRATED_MAKER_CAP_V2_RMB)
    assert classify_flow_regime("buy", 5.0) == "momentum_chase"
    assert classify_flow_regime("buy", -5.0) == "contrarian_absorb"
    assert tbl_v2.lookup_phi("688", "momentum_chase", signal_strength_abs=50.0) == pytest.approx(0.90)
    assert tbl_v2.lookup_phi("688", "contrarian_absorb", signal_strength_abs=10.0) == pytest.approx(0.55)
    assert tbl_v2.lookup_phi("688", "momentum_chase", signal_strength_abs=25.0) == pytest.approx(0.78)
    assert tbl_v2.lookup_phi("60", "momentum_chase", signal_strength_abs=25.0) == pytest.approx(0.62)

    # 预热期防火墙反例
    bad_v2 = tmp_path / "bad_v2.json"
    bad_doc = dict(v2_doc)
    bad_doc["oof_days_touched"] = 1
    bad_v2.write_text(json.dumps(bad_doc), encoding="utf-8")
    with pytest.raises(CausalLeakageError):
        load_exec_cost_and_phi_table(bad_v2, warmup_cutoff_date="2024-06-28")

    # 真实 v1 表回退（100k 上限）
    if V1_COST_PATH.is_file():
        tbl_v1 = load_exec_cost_and_phi_table(V1_COST_PATH, warmup_cutoff_date="2024-06-28")
        assert tbl_v1.is_v2 is False
        assert tbl_v1.max_calibrated_maker_exit_notional_rmb == pytest.approx(DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB)

    # 4) 科创板 >350 元高价股解除 7 万元暗上限，且超过 300k 标定额度严格分段走 Taker UCB
    maker_curve_v2 = tbl_v2.lookup_maker_exit_curve("XSHG", "688", "sell")
    ex_curve = extract_book_impact_curve(
        book_model, market="XSHG", board="688", native_pool="csi300",
        clock_ns=36_000_000_000_000, side="sell", ref_price=420.0, slice_name="CSI300",
    )
    q_star_hi = solve_optimal_order_shares_q_star(
        board="688", side="buy", ref_price=420.0, limit_down_px=336.0, limit_up_px=504.0,
        gross_edge_lcb_bp=65.0, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
        d10_opp_rmb=6_000_000.0, prior_20d_3m_turnover_med_rmb=20_000_000.0,
        phi=0.90, free_cash_rmb=5_000_000.0,
        book_entry_curve=ent_curve, book_exit_curve=ex_curve, maker_exit_curve=maker_curve_v2,
        calibrated_maker_cap_rmb=DEFAULT_CALIBRATED_MAKER_CAP_V2_RMB,
        max_entry_notional_rmb=MAX_ENTRY_SWEEP_NOTIONAL_RMB,
        edge_is_base_spread_net=True,
    )
    assert q_star_hi.q_star >= 200
    assert q_star_hi.planned_notional_rmb > 300_000.0
    assert q_star_hi.planned_notional_rmb <= 1_000_000.0 + 1e-6
    assert q_star_hi.exit_taker_excess_impact_rmb > 0.0

    # 5) _build_signals_from_predictions 优先读 Snap v3 pre_d10_ask_rmb，无 70k 死上限
    b_v3 = _make_panel_bundle(
        market="XSHG", codes=("688001",), board_ids=(1,), ref_px=420.0,
        pre_d10_ask_rmb=np.array([6_000_000.0], dtype=np.float32),
        pre_d10_bid_rmb=np.array([6_000_000.0], dtype=np.float32),
    )
    sigs_v3, _ = _build_signals_from_predictions(
        market="XSHG", side="buy", regime="grid18", test_rows=np.array([0]),
        bundle=b_v3,
        pred_entry_lcb_by_h={"15m": np.array([60.0])},
        pred_haz_by_h={"15m": np.array([0.01])},
        r7_by_market_board=tbl_v2.r7_by_market_board,
        lim_up={"2024-06-24": {"688001": 504.0}},
        lim_dn={"2024-06-24": {"688001": 336.0}},
        phi_val=0.70,
        exec_cost_phi_table=tbl_v2,
        book_model=book_model,
    )
    assert len(sigs_v3) == 1
    assert sigs_v3[0].pre_opp_l2_depth_rmb == pytest.approx(6_000_000.0)
    assert sigs_v3[0].suggested_order_rmb > 100_000.0
    assert sigs_v3[0].w4_sizing_spec is not None

    # 6) book.json 缺 Snap v3 pre_d10 时按 adv_3m / pool_med_adv_3m 线性放缩且无 400k 封顶
    b_scale = _make_panel_bundle(
        market="XSHG", codes=("600001", "600002"), board_ids=(0, 0), ref_px=20.0,
    )
    adv_row = np.array([1_000_000.0, 4_000_000.0], dtype=np.float32)
    sigs_sc, _ = _build_signals_from_predictions(
        market="XSHG", side="buy", regime="grid18", test_rows=np.array([0, 1]),
        bundle=b_scale,
        pred_entry_lcb_by_h={"15m": np.array([40.0, 40.0])},
        pred_haz_by_h={"15m": np.array([0.01, 0.01])},
        r7_by_market_board={},
        lim_up={"2024-06-24": {"600001": 22.0, "600002": 22.0}},
        lim_dn={"2024-06-24": {"600001": 18.0, "600002": 18.0}},
        phi_val=0.70,
        prior_t3m_row=adv_row,
        row_pool_arr=np.array(["CSI300", "CSI300"], dtype=object),
        book_model=book_model,
    )
    assert len(sigs_sc) == 2
    d_by_c = {s.code: s.pre_opp_l2_depth_rmb for s in sigs_sc}
    assert d_by_c["600002"] / d_by_c["600001"] == pytest.approx(4.0, rel=1e-4)


# =============================================================================
# ③ 同刻 10 只好票共享 300k 现金：注水分配 q*(Λ_t)、KKT 与守恒
# =============================================================================

def test_inv3_same_ns_batch_waterfilling_kkt_conservation_and_default_off() -> None:
    t0 = 10 * 3600 * 1_000_000_000
    n_stocks = 10
    codes = tuple(f"{i:06d}" for i in range(1, n_stocks + 1))
    ref_px = 10.0
    sigs: list[CandidateSignal] = []
    for idx, code in enumerate(codes):
        edge_bp = 48.0 + float(idx) * 2.0  # 10 只均优质且有轻微强弱差异
        spec = W4ConcaveSizingSpec(
            board="00", side="buy", ref_price=ref_px, limit_down_px=9.0, limit_up_px=11.0,
            gross_edge_lcb_bp=edge_bp, horizon_minutes=15.0,
            d10_opp_rmb=2_000_000.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
            phi=0.80, base_half_spread_bp=5.0,
            calibrated_maker_cap_rmb=100_000.0, max_entry_notional_rmb=1_000_000.0,
            edge_is_base_spread_net=True, entry_base_px=ref_px,
            realized_exit_base_px=ref_px * (1.0 + edge_bp * 1e-4),
            book_entry_curve_xs=(0.0, 50_000.0, 200_000.0, 1_000_000.0),
            book_entry_curve_ys=(5.0, 8.0, 18.0, 48.0),
            book_exit_curve_xs=(0.0, 50_000.0, 200_000.0, 1_000_000.0),
            book_exit_curve_ys=(5.0, 9.0, 22.0, 56.0),
        )
        q_solo = solve_optimal_order_shares_q_star(
            board="00", side="buy", ref_price=ref_px, limit_down_px=9.0, limit_up_px=11.0,
            gross_edge_lcb_bp=edge_bp, horizon_minutes=15.0, lambda_t_bp_per_min=0.0,
            d10_opp_rmb=2_000_000.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
            phi=0.80, free_cash_rmb=5_000_000.0,
            book_entry_curve=(np.array(spec.book_entry_curve_xs), np.array(spec.book_entry_curve_ys)),
            book_exit_curve=(np.array(spec.book_exit_curve_xs), np.array(spec.book_exit_curve_ys)),
            edge_is_base_spread_net=True, entry_base_px=ref_px,
        )
        ev_solo = evaluate_q_execution_and_objective(spec=spec, qty=q_solo.q_star)
        sigs.append(
            CandidateSignal(
                date="2024-06-27", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
                exit_at_ns=t0 + 900_000_000_000, horizon_tag="15m", code=code, market="XSHE",
                board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
                resid_edge_bp=edge_bp, resid_edge_lcb_bp=edge_bp, beta_h=1.0, beta_20d_mkt=1.0,
                mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
                gross_edge_lcb_bp=edge_bp, exec_mode="ioc_sweep", cost_est_bp=12.0, cost_ucb_bp=12.0,
                net_edge_lcb_bp=edge_bp - 12.0, prior_20d_3m_turnover_med_rmb=10_000_000.0,
                pre_opp_l2_depth_rmb=2_000_000.0, suggested_order_rmb=float(q_solo.planned_notional_rmb),
                ref_price=ref_px, entry_exec_px=ev_solo.entry_exec_px, exit_exec_px=ev_solo.exit_exec_px,
                exit_ref_price=ev_solo.exit_exec_px, order_limit_px=ev_solo.price_cage_limit_px,
                w4_sizing_spec=spec,
            )
        )

    def _mk_ledger() -> DynamicT1RelayLedger:
        return DynamicT1RelayLedger(
            current_date="2024-06-27",
            initial_equity_rmb=1_300_000.0,
            initial_free_cash_rmb=300_000.0,
            initial_settled_shares={c: 10_000 for c in codes},
            initial_marks={c: ref_px for c in codes},
            limit_up_prices={c: 11.0 for c in codes},
            limit_down_prices={c: 9.0 for c in codes},
            code_boards={c: "00" for c in codes},
        )

    r_off = _mk_ledger().run_signal_stream(
        trading_dates=["2024-06-27"], signals=sigs,
        daily_close_marks={"2024-06-27": {c: ref_px for c in codes}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
    )
    r_on = _mk_ledger().run_signal_stream(
        trading_dates=["2024-06-27"], signals=sigs,
        daily_close_marks={"2024-06-27": {c: ref_px for c in codes}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_waterfilling_q_star=True,
    )

    sm_off = r_off["summary"]
    sm_on = r_on["summary"]
    assert sm_off["w4_waterfilling_enabled"] is False
    assert sm_on["w4_waterfilling_enabled"] is True
    assert sm_on["w4_waterfilling_positive_lambda_batches"] == 1
    lam_star = float(sm_on["w4_waterfilling_last_lambda_rmb_per_rmb"])
    assert lam_star > 0.0
    assert sm_on["cash_insufficient_rejects"] < sm_off["cash_insufficient_rejects"]
    assert sm_on["filled_entries"] > sm_off["filled_entries"]
    assert sm_on["max_conservation_err_rmb"] < 1e-7

    # 独立复核 solve_batch_waterfilling_q_star 的资金硬顶与 KKT 等边际条件
    from research.t0_wave4_joint_oof.continuous_sizing import solve_batch_waterfilling_q_star

    wf = solve_batch_waterfilling_q_star(
        candidates=[
            {"spec": s.w4_sizing_spec, "code": s.code, "uncommitted_sellable_shares": 10_000}
            for s in sigs
            if s.w4_sizing_spec is not None
        ],
        avail_purchasing_power_rmb=300_000.0,
    )
    lam_wf = float(wf["lambda_t_rmb_per_rmb"])
    assert lam_wf > 0.0
    assert wf["total_encumbered_rmb"] <= 300_000.0 + 1e-7
    # 对所有获配正股数且未触顶的票，边际收益/单位冻结资金在 ±1 手离散步长内一致于 Λ*
    active_margs: list[float] = []
    for s, alloc in zip(sigs, wf["allocations"]):
        q_i = int(alloc["q_star"])
        if q_i < 200:
            continue
        spec_i = s.w4_sizing_spec
        assert spec_i is not None
        e_mid = evaluate_q_execution_and_objective(spec=spec_i, qty=q_i)
        e_prev = evaluate_q_execution_and_objective(spec=spec_i, qty=q_i - 100)
        e_next = evaluate_q_execution_and_objective(spec=spec_i, qty=q_i + 100)
        d_enc = max(1e-6, e_mid.unit_encumbered_rmb * 100.0)
        mb_left = (e_mid.expected_net_pnl_rmb - e_prev.expected_net_pnl_rmb) / d_enc
        mb_right = (e_next.expected_net_pnl_rmb - e_mid.expected_net_pnl_rmb) / d_enc
        assert mb_left + 1e-6 >= lam_wf - 1e-4
        assert mb_right - 1e-6 <= lam_wf + 1e-4
        active_margs.append(0.5 * (mb_left + mb_right))
    assert len(active_margs) >= 5
    assert (max(active_margs) - min(active_margs)) < 2e-3

    # 注水分配 + 人民币净增益换仓联动：弱持仓耗尽现金时，更强挑战者仍可触发换仓
    t_late = t0 + 600_000_000_000
    spec_weak = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
        gross_edge_lcb_bp=18.0, horizon_minutes=60.0,
        d10_opp_rmb=400_000.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        phi=0.70, base_half_spread_bp=5.0,
        calibrated_maker_cap_rmb=100_000.0, max_entry_notional_rmb=1_000_000.0,
        edge_is_base_spread_net=True, entry_base_px=10.0, realized_exit_base_px=10.018,
    )
    spec_strong = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
        gross_edge_lcb_bp=80.0, horizon_minutes=60.0,
        d10_opp_rmb=400_000.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        phi=0.70, base_half_spread_bp=5.0,
        calibrated_maker_cap_rmb=100_000.0, max_entry_notional_rmb=1_000_000.0,
        edge_is_base_spread_net=True, entry_base_px=10.0, realized_exit_base_px=10.08,
    )
    sig_weak = CandidateSignal(
        date="2024-06-27", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
        exit_at_ns=t0 + 3_600_000_000_000, horizon_tag="60m", code="000001", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=2.0, resid_edge_lcb_bp=2.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=18.0, exec_mode="ioc_sweep", cost_est_bp=10.0, cost_ucb_bp=10.0,
        net_edge_lcb_bp=8.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        pre_opp_l2_depth_rmb=400_000.0, suggested_order_rmb=50_000.0,
        ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.01, exit_ref_price=10.01,
        w4_sizing_spec=spec_weak,
    )
    sig_strong = CandidateSignal(
        date="2024-06-27", decision_at_ns=t_late, info_available_at_ns=t_late - 1_000_000_000,
        exit_at_ns=t0 + 3_600_000_000_000, horizon_tag="60m", code="000002", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=70.0, resid_edge_lcb_bp=70.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=80.0, exec_mode="ioc_sweep", cost_est_bp=10.0, cost_ucb_bp=10.0,
        net_edge_lcb_bp=70.0, prior_20d_3m_turnover_med_rmb=2_000_000.0,
        pre_opp_l2_depth_rmb=400_000.0, suggested_order_rmb=50_000.0,
        ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.07, exit_ref_price=10.07,
        w4_sizing_spec=spec_strong,
    )
    ld_rep = DynamicT1RelayLedger(
        current_date="2024-06-27",
        initial_equity_rmb=250_500.0,
        initial_free_cash_rmb=50_500.0,
        initial_settled_shares={"000001": 10_000, "000002": 10_000},
        initial_marks={"000001": 10.0, "000002": 10.0},
        limit_up_prices={"000001": 11.0, "000002": 11.0},
        limit_down_prices={"000001": 9.0, "000002": 9.0},
        code_boards={"000001": "00", "000002": "00"},
    )
    r_wf_rep = ld_rep.run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_weak, sig_strong],
        daily_close_marks={"2024-06-27": {"000001": 10.0, "000002": 10.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_waterfilling_q_star=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=50.0,
    )
    sm_wf_rep = r_wf_rep["summary"]
    assert sm_wf_rep["w4_rmb_replacement_executed_count"] == 1
    assert sm_wf_rep["max_conservation_err_rmb"] < 1e-7


# =============================================================================
# ④ 统一人民币 Bellman 净延续价值方程：消除 0.15 悬崖 + 单调性 + 迟滞抗抖
# =============================================================================

def test_inv4_unified_bellman_smooth_escape_and_monotonicity() -> None:
    t_now = 10 * 3600 * 1_000_000_000
    cfg = StoppingAndReplacementConfig(waiting_option_buffer_rmb=0.0, bellman_hysteresis_checks_m=1)

    # p_lock=0.14 叠加 400bp 尾损：预期尾损 56bp >> mu_mid=10bp -> 无须等待 0.15 悬崖即平滑逃生
    r_14 = evaluate_bellman_continuation_rmb(
        now_ns=t_now, clock_source="grid18", qty=10_000, mark_price=20.0, board="00",
        mu_mid_lcb_by_horizon_bp={"15m": 10.0}, p_lock_by_horizon=0.14,
        c_sweep_now_bp=12.0, c_maker_by_horizon_bp=6.0,
        expected_f5_tail_loss_bp=400.0, lambda_t_bp_per_min=0.0,
        consecutive_neg_checks=0, cfg=cfg,
    )
    assert r_14["action"] == "exit" and r_14["reason"] == "bellman_escape"
    assert r_14["is_hazard_dominated"] is True

    # 跨越 [0.13, 0.14, 0.149, 0.15, 0.16] 连续线性无悬崖
    p_grid = (0.13, 0.14, 0.149, 0.15, 0.16)
    dvs = [
        evaluate_bellman_continuation_rmb(
            now_ns=t_now, clock_source="grid18", qty=10_000, mark_price=20.0, board="00",
            mu_mid_lcb_by_horizon_bp={"15m": 10.0}, p_lock_by_horizon=p,
            c_sweep_now_bp=12.0, c_maker_by_horizon_bp=6.0,
            expected_f5_tail_loss_bp=400.0, lambda_t_bp_per_min=0.0,
            consecutive_neg_checks=0, cfg=cfg,
        )["delta_v_rmb"]
        for p in p_grid
    ]
    for i in range(len(p_grid) - 1):
        slope = (dvs[i + 1] - dvs[i]) / (p_grid[i + 1] - p_grid[i])
        assert slope == pytest.approx(-200_000.0 * 1e-4 * 400.0, rel=1e-9)

    # 随 (c_sweep - c_maker) 严格单调递增
    dv_low = evaluate_bellman_continuation_rmb(
        now_ns=t_now, clock_source="grid18", qty=10_000, mark_price=20.0, board="00",
        mu_mid_lcb_by_horizon_bp={"15m": 10.0}, p_lock_by_horizon=0.02,
        c_sweep_now_bp=8.0, c_maker_by_horizon_bp=6.0,
        expected_f5_tail_loss_bp=400.0, cfg=cfg,
    )["delta_v_rmb"]
    dv_high = evaluate_bellman_continuation_rmb(
        now_ns=t_now, clock_source="grid18", qty=10_000, mark_price=20.0, board="00",
        mu_mid_lcb_by_horizon_bp={"15m": 10.0}, p_lock_by_horizon=0.02,
        c_sweep_now_bp=20.0, c_maker_by_horizon_bp=6.0,
        expected_f5_tail_loss_bp=400.0, cfg=cfg,
    )["delta_v_rmb"]
    assert dv_high - dv_low == pytest.approx(200_000.0 * 1e-4 * 12.0)

    # waiting_option_buffer_rmb 迟滞抗抖
    cfg_buf = StoppingAndReplacementConfig(waiting_option_buffer_rmb=50.0, bellman_hysteresis_checks_m=1)
    r_buf = evaluate_bellman_continuation_rmb(
        now_ns=t_now, clock_source="grid18", qty=10_000, mark_price=20.0, board="00",
        mu_mid_lcb_by_horizon_bp={"15m": 0.0}, p_lock_by_horizon=0.005,
        c_sweep_now_bp=6.0, c_maker_by_horizon_bp=6.0,
        expected_f5_tail_loss_bp=400.0, cfg=cfg_buf,
    )
    assert r_buf["delta_v_rmb"] == pytest.approx(-40.0)
    assert r_buf["action"] == "hold"

    # 沉没进场成本必拒
    with pytest.raises(ValueError, match="W4-P1"):
        evaluate_bellman_continuation_rmb(
            now_ns=t_now, clock_source="grid18", qty=10_000, mark_price=20.0, board="00",
            mu_mid_lcb_by_horizon_bp={"15m": 5.0}, p_lock_by_horizon=0.0,
            c_sweep_now_bp=6.0, c_maker_by_horizon_bp=6.0,
            sunk_entry_cost_bp_must_be_zero=5.0, cfg=cfg,
        )


# =============================================================================
# ⑤ 防守唤醒隔离 + 对称 6 期限移出 1m + Snap v3 60 列零泄漏 + 300k/300k + 90d CLI
# =============================================================================

def test_inv5_defensive_wakeup_horizons_snap_v3_and_cli() -> None:
    # 1) bitmask 判定
    for tk_def in (0x08, 0x10, 0x20, 0x38, 0x18, 0x28):
        assert is_defensive_only_wakeup(tk_def) is True
    for tk_non_def in (0x00, 0x01, 0x02, 0x04, 0x07, 0x09, 0x3F):
        assert is_defensive_only_wakeup(tk_non_def) is False
    arr_res = is_defensive_only_wakeup(np.array([0, 1, 8, 9, 16, 32, 0x38], dtype=np.uint8))
    assert arr_res.tolist() == [False, False, True, False, True, True, True]

    # 2) 1m 移出开仓期限池（对称 6 档）
    assert "1m" not in WAVE4_HORIZONS
    assert "1m" not in WAVE4_ENTRY_HORIZONS
    assert set(WAVE4_HORIZONS) == {"3m", "5m", "15m", "30m", "60m", "session_end"}
    assert "1m" not in {k for k, _ in HORIZON_MINUTES_GRID}

    # 3) 防守唤醒禁开新仓但通过 traj_index_by_dc 驱动盘中 Bellman 逃生
    t1 = 10 * 3600 * 1_000_000_000
    t2 = t1 + 120_000_000_000
    b = _make_panel_bundle(
        market="XSHE", codes=("000001",), board_ids=(2,),
        decision_ns_list=(t1, t2), trigger_kinds=(0, 0x10), ref_px=10.0,
    )
    b.exit_data_by_horizon["60m"]["exit_at_ns"][:] = t1 + 3600_000_000_000
    traj = _build_trajectory_index_for_side(
        [{
            "regime": "confirmed_wakeup",
            "idx_test": np.array([1], dtype=np.int32),
            "pred_cont_mid_lcb_test": {"15m": np.array([2.0], dtype=np.float32)},
            "pred_hazard_test": {"15m": np.array([0.20], dtype=np.float32)},
        }],
        b,
    )
    assert traj[(0, 0)][0][2] == "defensive_wakeup"

    sigs, info = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="grid18", test_rows=np.array([0, 1]),
        bundle=b,
        pred_entry_lcb_by_h={"60m": np.array([30.0, 99.0])},
        pred_haz_by_h={"60m": np.array([0.01, 0.01])},
        r7_by_market_board={},
        lim_up={"2024-06-24": {"000001": 11.0}},
        lim_dn={"2024-06-24": {"000001": 9.0}},
        phi_val=0.70,
        traj_index_by_dc=traj,
    )
    assert info["defensive_only_entry_blocked"] == 1
    assert info["defensive_wakeup_escape_count"] == 1
    assert info["bellman_escape_count"] == 1
    assert len(sigs) == 1 and sigs[0].exit_at_ns == t2

    # 4) 合成 Snap v3 60 列 parquet 经 load_market_panel_compact 加载：XSHG 6 档且 entry_next_d10_* 零泄漏
    with pytest.raises(CausalLeakageError):
        assert_no_post_entry_depth_leakage(["pre_bid1", "entry_next_d10_ask_rmb"])
    assert "entry_next_d10_ask_rmb" in SNAP_V3_POST_ENTRY_FORBIDDEN_FEATURE_COLS

    day_s = "2024-06-24"
    snap_cols: dict[str, Any] = {
        "date": [day_s],
        "code": ["600000"],
        "market_board": np.array([0], dtype=np.uint8),
        "trigger_kind": np.array([0x10], dtype=np.uint8),
        "slot_id": np.array([0], dtype=np.uint8),
        "state_flags": np.array([FLAG_BOOK_VALID], dtype=np.uint8),
        "exit_lock_flags": np.array([0], dtype=np.uint32),
        "decision_at_ns": np.array([t1], dtype=np.int64),
        "pre_bid1": np.array([10.0], dtype=np.float32),
        "pre_ask1": np.array([10.01], dtype=np.float32),
        "last_price": np.array([10.0], dtype=np.float32),
        "turnover_1m_rmb": np.array([1_000_000.0], dtype=np.float32),
        "turnover_3m_rmb": np.array([3_000_000.0], dtype=np.float32),
        "entry_1m_vwap": np.array([10.01], dtype=np.float32),
        "entry_1m_volume": np.array([100_000.0], dtype=np.float32),
        "close_1456_bid1": np.array([10.05], dtype=np.float32),
        "close_1456_ask1": np.array([10.06], dtype=np.float32),
        "entry_next_snap_bid1": np.array([10.00], dtype=np.float32),
        "entry_next_snap_ask1": np.array([10.02], dtype=np.float32),
        "entry_buy_sweep_extra_bp": np.array([1.2], dtype=np.float32),
        "entry_sell_sweep_extra_bp": np.array([1.1], dtype=np.float32),
        "pre_d10_ask_rmb": np.array([1_250_000.0], dtype=np.float32),
        "pre_d10_bid_rmb": np.array([1_150_000.0], dtype=np.float32),
        "entry_next_d10_ask_rmb": np.array([9_999_999.0], dtype=np.float32),
        "entry_next_d10_bid_rmb": np.array([8_888_888.0], dtype=np.float32),
    }
    for c_base in (*CAUSAL_SNAPSHOT_FEATURE_COLS, *BASE_SNAPSHOT_V2_COLS, *AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS):
        snap_cols.setdefault(c_base, np.array([1.0], dtype=np.float32))
    for h_v2 in HORIZON_NAMES_V2:
        snap_cols[f"exit_{h_v2}_bid1"] = np.array([10.02], dtype=np.float32)
        snap_cols[f"exit_{h_v2}_ask1"] = np.array([10.03], dtype=np.float32)
        snap_cols[f"exit_{h_v2}_vwap_1m"] = np.array([10.025], dtype=np.float32)
        snap_cols[f"exit_{h_v2}_next_bid1"] = np.array([10.02], dtype=np.float32)
        snap_cols[f"exit_{h_v2}_next_ask1"] = np.array([10.03], dtype=np.float32)
    snap_bytes = _parquet_bytes(pa.table(snap_cols))
    w3_d_bytes = _parquet_bytes(pa.table({
        "date": [day_s],
        "code": ["600000"],
        "beta_20d_mkt": np.array([1.0], dtype=np.float32),
        "beta_h_5m": np.array([1.0], dtype=np.float32),
        "beta_h_15m": np.array([1.0], dtype=np.float32),
        "beta_h_60m": np.array([1.0], dtype=np.float32),
        "overnight_gap_barra_resid_bp": np.array([0.0], dtype=np.float32),
    }))

    class _FakeS3:
        bucket = "fake"
        max_bytes = 256 * 1024 * 1024

        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            if key == f"{S3_XSHG_SNAP_V3}/day={day_s}/part-000.parquet":
                return snap_bytes
            if key.endswith("daily_priors_w3_xshg.parquet"):
                return w3_d_bytes
            if missing:
                return None
            raise FileNotFoundError(key)

    loaded = load_market_panel_compact(
        market="XSHG",
        dates=(day_s,),
        admitted_track_a_cols=(),
        registry=build_default_feature_registry(),
        s3=_FakeS3(),  # type: ignore[arg-type]
        catalog=DevSealedCatalog(max_date="2025-09-30"),
        horizons=WAVE4_HORIZONS,
        spot_check_minute_align=False,
        prefetch_workers=1,
        snap_prefix_override=S3_XSHG_SNAP_V3,
        cap_depth_proxy_at_400k=False,
    )
    assert loaded.audit["snap_v3_depth_present"] is True
    assert loaded.audit["snap_v3_post_entry_depth_present"] is True
    assert loaded.pre_d10_ask_rmb is not None and float(loaded.pre_d10_ask_rmb[0]) == pytest.approx(1_250_000.0)
    assert loaded.entry_next_d10_ask_rmb is not None and float(loaded.entry_next_d10_ask_rmb[0]) == pytest.approx(9_999_999.0)
    assert all(not fn.startswith("entry_next_d10_") for fn in loaded.feature_names)
    assert set(loaded.exit_data_by_horizon.keys()) == set(WAVE4_HORIZONS)
    assert _resolve_bundle_exit_key("XSHG", "3m", loaded.exit_data_by_horizon) == "3m"
    assert _resolve_bundle_exit_key("XSHG", "5m", loaded.exit_data_by_horizon) == "5m"
    assert _resolve_bundle_exit_key("XSHG", "1m", loaded.exit_data_by_horizon) is None

    # 5) 4d 速度门 300k/300k 下 core_subsample_scale_factor 严格 == 1.0
    proj = compute_step4b_full_pipeline_projection(
        nl_proj={"projected_load_seconds": 100.0, "projected_fit_seconds": 1000.0, "projected_ledger_seconds": 50.0},
        gate_max_core_rows=300_000,
        full_max_core_rows=300_000,
    )
    assert proj["core_subsample_scale_factor"] == 1.0

    # 6) CLI 正确解析 phase-a-mem-point-90d 默认 --max-warmup-days 90
    help_out = subprocess.check_output(
        [sys.executable, "scripts/run_t0_wave4_joint_oof.py", "phase-a-mem-point-90d", "--help"],
        text=True,
    )
    assert "--max-warmup-days" in help_out


# =============================================================================
# ⑥ Step 4.B 崩溃重入启动锁与 TrialLedger 末步原子转正
# =============================================================================

def test_inv6_step4b_crash_reentry_lock_and_atomic_trial_ledger(tmp_path: Path) -> None:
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
        BOOK_JSON_PATH,
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
    ):
        (stage_in / src.name).write_bytes(src.read_bytes())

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

    b_sz = _make_panel_bundle(
        market="XSHE", dates=all_dates, codes=("000001", "000002"), board_ids=(2, 2),
        decision_ns_list=(34_800_000_000_000,),
    )
    b_sh = _make_panel_bundle(
        market="XSHG", dates=all_dates, codes=("600000", "600001"), board_ids=(0, 0),
        decision_ns_list=(34_800_000_000_000,),
    )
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

    def _mk_sig(mkt: str, code: str) -> list[CandidateSignal]:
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

    def _mock_w4_runner(**kw: Any) -> dict[str, Any]:
        mkt = kw["mkt"]
        pk = kw["ckpt_dir"] / f"mock_{mkt.lower()}.pkl"
        pk.write_bytes(pickle.dumps({"ok": True}))
        return {
            "fit_seconds": 0.05,
            "train_rows": 50,
            "fold_audits": [{"skipped": False, "pava_calibration_source": "purged_out_of_core_d_val", "pava_uses_insample_tr_pred": False}],
            "pkl_paths": [pk],
            "dataset_reused_total": 1,
            "signals": _mk_sig(mkt, kw["bundle"].codes_vocab[0]),
            "marginal_cap_samples": [1e-6],
            "stop_and_q_telemetry": {"hazard_escape_count": 0},
            "km_audit": {"censored_rows_core_total": 0, "censored_rows_val_total": 0},
        }

    base_deps: dict[str, Any] = {
        "all_dates": all_dates,
        "oof_dates": oof_dates,
        "pit_members": pit_members,
        "fut_bundle": fut_bundle,
        "market_bundles": {"XSHE": b_sz, "XSHG": b_sh},
        "book_slice_model": BookSliceImpactModel(json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))),
        "cost_adapter": object(),
        "w3_signal_gen_fn": lambda **kw: (_mk_sig(kw["bundle"].market, kw["bundle"].codes_vocab[0]), {}),
        "w4_market_runner_fn": _mock_w4_runner,
        "attach_fn": lambda bundle, **kw: {"attached_count": 0},
        "slices": ("CSI300",),
        "expected_w3_oof_days": len(oof_dates),
        "enforce_w3_parity": False,
    }

    # 1) 原子提交前注入崩溃：无 trial_ledger_*_wave4.json、无 .tmp 残留、Wave 3 8/3 原样保留
    crash_deps = dict(base_deps, fail_before_atomic_commit=True)
    with pytest.raises(RuntimeError, match="injected crash"):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
            workers=1, threads_per_worker=1, git_revision="rev_a",
            authorize_step4b_exam=True, watch_max_hours=9.0, step4b_deps=crash_deps,
        )
    assert not (stage_out / "trial_ledger_xshe_wave4.json").exists()
    assert not (stage_out / "trial_ledger_xshg_wave4.json").exists()
    assert list(stage_out.glob("*.tmp")) == []
    assert json.loads((stage_in / "trial_ledger_xshe_wave3.json").read_text(encoding="utf-8"))["trial_count"] == 8
    assert json.loads((stage_in / "trial_ledger_xshg_wave3.json").read_text(encoding="utf-8"))["trial_count"] == 3
    lock_doc = json.loads((stage_out / "step4b_exam_started_lock.json").read_text(encoding="utf-8"))
    assert lock_doc["finalized"] is False and lock_doc["git_revision"] == "rev_a"

    # 2) 不同 git_revision 严禁跨版本续跑
    with pytest.raises(RuntimeError, match="git_revision"):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
            workers=1, threads_per_worker=1, git_revision="rev_b",
            authorize_step4b_exam=True, watch_max_hours=9.0, step4b_deps=base_deps,
        )

    # 3) 同 git_revision 成功断点续跑并原子转正（8->9 / 3->4，finalized=True）
    rcpt = execute_wave4_stage(
        stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
        workers=1, threads_per_worker=1, git_revision="rev_a",
        authorize_step4b_exam=True, watch_max_hours=9.0, step4b_deps=base_deps,
    )
    assert rcpt["passed"] is True
    assert rcpt["trial_counts_post"] == {"XSHE": 9, "XSHG": 4}
    assert json.loads((stage_out / "step4b_exam_started_lock.json").read_text(encoding="utf-8"))["finalized"] is True

    # 4) 已落定后再次运行必拒
    with pytest.raises(RuntimeError, match="严禁重复运行"):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
            workers=1, threads_per_worker=1, git_revision="rev_a",
            authorize_step4b_exam=True, watch_max_hours=9.0, step4b_deps=base_deps,
        )
