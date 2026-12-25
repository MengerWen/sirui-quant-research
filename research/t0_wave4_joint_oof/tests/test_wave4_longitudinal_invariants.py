"""波次 4 路线 A P0 跨模块纵向穿透不变量单测（V1，纯本地零 SQL / 零 SSH / 零 OOF）。

覆盖 9 类跨模块纵向不变量：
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
   保障 trial_ledger_*_wave4.json 零落盘、.tmp 零残留、波次 3 8/3 完整保留；
7. 波次 4 唤醒准入零 t0+3s sweep_extra_bp 泄漏（测试行投毒为 9999.0 或 NaN 后掩码与候选发射逐位一致）；
8. 反向盘口/资金流、低成交额（<40k）及低斜率进攻唤醒正常准入训练与 q* 定仓，0x38 仅防守唤醒
   100% 禁入训练/新开仓并保留轨迹驱动 Bellman 逃生；
9. listingage 内存级解锁为 0、竞价/真 09:35:05 列 fail-closed、双市 Snap v3 60 列扁平键优先零冗余
   part-000 请求、旧 XSHG Snap v1 向后兼容及 Step 4.B 阶段 1/2 面板与注册表物理隔离。
"""
from __future__ import annotations

from dataclasses import asdict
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
from research.t0_wave1_xshg.panel_schema import CAUSAL_SNAPSHOT_FEATURE_COLS, HORIZON_NAMES
from research.t0_wave2.dual_base_synthesis_v1 import BRIDGE_DAILY_ALPHA_COLS
from research.t0_wave3_joint_oof.data_loader import (
    S3_XSHE_SNAP_V2,
    S3_XSHE_SNAP_V3,
    S3_XSHG_SNAP_V1,
    S3_XSHG_SNAP_V3,
    SNAP_V3_POST_ENTRY_FORBIDDEN_FEATURE_COLS,
    assert_no_post_entry_depth_leakage,
    build_authoritative_plugin_registry,
    load_market_panel_compact,
)
from research.t0_wave3_joint_oof.data_loader import MarketPanelBundle
from research.t0_wave3_synth.split_regime_lgbm import (
    UNLOCK_093000_NS,
    UNLOCK_093505_NS,
    build_default_feature_registry,
    filter_confirmed_wakeups,
    load_authoritative_unlock_manifest,
)
from research.t0_eval_fixture.dev_catalog import (
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
)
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
    _build_data_boundary_disclosures,
    _build_signals_from_predictions,
    _build_trajectory_index_for_side,
    _compute_causal_prior_depth_proxy,
    _resolve_bundle_exit_key,
    _run_market_wave4_engine,
    compute_step4b_full_pipeline_projection,
    compute_w4_unbiased_wakeup_masks,
    execute_wave4_stage,
    load_wave4_unlock_manifest_and_registry,
)
from research.t0_wave4_joint_oof.stopping_and_replacement import (
    CLOSE_CUTOFF_NS_145657,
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
    sigs_v3_default, _ = _build_signals_from_predictions(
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
    assert len(sigs_v3_default) == 1
    assert sigs_v3_default[0].suggested_order_rmb <= 100_000.0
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
        max_entry_notional_rmb=1_000_000.0,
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
    causal_quotes_rep = {
        ("2024-06-27", "000001"): {
            "decision_at_ns": np.array([t0, t_late], dtype=np.int64),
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
    r_wf_rep = ld_rep.run_signal_stream(
        trading_dates=["2024-06-27"], signals=[sig_weak, sig_strong],
        daily_close_marks={"2024-06-27": {"000001": 10.0, "000002": 10.0}},
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_waterfilling_q_star=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=50.0,
        intraday_panel_quotes=causal_quotes_rep,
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
    assert len(sigs) == 1 and sigs[0].exit_at_ns == min(CLOSE_CUTOFF_NS_145657, t2 + 3_000_000_000)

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
            authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=crash_deps,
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
            authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=base_deps,
        )

    # 3) 同 git_revision 成功断点续跑并原子转正（8->9 / 3->4，finalized=True）
    rcpt = execute_wave4_stage(
        stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
        workers=1, threads_per_worker=1, git_revision="rev_a",
        authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=base_deps,
    )
    assert rcpt["passed"] is True
    assert rcpt["trial_counts_post"] == {"XSHE": 9, "XSHG": 4}
    assert json.loads((stage_out / "step4b_exam_started_lock.json").read_text(encoding="utf-8"))["finalized"] is True

    # 4) 已落定后再次运行必拒
    with pytest.raises(RuntimeError, match="严禁重复运行"):
        execute_wave4_stage(
            stage="step4-b-joint-oof", inputs_dir=stage_in, out_dir=stage_out,
            workers=1, threads_per_worker=1, git_revision="rev_a",
            authorize_step4b_exam=True, allow_formal_trial_ledger_burn=True, watch_max_hours=9.0, step4b_deps=base_deps,
        )


# =============================================================================
# ⑦ 波次 4 唤醒准入零 t0+3s sweep_extra_bp 泄漏与 NaN fail-closed
# =============================================================================

def _make_multi_day_wakeup_bundle(
    *,
    dates: tuple[str, ...],
    codes: tuple[str, ...] = ("000001", "000002", "000003"),
    decision_ns_list: tuple[int, ...] = (34_500_000_000_000, 34_800_000_000_000, 35_400_000_000_000, 36_000_000_000_000),
    trigger_kinds: tuple[int, ...] = (0, 0x01, 0x02, 0x04),
    sweep_bp: float = 2.0,
    turnover_3m_val: float = 15_000_000.0,
    book_slope_val: float = 1.0,
    imb_val: float = 0.0,
    flow_val: float = 1000.0,
    exit_move_bp: float = 120.0,
) -> MarketPanelBundle:
    ref_px = 10.0
    n_d = len(dates)
    n_c = len(codes)
    n_t = len(decision_ns_list)
    n_rows = n_d * n_c * n_t
    day_idx = np.repeat(np.arange(n_d, dtype=np.int32), n_c * n_t)
    cid = np.tile(np.repeat(np.arange(n_c, dtype=np.int32), n_t), n_d)
    bcode = np.full(n_rows, 2, dtype=np.uint8)
    dec_ns = np.tile(np.asarray(decision_ns_list, dtype=np.int64), n_d * n_c)
    tk = np.tile(np.asarray(trigger_kinds, dtype=np.uint8), n_d * n_c)

    rng = np.random.default_rng(20261224)
    # 令特征 f0 强烈正相关于卖/买两侧收益方向，确保 LightGBM 在进攻唤醒上输出稳定正 LCB 信号
    f0 = np.where((np.arange(n_rows) % 2) == 0, 2.0, -2.0).astype(np.float32)
    f1 = rng.normal(0.0, 0.25, size=n_rows).astype(np.float32)
    X = np.column_stack([f0, f1]).astype(np.float32)
    pb = np.full(n_rows, ref_px - 0.005, dtype=np.float32)
    pa_q = np.full(n_rows, ref_px + 0.005, dtype=np.float32)
    # 正 f0 -> 上涨（利好买先）；负 f0 -> 下跌（利好卖先）
    ex_mid = ref_px * (1.0 + np.where(f0 > 0.0, exit_move_bp, -exit_move_bp) * 1e-4)
    ex_map: dict[str, dict[str, np.ndarray]] = {}
    for h in WAVE4_HORIZONS:
        dur_s = {"3m": 180, "5m": 300, "15m": 900, "30m": 1800, "60m": 3600, "session_end": 7200}[h]
        ex_map[h] = {
            "bid1": (ex_mid - 0.005).astype(np.float32),
            "ask1": (ex_mid + 0.005).astype(np.float32),
            "vwap_1m": ex_mid.astype(np.float32),
            "next_bid1": (ex_mid - 0.005).astype(np.float32),
            "next_ask1": (ex_mid + 0.005).astype(np.float32),
            "buy_locked": np.zeros(n_rows, dtype=bool),
            "sell_locked": np.zeros(n_rows, dtype=bool),
            "exit_at_ns": dec_ns + dur_s * 1_000_000_000,
        }
    return MarketPanelBundle(
        market="XSHE",
        dates=dates,
        feature_names=("f0", "f1"),
        X=X,
        l2_valid_mask=np.ones(n_rows, dtype=np.float32),
        day_idx=day_idx,
        code_id=cid,
        codes_vocab=codes,
        board_code=bcode,
        slot_id=np.tile(np.arange(n_t, dtype=np.uint8), n_d * n_c),
        trigger_kind=tk,
        decision_at_ns=dec_ns,
        state_flags=np.full(n_rows, FLAG_BOOK_VALID, dtype=np.uint8),
        pre_bid1=pb,
        pre_ask1=pa_q,
        last_price=np.full(n_rows, ref_px, dtype=np.float32),
        turnover_1m_rmb=np.full(n_rows, turnover_3m_val / 3.0, dtype=np.float32),
        turnover_3m_rmb=np.full(n_rows, turnover_3m_val, dtype=np.float32),
        entry_1m_vwap=np.full(n_rows, ref_px, dtype=np.float32),
        entry_1m_volume=np.full(n_rows, 100_000.0, dtype=np.float32),
        entry_next_snap_bid1=pb.copy(),
        entry_next_snap_ask1=pa_q.copy(),
        entry_buy_sweep_extra_bp=np.full(n_rows, sweep_bp, dtype=np.float32),
        entry_sell_sweep_extra_bp=np.full(n_rows, sweep_bp, dtype=np.float32),
        spread_bp=np.full(n_rows, 10.0, dtype=np.float32),
        snap_l10_imb=np.full(n_rows, imb_val, dtype=np.float32),
        snap_flow_signed_15s=np.full(n_rows, flow_val, dtype=np.float32),
        snap_flow_signed_60s=np.full(n_rows, flow_val, dtype=np.float32),
        snap_book_slope_buy=np.full(n_rows, book_slope_val, dtype=np.float32),
        snap_book_slope_sell=np.full(n_rows, book_slope_val, dtype=np.float32),
        dist_to_limit_up_bp=np.full(n_rows, 500.0, dtype=np.float32),
        dist_to_limit_down_bp=np.full(n_rows, 500.0, dtype=np.float32),
        beta_20d_mkt=np.ones(n_rows, dtype=np.float32),
        beta_h_by_horizon={h: np.ones(n_rows, dtype=np.float32) for h in WAVE4_HORIZONS},
        exit_data_by_horizon=ex_map,
        daily_close_marks={d: {c: ref_px for c in codes} for d in dates},
        daily_turnover_3m={d: {c: turnover_3m_val for c in codes} for d in dates},
        daily_vol_bp={d: {c: 20.0 for c in codes} for d in dates},
        daily_depth_proxy_rmb={d: {c: 1_500_000.0 for c in codes} for d in dates},
    )


def _clone_bundle_with_sweep(
    base: MarketPanelBundle,
    *,
    mask: np.ndarray,
    sweep_val: float,
) -> MarketPanelBundle:
    esb = base.entry_buy_sweep_extra_bp.copy()
    ess = base.entry_sell_sweep_extra_bp.copy()
    esb[mask] = np.float32(sweep_val)
    ess[mask] = np.float32(sweep_val)
    return MarketPanelBundle(
        market=base.market,
        dates=base.dates,
        feature_names=base.feature_names,
        X=base.X.copy(),
        l2_valid_mask=base.l2_valid_mask.copy(),
        day_idx=base.day_idx.copy(),
        code_id=base.code_id.copy(),
        codes_vocab=base.codes_vocab,
        board_code=base.board_code.copy(),
        slot_id=base.slot_id.copy(),
        trigger_kind=base.trigger_kind.copy(),
        decision_at_ns=base.decision_at_ns.copy(),
        state_flags=base.state_flags.copy(),
        pre_bid1=base.pre_bid1.copy(),
        pre_ask1=base.pre_ask1.copy(),
        last_price=base.last_price.copy(),
        turnover_1m_rmb=base.turnover_1m_rmb.copy(),
        turnover_3m_rmb=base.turnover_3m_rmb.copy(),
        entry_1m_vwap=base.entry_1m_vwap.copy(),
        entry_1m_volume=base.entry_1m_volume.copy(),
        entry_next_snap_bid1=base.entry_next_snap_bid1.copy(),
        entry_next_snap_ask1=base.entry_next_snap_ask1.copy(),
        entry_buy_sweep_extra_bp=esb,
        entry_sell_sweep_extra_bp=ess,
        spread_bp=base.spread_bp.copy(),
        snap_l10_imb=base.snap_l10_imb.copy(),
        snap_flow_signed_15s=base.snap_flow_signed_15s.copy(),
        snap_flow_signed_60s=base.snap_flow_signed_60s.copy(),
        snap_book_slope_buy=base.snap_book_slope_buy.copy(),
        snap_book_slope_sell=base.snap_book_slope_sell.copy(),
        dist_to_limit_up_bp=base.dist_to_limit_up_bp.copy(),
        dist_to_limit_down_bp=base.dist_to_limit_down_bp.copy(),
        beta_20d_mkt=base.beta_20d_mkt.copy(),
        beta_h_by_horizon={h: v.copy() for h, v in base.beta_h_by_horizon.items()},
        exit_data_by_horizon={h: {k: v.copy() for k, v in d.items()} for h, d in base.exit_data_by_horizon.items()},
        daily_close_marks={d: dict(m) for d, m in base.daily_close_marks.items()},
        daily_turnover_3m={d: dict(m) for d, m in base.daily_turnover_3m.items()},
        daily_vol_bp={d: dict(m) for d, m in base.daily_vol_bp.items()},
        daily_depth_proxy_rmb={d: dict(m) for d, m in base.daily_depth_proxy_rmb.items()},
    )


def test_inv7_w4_wakeup_zero_t0_plus_3s_sweep_leakage(tmp_path: Path) -> None:
    # 1) 直接测试 compute_w4_unbiased_wakeup_masks 对 NaN / 边界 / 0x38 / 0x09 的 fail-closed 行为
    tk = np.array([0, 0x01, 0x02, 0x04, 0x01, 0x01, 0x01, 0x01, 0x01, 0x38, 0x09], dtype=np.uint8)
    bv = np.ones(len(tk), dtype=bool)
    sp = np.array([10.0, 10.0, np.nan, -1.0, 61.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0], dtype=np.float64)
    du = np.array([500.0, 500.0, 500.0, 500.0, 500.0, np.nan, 0.0, 500.0, 500.0, 500.0, 500.0], dtype=np.float64)
    dd = np.array([500.0, 500.0, 500.0, 500.0, 500.0, 500.0, 500.0, np.nan, 0.0, 500.0, 500.0], dtype=np.float64)
    off_adm, allow_b, allow_s, st = compute_w4_unbiased_wakeup_masks(
        trigger_kind=tk, base_valid_mask=bv, spread_bp=sp, max_spread_cap=60.0,
        dist_to_limit_up_bp=du, dist_to_limit_down_bp=dd,
    )
    assert allow_b.tolist() == [False, True, False, False, False, False, False, True, True, False, True]
    assert allow_s.tolist() == [False, True, False, False, False, True, True, False, False, False, True]
    assert off_adm.tolist() == [False, True, False, False, False, True, True, True, True, False, True]
    assert st["raw_wakeup_rows"] == 10
    assert st["offensive_wakeup_rows"] == 9
    assert st["defensive_only_wakeup_rows"] == 1
    assert st["offensive_admitted_rows"] == 6

    # 2) 测试行 entry_buy/sell_sweep_extra_bp 投毒为 9999.0 或 NaN 后，波次 4 掩码与候选发射逐位一致
    dates = tuple(f"2024-06-{d:02d}" for d in range(1, 21))
    b_test_day = 16
    base_bundle = _make_multi_day_wakeup_bundle(
        dates=dates,
        codes=("000001", "000002", "000003"),
        decision_ns_list=(34_500_000_000_000, 34_800_000_000_000, 35_400_000_000_000, 36_000_000_000_000, 36_600_000_000_000),
        trigger_kinds=(0, 0x01, 0x02, 0x04, 0x01),
        sweep_bp=2.0,
        exit_move_bp=120.0,
    )
    test_row_mask = base_bundle.day_idx >= b_test_day
    results: dict[str, dict[str, Any]] = {}
    for label, poison in (("baseline", 2.0), ("poison_9999", 9999.0), ("poison_nan", float("nan"))):
        cur_b = _clone_bundle_with_sweep(base_bundle, mask=test_row_mask, sweep_val=poison)
        ckpt_d = tmp_path / f"ckpt_{label}"
        ckpt_d.mkdir(parents=True, exist_ok=True)
        res = _run_market_wave4_engine(
            mkt="XSHE",
            bundle=cur_b,
            fold_starts=(dates[b_test_day],),
            eval_dates_set=set(dates[b_test_day:]),
            stage="unit-test-inv7",
            r7_mb={},
            pit_members=None,
            book_model=None,
            workers=1,
            threads_per_worker=1,
            ckpt_dir=ckpt_d,
            ensemble_specs=((0, 10, 3),),
            stopping_cfg=StoppingAndReplacementConfig(),
            phi_val=0.70,
            max_core_rows=500,
            max_val_rows=500,
        )
        results[label] = res

    def _strip_post_t0_exec_fields(sig_dict: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(sig_dict)
        for k in ("entry_exec_px", "cost_est_bp", "cost_ucb_bp", "entry_filled_ratio"):
            cleaned.pop(k, None)
        sp = cleaned.get("w4_sizing_spec")
        if isinstance(sp, dict):
            sp_clean = dict(sp)
            sp_clean.pop("realized_entry_sweep_extra_bp", None)
            cleaned["w4_sizing_spec"] = sp_clean
        hsp = cleaned.get("w4_horizon_specs")
        if isinstance(hsp, dict):
            cleaned["w4_horizon_specs"] = {
                hk: {fk: fv for fk, fv in hv.items() if fk != "realized_entry_sweep_extra_bp"}
                if isinstance(hv, dict) else hv
                for hk, hv in hsp.items()
            }
        bcks = cleaned.get("w4_bellman_checkpoints")
        if isinstance(bcks, (list, tuple)):
            cleaned["w4_bellman_checkpoints"] = [
                {ck_k: ck_v for ck_k, ck_v in ck_item.items() if ck_k != "sub_exit_sweep_extra_bp"}
                if isinstance(ck_item, dict) else ck_item
                for ck_item in bcks
            ]
        return cleaned

    base_sigs = [asdict(s) for s in results["baseline"]["signals"]]
    p9999_sigs = [asdict(s) for s in results["poison_9999"]["signals"]]
    pnan_sigs = [asdict(s) for s in results["poison_nan"]["signals"]]
    assert len(base_sigs) > 0
    assert any(s["regime_source"] == "confirmed_wakeup" for s in base_sigs)
    assert results["baseline"]["wake_stats"] == results["poison_9999"]["wake_stats"]
    assert results["baseline"]["wake_stats"] == results["poison_nan"]["wake_stats"]
    # P0-12(c)：<= t0 决策与定仓字段对 t0+3s sweep_extra_bp 投毒逐位不变；仅实盘成交价/成本/超笼截断反映 t0+3s 冲击
    assert [_strip_post_t0_exec_fields(s) for s in base_sigs] == [_strip_post_t0_exec_fields(s) for s in p9999_sigs]
    assert [_strip_post_t0_exec_fields(s) for s in base_sigs] == [_strip_post_t0_exec_fields(s) for s in pnan_sigs]
    for sb, sp in zip(base_sigs, p9999_sigs):
        lim_px = float(sp["order_limit_px"])
        exec_px = float(sp["entry_exec_px"])
        if sp["side"] == "buy":
            assert exec_px <= lim_px + 1e-9
        else:
            assert exec_px >= lim_px - 1e-9
        assert float(sp["entry_filled_ratio"]) < float(sb["entry_filled_ratio"])

    # 3) _build_signals_from_predictions 全行投毒 entry_*_sweep_extra_bp 后 <= t0 决策字段同样逐位一致
    t1 = 10 * 3600 * 1_000_000_000
    sig_b = _make_panel_bundle(
        market="XSHE", codes=("000001",), board_ids=(2,),
        decision_ns_list=(t1,), trigger_kinds=(0x01,), ref_px=10.0,
    )
    all_rows = np.ones(1, dtype=bool)
    direct_out: dict[str, list[dict[str, Any]]] = {}
    for label, poison in (("baseline", 2.0), ("poison_9999", 9999.0), ("poison_nan", float("nan"))):
        cb = _clone_bundle_with_sweep(sig_b, mask=all_rows, sweep_val=poison)
        _, allow_b_d, _, _ = compute_w4_unbiased_wakeup_masks(
            trigger_kind=cb.trigger_kind,
            base_valid_mask=np.ones(1, dtype=bool),
            spread_bp=cb.spread_bp,
            max_spread_cap=60.0,
            dist_to_limit_up_bp=cb.dist_to_limit_up_bp,
            dist_to_limit_down_bp=cb.dist_to_limit_down_bp,
        )
        sigs_d, _ = _build_signals_from_predictions(
            market="XSHE", side="buy", regime="confirmed_wakeup", test_rows=np.array([0]),
            bundle=cb,
            pred_entry_lcb_by_h={"15m": np.array([35.0])},
            pred_haz_by_h={"15m": np.array([0.01])},
            r7_by_market_board={},
            lim_up={"2024-06-24": {"000001": 11.0}},
            lim_dn={"2024-06-24": {"000001": 9.0}},
            phi_val=0.70,
            allow_wake_mask=allow_b_d,
        )
        assert len(sigs_d) == 1
        direct_out[label] = [asdict(s) for s in sigs_d]
    assert [_strip_post_t0_exec_fields(s) for s in direct_out["baseline"]] == [
        _strip_post_t0_exec_fields(s) for s in direct_out["poison_9999"]
    ]
    assert [_strip_post_t0_exec_fields(s) for s in direct_out["baseline"]] == [
        _strip_post_t0_exec_fields(s) for s in direct_out["poison_nan"]
    ]
    assert float(direct_out["poison_9999"][0]["entry_exec_px"]) <= float(direct_out["poison_9999"][0]["order_limit_px"]) + 1e-9
    assert float(direct_out["poison_9999"][0]["entry_filled_ratio"]) < float(direct_out["baseline"][0]["entry_filled_ratio"])


# =============================================================================
# ⑧ 反向盘口/资金流 + 低流动性 + 低斜率进攻唤醒准入与 0x38 防守逃生
# =============================================================================

def test_inv8_w4_contrarian_low_liq_low_slope_offensive_wakeup_and_defensive_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from research.t0_wave4_joint_oof import orchestrator as orch_mod

    dates = tuple(f"2024-06-{d:02d}" for d in range(1, 21))
    b_test_day = 16
    # 每个 (day, code) 6 行: grid, 进攻唤醒(反向/低额/低斜率/高sweep), 涨停封板进攻, 跌停封板进攻, 仅防守 0x38
    dec_list = (
        34_500_000_000_000,
        34_800_000_000_000,
        35_100_000_000_000,
        35_400_000_000_000,
        35_700_000_000_000,
        36_000_000_000_000,
    )
    tk_list = (0, 0x01, 0x02, 0x04, 0x01, 0x38)
    bundle = _make_multi_day_wakeup_bundle(
        dates=dates,
        codes=("000001", "000002", "000003", "000004"),
        decision_ns_list=dec_list,
        trigger_kinds=tk_list,
        sweep_bp=85.0,
        turnover_3m_val=15_000.0,
        book_slope_val=0.001,
        imb_val=-0.5,
        flow_val=-500.0,
        exit_move_bp=350.0,
    )
    n_rows = len(bundle.trigger_kind)
    # 截面四档单调反向布置：同一 (day, slot) 内偶号股偏涨(buy 胜出但 imb/flow 为负)、奇号股偏跌(sell 胜出但 imb/flow 为正)；
    # slot 3: 涨停封板 (dist_up=0, dist_dn=500 -> 仅允许卖), slot 4: 跌停封板 (dist_up=500, dist_dn=0 -> 仅允许买)
    slot_mod = bundle.slot_id
    lvl_x = np.array([3.0, 1.0, -1.0, -3.0], dtype=np.float32)[bundle.code_id]
    lvl_mv = np.array([400.0, 150.0, -150.0, -400.0], dtype=np.float64)[bundle.code_id]
    bundle.snap_l10_imb[:] = (-0.2 * lvl_x).astype(np.float32)
    bundle.snap_flow_signed_15s[:] = (-200.0 * lvl_x).astype(np.float32)
    bundle.dist_to_limit_up_bp[slot_mod == 3] = np.float32(0.0)
    bundle.dist_to_limit_down_bp[slot_mod == 4] = np.float32(0.0)
    bundle.X[:, 0] = lvl_x
    ex_mid_fix = 10.0 * (1.0 + lvl_mv * 1e-4)
    for h in WAVE4_HORIZONS:
        bundle.exit_data_by_horizon[h]["bid1"][:] = (ex_mid_fix - 0.005).astype(np.float32)
        bundle.exit_data_by_horizon[h]["ask1"][:] = (ex_mid_fix + 0.005).astype(np.float32)

    base_valid = (bundle.state_flags & FLAG_BOOK_VALID) != 0
    # 1) 未触动的波次 3 filter_confirmed_wakeups 会 100% 拦截上述低额(<40k)/低斜率(<0.015)/sweep>30bp 进攻唤醒
    w3_conf, w3_buy, w3_sell, _ = filter_confirmed_wakeups(
        trigger_kind=bundle.trigger_kind,
        base_valid_mask=base_valid,
        spread_bp=bundle.spread_bp.astype(np.float64),
        max_spread_cap=np.full(n_rows, 60.0, dtype=np.float64),
        snap_l10_imb=bundle.snap_l10_imb.astype(np.float64),
        snap_flow_signed_15s=bundle.snap_flow_signed_15s.astype(np.float64),
        snap_book_slope_buy=bundle.snap_book_slope_buy.astype(np.float64),
        snap_book_slope_sell=bundle.snap_book_slope_sell.astype(np.float64),
        dist_to_limit_up_bp=bundle.dist_to_limit_up_bp.astype(np.float64),
        dist_to_limit_down_bp=bundle.dist_to_limit_down_bp.astype(np.float64),
        ex_ante_entry_sweep_buy_bp=bundle.entry_buy_sweep_extra_bp.astype(np.float64),
        ex_ante_entry_sweep_sell_bp=bundle.entry_sell_sweep_extra_bp.astype(np.float64),
        prior_liq_rmb=np.full(n_rows, 15_000.0, dtype=np.float64),
        min_prior_liq_rmb=40_000.0,
    )
    assert int(np.count_nonzero(w3_conf)) == 0
    is_wake_row = bundle.trigger_kind != 0
    assert int(np.count_nonzero(w3_buy & is_wake_row)) == 0
    assert int(np.count_nonzero(w3_sell & is_wake_row)) == 0

    # 2) 波次 4 无偏准入放行反向/低额/低斜率进攻唤醒，按 side 排除封板，并 100% 剔除 0x38
    off_adm, allow_b, allow_s, _ = compute_w4_unbiased_wakeup_masks(
        trigger_kind=bundle.trigger_kind,
        base_valid_mask=base_valid,
        spread_bp=bundle.spread_bp,
        max_spread_cap=60.0,
        dist_to_limit_up_bp=bundle.dist_to_limit_up_bp,
        dist_to_limit_down_bp=bundle.dist_to_limit_down_bp,
    )
    assert np.all(allow_b[slot_mod == 1])
    assert np.all(allow_s[slot_mod == 2])
    assert not np.any(allow_b[slot_mod == 3]) and np.all(allow_s[slot_mod == 3])
    assert np.all(allow_b[slot_mod == 4]) and not np.any(allow_s[slot_mod == 4])
    assert not np.any(off_adm[slot_mod == 5])
    assert not np.any(allow_b[slot_mod == 5]) and not np.any(allow_s[slot_mod == 5])

    # 3) 监听 _w4_fold_worker_run 的 idx_core/idx_val/idx_test 并运行完整 _run_market_wave4_engine
    seen_splits: dict[tuple[str, str], dict[str, np.ndarray]] = {}
    orig_worker = orch_mod._w4_fold_worker_run

    def _spy_worker(task: Any, **kw: Any) -> dict[str, Any]:
        seen_splits[(str(task["regime"]), str(task["side"]))] = {
            "idx_core": np.asarray(task["idx_core"]).copy(),
            "idx_val": np.asarray(task["idx_val"]).copy(),
            "idx_test": np.asarray(task["idx_test"]).copy(),
        }
        return orig_worker(task, **kw)

    monkeypatch.setattr(orch_mod, "_w4_fold_worker_run", _spy_worker)
    ckpt_inv8 = tmp_path / "ckpt_inv8"
    ckpt_inv8.mkdir(parents=True, exist_ok=True)
    res = _run_market_wave4_engine(
        mkt="XSHE",
        bundle=bundle,
        fold_starts=(dates[b_test_day],),
        eval_dates_set=set(dates[b_test_day:]),
        stage="unit-test-inv8",
        r7_mb={},
        pit_members=None,
        book_model=None,
        workers=1,
        threads_per_worker=1,
        ckpt_dir=ckpt_inv8,
        ensemble_specs=((0, 10, 3),),
        stopping_cfg=StoppingAndReplacementConfig(),
        phi_val=0.70,
        max_core_rows=500,
        max_val_rows=500,
    )

    for side_k, bad_slot, good_slot in (("buy", 3, 1), ("sell", 4, 2)):
        sp_d = seen_splits[("unified_intraday", side_k)]
        tr_idx = np.concatenate([sp_d["idx_core"], sp_d["idx_val"]])
        assert len(sp_d["idx_core"]) >= 40 and len(sp_d["idx_val"]) >= 10
        assert not np.any(bundle.trigger_kind[tr_idx] == 0x38)
        assert not np.any(slot_mod[tr_idx] == bad_slot)
        assert np.any(slot_mod[tr_idx] == good_slot)
        # 0x38 仅防守唤醒全量进入测试轨迹驱动逃生
        assert np.any(bundle.trigger_kind[sp_d["idx_test"]] == 0x38)

    ui_audits = [fa for fa in res["fold_audits"] if fa.get("regime") == "unified_intraday"]
    assert len(ui_audits) == 2 and all(not fa.get("skipped", False) for fa in ui_audits)
    assert all(fa.get("l2_pre60s_physically_dropped") is False for fa in ui_audits)
    assert res["stop_and_q_telemetry"]["defensive_only_entry_blocked"] > 0
    assert all(s.decision_at_ns != dec_list[5] for s in res["signals"])
    cw_sigs = [s for s in res["signals"] if s.regime_source == "confirmed_wakeup"]
    assert any(s.side == "buy" and s.suggested_order_rmb > 0.0 and s.w4_sizing_spec is not None for s in cw_sigs)
    assert any(s.side == "sell" and s.suggested_order_rmb > 0.0 and s.w4_sizing_spec is not None for s in cw_sigs)

    # 确认反向/低额/低斜率进攻唤醒经 q* 定仓正常发射信号，且 0x38 禁开新仓并驱动 Bellman 逃生
    t1 = 10 * 3600 * 1_000_000_000
    t2 = t1 + 120_000_000_000
    b_sig = _make_panel_bundle(
        market="XSHE", codes=("000001",), board_ids=(2,),
        decision_ns_list=(t1, t2), trigger_kinds=(0x01, 0x38), ref_px=10.0,
    )
    b_sig.snap_l10_imb[0] = np.float32(-0.6)
    b_sig.snap_flow_signed_15s[0] = np.float32(-800.0)
    b_sig.turnover_3m_rmb[:] = np.float32(15_000.0)
    b_sig.snap_book_slope_buy[:] = np.float32(0.001)
    b_sig.entry_buy_sweep_extra_bp[:] = np.float32(85.0)
    b_sig.exit_data_by_horizon["60m"]["exit_at_ns"][:] = t1 + 3600_000_000_000
    _, allow_b_sig, _, _ = compute_w4_unbiased_wakeup_masks(
        trigger_kind=b_sig.trigger_kind,
        base_valid_mask=np.ones(2, dtype=bool),
        spread_bp=b_sig.spread_bp,
        max_spread_cap=60.0,
        dist_to_limit_up_bp=b_sig.dist_to_limit_up_bp,
        dist_to_limit_down_bp=b_sig.dist_to_limit_down_bp,
    )
    traj = _build_trajectory_index_for_side(
        [{
            "regime": "confirmed_wakeup",
            "idx_test": np.array([1], dtype=np.int32),
            "pred_cont_mid_lcb_test": {"15m": np.array([2.0], dtype=np.float32)},
            "pred_hazard_test": {"15m": np.array([0.25], dtype=np.float32)},
        }],
        b_sig,
    )
    sigs_c, info_c = _build_signals_from_predictions(
        market="XSHE", side="buy", regime="confirmed_wakeup", test_rows=np.array([0, 1]),
        bundle=b_sig,
        pred_entry_lcb_by_h={"60m": np.array([45.0, 99.0])},
        pred_haz_by_h={"60m": np.array([0.01, 0.01])},
        r7_by_market_board={},
        lim_up={"2024-06-24": {"000001": 11.0}},
        lim_dn={"2024-06-24": {"000001": 9.0}},
        phi_val=0.70,
        allow_wake_mask=allow_b_sig,
        prior_t3m_row=np.array([15_000.0, 15_000.0], dtype=np.float32),
        traj_index_by_dc=traj,
    )
    assert len(sigs_c) == 1
    assert sigs_c[0].regime_source == "confirmed_wakeup"
    assert sigs_c[0].suggested_order_rmb > 0.0 and sigs_c[0].w4_sizing_spec is not None
    assert sig_c_exit_ok(sigs_c[0], min(CLOSE_CUTOFF_NS_145657, t2 + 3_000_000_000))
    assert info_c["defensive_only_entry_blocked"] == 1
    assert info_c["defensive_wakeup_escape_count"] == 1
    assert info_c["bellman_escape_count"] == 1


def sig_c_exit_ok(sig: CandidateSignal, expected_exit_ns: int) -> bool:
    return int(sig.exit_at_ns) == int(expected_exit_ns)


# =============================================================================
# ⑨ listingage 内存解锁 + XSHG Snap v3 60 列扁平键 + Snap v1 兼容 + Step 4.B 隔离
# =============================================================================

def _build_snap_v3_60col_bytes(*, day_s: str, code_s: str, board_id: int) -> bytes:
    """构造无 snap_cancel_asym_* 的精确 PanelRowV3 60 列快照 Parquet（含 09:31:00 与 09:35:05 两行）。"""
    dec_ns = np.array([34_260_000_000_000, UNLOCK_093505_NS], dtype=np.int64)
    cols: dict[str, Any] = {
        "date": [day_s, day_s],
        "code": [code_s, code_s],
        "market_board": np.array([board_id, board_id], dtype=np.uint8),
        "trigger_kind": np.array([0, 0], dtype=np.uint8),
        "slot_id": np.array([0, 1], dtype=np.uint8),
        "state_flags": np.array([FLAG_BOOK_VALID, FLAG_BOOK_VALID], dtype=np.uint8),
        "exit_lock_flags": np.array([0, 0], dtype=np.uint32),
        "decision_at_ns": dec_ns,
        "pre_bid1": np.array([10.0, 10.0], dtype=np.float32),
        "pre_ask1": np.array([10.01, 10.01], dtype=np.float32),
        "last_price": np.array([10.0, 10.0], dtype=np.float32),
        "turnover_1m_rmb": np.array([1_000_000.0, 1_000_000.0], dtype=np.float32),
        "turnover_3m_rmb": np.array([3_000_000.0, 3_000_000.0], dtype=np.float32),
        "entry_1m_vwap": np.array([10.01, 10.01], dtype=np.float32),
        "entry_1m_volume": np.array([100_000.0, 100_000.0], dtype=np.float32),
        "close_1456_bid1": np.array([10.05, 10.05], dtype=np.float32),
        "close_1456_ask1": np.array([10.06, 10.06], dtype=np.float32),
        "entry_next_snap_bid1": np.array([10.0, 10.0], dtype=np.float32),
        "entry_next_snap_ask1": np.array([10.02, 10.02], dtype=np.float32),
        "entry_buy_sweep_extra_bp": np.array([1.2, 1.2], dtype=np.float32),
        "entry_sell_sweep_extra_bp": np.array([1.1, 1.1], dtype=np.float32),
        "pre_d10_ask_rmb": np.array([1_200_000.0, 1_200_000.0], dtype=np.float32),
        "pre_d10_bid_rmb": np.array([1_100_000.0, 1_100_000.0], dtype=np.float32),
        "entry_next_d10_ask_rmb": np.array([9_999_999.0, 9_999_999.0], dtype=np.float32),
        "entry_next_d10_bid_rmb": np.array([8_888_888.0, 8_888_888.0], dtype=np.float32),
    }
    for c_v2 in (*BASE_SNAPSHOT_V2_COLS, *AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS):
        cols.setdefault(c_v2, np.array([2.5, 3.5], dtype=np.float32))
    for h_v2 in HORIZON_NAMES_V2:
        cols[f"exit_{h_v2}_bid1"] = np.array([10.02, 10.02], dtype=np.float32)
        cols[f"exit_{h_v2}_ask1"] = np.array([10.03, 10.03], dtype=np.float32)
        cols[f"exit_{h_v2}_vwap_1m"] = np.array([10.025, 10.025], dtype=np.float32)
        cols[f"exit_{h_v2}_next_bid1"] = np.array([10.02, 10.02], dtype=np.float32)
        cols[f"exit_{h_v2}_next_ask1"] = np.array([10.03, 10.03], dtype=np.float32)
    assert "snap_cancel_asym_15s" not in cols and "snap_cancel_asym_60s" not in cols
    return _parquet_bytes(pa.table(cols))


def test_inv9_w4_listingage_unlock_xshg_snap_v3_flat_key_and_step4b_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from research.t0_wave4_joint_oof import orchestrator as orch_mod

    manifest_disk = RUNTIME_ROOT / "wave3-track-a-factors" / "column_unlock_manifest.json"
    w4_manifest_disk = RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json"
    if not (manifest_disk.is_file() and w4_manifest_disk.is_file()):
        pytest.skip("local runtime manifests unavailable")

    expected_manifest_sha = "444db21103e433843ff0b65dfd92f6353885a137fc6b24cfa8bba6f6e51d24e1"
    assert file_sha256(manifest_disk) == expected_manifest_sha

    # 1) load_wave4_unlock_manifest_and_registry 正例与 fail-closed 反例
    umap_w4, meta_w4, reg_w4 = load_wave4_unlock_manifest_and_registry(
        manifest_disk, w4_unlock_manifest_path=w4_manifest_disk
    )
    assert file_sha256(manifest_disk) == expected_manifest_sha
    assert umap_w4["w3_raw130_var_regime_listingage_001_01"] == 0
    assert reg_w4.unlock_clock_of("w3_raw130_var_regime_listingage_001_01") == 0
    assert reg_w4.unlock_clock_of("w4_s6_limit_streak_prev_limit_gap_state") <= UNLOCK_093000_NS
    for col_935 in (
        "w3_d130_auction_imb_rev_0925",
        "w3_d130_regime_reopen_age_t1",
        "w3_raw130_var_event_age_001_01",
        "w3_raw130_var_regime_reopen_001_01",
        "w3_raw130_var_regime_reopen_001_02",
        "w3_raw130_var_gap_state_001_01",
        "w3_raw130_var_gap_state_001_02",
        "w3_raw130_var_gap_state_001_03",
    ):
        assert reg_w4.unlock_clock_of(col_935) == UNLOCK_093505_NS
    assert_zero_security_codes(meta_w4)
    assert_zero_security_codes(_build_data_boundary_disclosures())

    # 反例：篡改磁盘 gap_state 为 0 被底层档位计数拦截；模拟放宽 gap_state 被本函数断言 (c) 拦截；篡改 w4_s6 为 09:35:05 必须 fail-closed
    bad_w3_m = tmp_path / "bad_column_unlock_manifest.json"
    w3_doc = json.loads(manifest_disk.read_text(encoding="utf-8"))
    w3_doc["column_unlock_ns_map"]["w3_raw130_var_gap_state_001_01"] = 0
    bad_w3_m.write_text(json.dumps(w3_doc), encoding="utf-8")
    with pytest.raises(ValueError, match="解锁档位计数异常"):
        load_wave4_unlock_manifest_and_registry(bad_w3_m)

    orig_loader = orch_mod.load_authoritative_unlock_manifest

    def _relaxed_gap_loader(*args: Any, **kwargs: Any) -> tuple[dict[str, int], dict[str, Any]]:
        u_map, meta = orig_loader(*args, **kwargs)
        u_map["w3_raw130_var_gap_state_001_01"] = 0
        return u_map, meta

    with monkeypatch.context() as mp_ctx:
        mp_ctx.setattr(orch_mod, "load_authoritative_unlock_manifest", _relaxed_gap_loader)
        with pytest.raises(CausalLeakageError, match="w3_raw130_var_gap_state_001_01"):
            load_wave4_unlock_manifest_and_registry(manifest_disk)

    bad_w4_m = tmp_path / "bad_w4_unlock_manifest.json"
    w4_doc = json.loads(w4_manifest_disk.read_text(encoding="utf-8"))
    w4_doc["daily_column_unlock_ns_map"]["w4_s6_limit_streak_prev_limit_gap_state"] = UNLOCK_093505_NS
    w4_doc["columns"]["w4_s6_limit_streak_prev_limit_gap_state"]["unlock_clock_ns"] = UNLOCK_093505_NS
    bad_w4_m.write_text(json.dumps(w4_doc), encoding="utf-8")
    with pytest.raises(CausalLeakageError):
        load_wave4_unlock_manifest_and_registry(manifest_disk, w4_unlock_manifest_path=bad_w4_m)

    # 2) 双市 Snap v3 60 列扁平键加载（无 KeyError、零 part-000 GET、09:31:00 解锁门精确生效）
    day_s = "2024-06-24"
    gap_cols = ("w3_raw130_var_gap_state_001_01", "w3_raw130_var_gap_state_001_02", "w3_raw130_var_gap_state_001_03")
    admitted_cols = (
        "w3_raw130_var_regime_listingage_001_01",
        "w3_d130_auction_imb_rev_0925",
        "w3_d130_regime_reopen_age_t1",
        *gap_cols,
    )

    def _mk_sidecar_bytes(code_s: str, *, include_w2: bool) -> dict[str, bytes]:
        out: dict[str, bytes] = {
            "daily_priors": _parquet_bytes(pa.table({
                "date": [day_s],
                "code": [code_s],
                "beta_20d_mkt": np.array([1.0], dtype=np.float32),
                "beta_h_5m": np.array([1.0], dtype=np.float32),
                "beta_h_15m": np.array([1.0], dtype=np.float32),
                "beta_h_60m": np.array([1.0], dtype=np.float32),
                "overnight_gap_barra_resid_bp": np.array([1.5], dtype=np.float32),
                "w3_d130_auction_imb_rev_0925": np.array([4.2], dtype=np.float32),
                "w3_d130_regime_reopen_age_t1": np.array([5.3], dtype=np.float32),
            })),
            "raw130": _parquet_bytes(pa.table({
                "date": [day_s],
                "code": [code_s],
                "w3_raw130_var_regime_listingage_001_01": np.array([123.0], dtype=np.float32),
                "w3_raw130_var_gap_state_001_01": np.array([6.1], dtype=np.float32),
                "w3_raw130_var_gap_state_001_02": np.array([6.2], dtype=np.float32),
                "w3_raw130_var_gap_state_001_03": np.array([6.3], dtype=np.float32),
            })),
        }
        if include_w2:
            w2_tbl: dict[str, Any] = {"date": [day_s], "code": [code_s]}
            for c_w2 in BRIDGE_DAILY_ALPHA_COLS:
                if c_w2 not in ("morning_szse344_prior_score_decayed", "overnight_gap_barra_resid_bp"):
                    w2_tbl[c_w2] = np.array([1.0], dtype=np.float32)
            out["w2"] = _parquet_bytes(pa.table(w2_tbl))
        return out

    class _SpyCatalog(DevSealedCatalog):
        def __init__(self) -> None:
            super().__init__(max_date="2025-09-30")
            self.source_labels: list[str] = []

        def read_parquet_bytes(self, raw_bytes: bytes, **kw: Any) -> pa.Table:
            self.source_labels.append(str(kw.get("source_label", "")))
            return super().read_parquet_bytes(raw_bytes, **kw)

    class _RecordingS3:
        bucket = "fake"
        max_bytes = 256 * 1024 * 1024

        def __init__(self, obj_map: dict[str, bytes]) -> None:
            self.obj_map = obj_map
            self.requested_keys: list[str] = []

        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            self.requested_keys.append(key)
            if key in self.obj_map:
                return self.obj_map[key]
            if missing:
                return None
            raise FileNotFoundError(key)

    for mkt, pref_v3, code_s, b_id in (
        ("XSHG", S3_XSHG_SNAP_V3, "600000", 0),
        ("XSHE", S3_XSHE_SNAP_V3, "000001", 2),
    ):
        sc = _mk_sidecar_bytes(code_s, include_w2=(mkt == "XSHE"))
        flat_key = f"{pref_v3}/{day_s}.parquet"
        objs = {
            flat_key: _build_snap_v3_60col_bytes(day_s=day_s, code_s=code_s, board_id=b_id),
            f"outputs/sirui/imported/wangly/t0fp-wave3/track-a-factors-20261223/daily_priors_w3_{mkt.lower()}.parquet": sc["daily_priors"],
            f"outputs/sirui/imported/wangly/t0fp-wave3/track-a-raw130-v2-20261223/daily_raw130_w3_{mkt.lower()}.parquet": sc["raw130"],
        }
        if mkt == "XSHE":
            objs["outputs/sirui/imported/wangly/t0fp-wave2/track-c-xshe-clean-bridge-20261223/daily_priors.parquet"] = sc["w2"]
        spy_s3 = _RecordingS3(objs)
        spy_cat = _SpyCatalog()
        bundle_v3 = load_market_panel_compact(
            market=mkt,
            dates=(day_s,),
            admitted_track_a_cols=admitted_cols,
            registry=reg_w4,
            s3=spy_s3,  # type: ignore[arg-type]
            catalog=spy_cat,
            horizons=WAVE4_HORIZONS,
            spot_check_minute_align=False,
            prefetch_workers=1,
            snap_prefix_override=pref_v3,
            cap_depth_proxy_at_400k=False,
        )
        assert all("part-000" not in k for k in spy_s3.requested_keys)
        assert flat_key in spy_cat.source_labels
        assert bundle_v3.audit["snap_layout_v3"] is True
        assert bundle_v3.audit["snap_flat_key_hits"] == 1
        assert bundle_v3.audit["snap_part_key_hits"] == 0
        f_idx = {c: i for i, c in enumerate(bundle_v3.feature_names)}
        # 09:31:00 (row 0) 放行 listingage + AUCTION_TWO_SEG_COLS + ETF_159_LEAD_COLS，严锁 09:35:05 列
        assert np.isfinite(bundle_v3.X[0, f_idx["w3_raw130_var_regime_listingage_001_01"]])
        for c_ok in (*AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS):
            assert np.isfinite(bundle_v3.X[0, f_idx[c_ok]])
        for c_lck in ("w3_d130_auction_imb_rev_0925", "w3_d130_regime_reopen_age_t1", *gap_cols):
            assert np.isnan(bundle_v3.X[0, f_idx[c_lck]])
            assert np.isfinite(bundle_v3.X[1, f_idx[c_lck]])

    # 3) 扁平键缺失时回退到 day={day}/part-000.parquet，且 source_label 与实际命中键一致
    part_key = f"{S3_XSHG_SNAP_V3}/day={day_s}/part-000.parquet"
    sc_sh = _mk_sidecar_bytes("600000", include_w2=False)
    spy_s3_fb = _RecordingS3({
        part_key: _build_snap_v3_60col_bytes(day_s=day_s, code_s="600000", board_id=0),
        "outputs/sirui/imported/wangly/t0fp-wave3/track-a-factors-20261223/daily_priors_w3_xshg.parquet": sc_sh["daily_priors"],
        "outputs/sirui/imported/wangly/t0fp-wave3/track-a-raw130-v2-20261223/daily_raw130_w3_xshg.parquet": sc_sh["raw130"],
    })
    spy_cat_fb = _SpyCatalog()
    b_fb = load_market_panel_compact(
        market="XSHG",
        dates=(day_s,),
        admitted_track_a_cols=admitted_cols,
        registry=reg_w4,
        s3=spy_s3_fb,  # type: ignore[arg-type]
        catalog=spy_cat_fb,
        horizons=WAVE4_HORIZONS,
        spot_check_minute_align=False,
        prefetch_workers=1,
        snap_prefix_override=S3_XSHG_SNAP_V3,
        cap_depth_proxy_at_400k=False,
    )
    assert f"{S3_XSHG_SNAP_V3}/{day_s}.parquet" in spy_s3_fb.requested_keys
    assert part_key in spy_cat_fb.source_labels
    assert b_fb.audit["snap_flat_key_hits"] == 0 and b_fb.audit["snap_part_key_hits"] == 1

    # 4) 旧 XSHG Snap v1 向后兼容（CAUSAL_SNAPSHOT_FEATURE_COLS、4 期限、overrides=None）
    umap_w3, _ = load_authoritative_unlock_manifest(manifest_disk)
    reg_w3 = build_authoritative_plugin_registry(umap_w3, strict=True)
    v1_cols: dict[str, Any] = {
        "date": [day_s],
        "code": ["600000"],
        "market_board": np.array([0], dtype=np.uint8),
        "trigger_kind": np.array([0], dtype=np.uint8),
        "slot_id": np.array([0], dtype=np.uint8),
        "state_flags": np.array([FLAG_BOOK_VALID], dtype=np.uint8),
        "exit_lock_flags": np.array([0], dtype=np.uint32),
        "decision_at_ns": np.array([34_260_000_000_000], dtype=np.int64),
        "pre_bid1": np.array([10.0], dtype=np.float32),
        "pre_ask1": np.array([10.01], dtype=np.float32),
        "last_price": np.array([10.0], dtype=np.float32),
        "turnover_1m_rmb": np.array([1_000_000.0], dtype=np.float32),
        "turnover_3m_rmb": np.array([3_000_000.0], dtype=np.float32),
        "entry_1m_vwap": np.array([10.01], dtype=np.float32),
        "entry_1m_volume": np.array([100_000.0], dtype=np.float32),
        "close_1456_bid1": np.array([10.05], dtype=np.float32),
        "close_1456_ask1": np.array([10.06], dtype=np.float32),
    }
    for c_v1 in CAUSAL_SNAPSHOT_FEATURE_COLS:
        v1_cols.setdefault(c_v1, np.array([1.0], dtype=np.float32))
    for h_v1 in HORIZON_NAMES:
        v1_cols[f"exit_{h_v1}_bid1"] = np.array([10.02], dtype=np.float32)
        v1_cols[f"exit_{h_v1}_ask1"] = np.array([10.03], dtype=np.float32)
        v1_cols[f"exit_{h_v1}_vwap_1m"] = np.array([10.025], dtype=np.float32)
    v1_flat = f"{S3_XSHG_SNAP_V1}/{day_s}.parquet"
    spy_s3_v1 = _RecordingS3({
        v1_flat: _parquet_bytes(pa.table(v1_cols)),
        "outputs/sirui/imported/wangly/t0fp-wave3/track-a-factors-20261223/daily_priors_w3_xshg.parquet": sc_sh["daily_priors"],
        "outputs/sirui/imported/wangly/t0fp-wave3/track-a-raw130-v2-20261223/daily_raw130_w3_xshg.parquet": sc_sh["raw130"],
    })
    spy_cat_v1 = _SpyCatalog()
    b_v1 = load_market_panel_compact(
        market="XSHG",
        dates=(day_s,),
        admitted_track_a_cols=admitted_cols,
        registry=reg_w3,
        s3=spy_s3_v1,  # type: ignore[arg-type]
        catalog=spy_cat_v1,
        horizons=("60m",),
        spot_check_minute_align=False,
        prefetch_workers=1,
        snap_prefix_override=None,
        cap_depth_proxy_at_400k=True,
    )
    assert b_v1.audit["snap_layout_v3"] is False
    assert all("part-000" not in k for k in spy_s3_v1.requested_keys)
    assert "snap_cancel_asym_15s" in b_v1.feature_names and "snap_cancel_asym_60s" in b_v1.feature_names
    assert np.isnan(b_v1.X[0, b_v1.feature_names.index("w3_raw130_var_regime_listingage_001_01")])

    # 5) Step 4.B 阶段 1 (W3) 与阶段 2 (W4) 面板前缀、期限与注册表物理隔离（严禁复用阶段 1 Snap v1）
    s_in = tmp_path / "iso_in"
    s_out = tmp_path / "iso_out"
    s_in.mkdir()
    s_out.mkdir()
    for src in (
        RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json",
        w4_manifest_disk,
        RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json",
        RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json",
        BOOK_JSON_PATH,
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json",
        RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json",
        RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json",
        manifest_disk,
    ):
        (s_in / src.name).write_bytes(src.read_bytes())

    oof_d = ("2024-07-01", "2024-07-02", "2024-09-24", "2024-10-16", "2025-01-02", "2025-02-03", "2025-04-01")
    all_d = ("2024-06-27", "2024-06-28", *oof_d)
    (s_in / "wave3_joint_oof_308d_summary.json").write_text(
        json.dumps({"primary_selection_horizon": "60m", "n_oof_days": len(oof_d), "arms": {}}), encoding="utf-8"
    )
    (s_out / "wenjie_w4_phase_a_readiness_receipt.json").write_text(
        json.dumps({"passed": True, "oof_days_touched": 0}), encoding="utf-8"
    )
    (s_out / "real_warmup117d_w4_capital_curves.json").write_text(
        json.dumps({
            "passed": True, "oof_days_touched": 0, "n_days": 117,
            "locked_oof_knees_by_slice": {"CSI300": {"f_fut_star": 0.2, "credit_star_rmb": 15e6, "curve_b_spot_ratio": 0.95}},
        }),
        encoding="utf-8",
    )

    loader_calls: list[dict[str, Any]] = []
    w3_bundles_seen: dict[str, Any] = {}
    w4_bundles_seen: dict[str, Any] = {}
    w3_regs_seen: dict[str, Any] = {}

    def _spy_loader(**kw: Any) -> MarketPanelBundle:
        mkt_c = str(kw["market"])
        b_c = _make_panel_bundle(
            market=mkt_c,
            dates=tuple(kw["dates"]),
            codes=(("000001",) if mkt_c == "XSHE" else ("600000",)),
            board_ids=((2,) if mkt_c == "XSHE" else (0,)),
            decision_ns_list=(34_800_000_000_000,),
        )
        loader_calls.append({
            "market": mkt_c,
            "snap_prefix_override": kw.get("snap_prefix_override"),
            "horizons": tuple(kw.get("horizons", ())),
            "listingage_unlock_ns": int(kw["registry"].unlock_clock_of("w3_raw130_var_regime_listingage_001_01")),
            "registry_obj": kw["registry"],
            "x_reserve_extra_cols": kw.get("x_reserve_extra_cols"),
            "cap_depth_proxy_at_400k": kw.get("cap_depth_proxy_at_400k"),
            "bundle_obj": b_c,
        })
        return b_c

    def _spy_w3(**kw: Any) -> tuple[list[Any], dict[str, Any]]:
        mkt_c = kw["bundle"].market
        w3_bundles_seen[mkt_c] = kw["bundle"]
        w3_regs_seen[mkt_c] = kw["registry"]
        return [], {}

    def _spy_w4(**kw: Any) -> dict[str, Any]:
        mkt_c = kw["mkt"]
        w4_bundles_seen[mkt_c] = kw["bundle"]
        pk = kw["ckpt_dir"] / f"iso_{mkt_c.lower()}.pkl"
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
    rcpt_iso = execute_wave4_stage(
        stage="step4-b-joint-oof",
        inputs_dir=s_in,
        out_dir=s_out,
        workers=1,
        threads_per_worker=1,
        git_revision="rev_iso",
        authorize_step4b_exam=True,
        allow_formal_trial_ledger_burn=True,
        watch_max_hours=9.0,
        step4b_deps={
            "all_dates": all_d,
            "oof_dates": oof_d,
            "pit_members": pit_m,
            "fut_bundle": fb,
            "panel_loader_fn": _spy_loader,
            "book_slice_model": BookSliceImpactModel(json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))),
            "cost_adapter": object(),
            "w3_signal_gen_fn": _spy_w3,
            "w4_market_runner_fn": _spy_w4,
            "attach_fn": lambda bundle, **kw: {"attached_count": 0},
            "slices": ("CSI300",),
            "expected_w3_oof_days": len(oof_d),
            "enforce_w3_parity": False,
        },
    )
    assert rcpt_iso["passed"] is True
    assert len(loader_calls) == 4
    c0, c1, c2, c3 = loader_calls
    # Stage 1: W3 重放严格隔离在 S3_XSHE_SNAP_V2 / S3_XSHG_SNAP_V1, ('60m',), listingage=09:35:05, reserve=0, cap400k=True
    assert (c0["market"], c0["snap_prefix_override"], c0["horizons"], c0["listingage_unlock_ns"], c0["x_reserve_extra_cols"], c0["cap_depth_proxy_at_400k"]) == (
        "XSHE", S3_XSHE_SNAP_V2, ("60m",), UNLOCK_093505_NS, 0, True
    )
    assert (c1["market"], c1["snap_prefix_override"], c1["horizons"], c1["listingage_unlock_ns"], c1["x_reserve_extra_cols"], c1["cap_depth_proxy_at_400k"]) == (
        "XSHG", S3_XSHG_SNAP_V1, ("60m",), UNLOCK_093505_NS, 0, True
    )
    # Stage 2: W4 严格独立加载 S3_XSHG_SNAP_V4 / S3_XSHE_SNAP_V4, WAVE4_HORIZONS, listingage=0, cap400k=False
    from research.t0_wave3_joint_oof.data_loader import S3_XSHE_SNAP_V4, S3_XSHG_SNAP_V4
    assert (c2["market"], c2["snap_prefix_override"], c2["horizons"], c2["listingage_unlock_ns"], c2["cap_depth_proxy_at_400k"]) == (
        "XSHG", S3_XSHG_SNAP_V4, WAVE4_HORIZONS, 0, False
    )
    assert (c3["market"], c3["snap_prefix_override"], c3["horizons"], c3["listingage_unlock_ns"], c3["cap_depth_proxy_at_400k"]) == (
        "XSHE", S3_XSHE_SNAP_V4, WAVE4_HORIZONS, 0, False
    )
    assert w4_bundles_seen["XSHG"] is not w3_bundles_seen["XSHG"]
    assert w4_bundles_seen["XSHE"] is not w3_bundles_seen["XSHE"]
    assert c2["registry_obj"] is not w3_regs_seen["XSHG"]
    assert c3["registry_obj"] is not w3_regs_seen["XSHE"]
    assert file_sha256(manifest_disk) == expected_manifest_sha


# =============================================================================
# L0-4 & L0-5 + R1-P0-1..R1-P0-7 定向单元测试
# =============================================================================

def test_v1_thin_book_never_f5_locked_or_hazard_poisoned() -> None:
    from research.t0_wave4_joint_oof.physical_invariants_harness import run_thin_book_never_f5_locked_check

    rep = run_thin_book_never_f5_locked_check()
    assert rep["passed"] is True
    for mkt in ("XSHE", "XSHG"):
        m_rep = rep["markets"][mkt]
        assert m_rep["hazard_target"] == 0.0
        assert m_rep["is_f5_locked"] is False
        assert m_rep["suggested_order_rmb"] > 0.0
        assert m_rep["filled_entries"] == 1 and m_rep["filled_exits"] == 1
        assert m_rep["f5_locked_events"] == 0
        assert m_rep["max_conservation_err_rmb"] < 1e-6


def test_v1_minute_staleness_lunch_firewall_rclock0935_and_6betah() -> None:
    from research.t0_wave4_joint_oof.physical_invariants_harness import (
        run_minute_staleness_lunch_firewall_rclock0935_and_6betah_check,
    )

    rep = run_minute_staleness_lunch_firewall_rclock0935_and_6betah_check()
    assert rep["passed"] is True
    assert rep["lunch_firewall_blocked"] is True
    assert rep["stale_90s_blocked"] is True
    assert rep["fresh_1m_sidecar_hit"] is True
    assert rep["rclock0935_masked_sse340_szse344_and_w4s8"] is True
    assert len(rep["beta_h_6_horizons_loaded_distinguishably"]) == 6


def test_r1_p0_1_l2_v3_join_pm_wake_1455_and_cluster_rep_selection() -> None:
    from research.t0_wave3_joint_oof.data_loader import (
        PM_WAKE_MAX_V4_NS,
        PM_EXIT_SESS_V4_NS,
        _exit_decision_ns_v4,
        _join_l2_by_code_decision_ns,
    )
    from research.t0_wave4_joint_oof.decay_curve_engine import _select_clusters_no_clone

    # 1) _exit_decision_ns_v4 支持 14:55:00 并封顶 14:56:00
    t_1455 = PM_WAKE_MAX_V4_NS
    ex_3m = _exit_decision_ns_v4(np.array([t_1455], dtype=np.int64), 0)
    assert int(ex_3m[0]) == PM_EXIT_SESS_V4_NS

    # 2) L2 v3 精确 (code, decision_at_ns) 连接覆盖 Grid18 与 Wakeup，违规立即抛 CausalLeakageError
    t_w1 = 36_012_000_000_000
    t_w2 = 36_045_000_000_000
    l2_ok = pa.table({
        "code": ["000001", "000001"],
        "decision_at_ns": np.array([t_w1, t_w2], dtype=np.int64),
        "valid_mask": np.array([1, 1], dtype=np.int32),
        "max_l2_available_at_ns": np.array([t_w1, t_w2 - 1_000], dtype=np.int64),
        "l2_pre60s_parent_order_net_buy_ratio": np.array([0.4, -0.3], dtype=np.float32),
        "l2_pre60s_parent_order_concentration_top5": np.array([0.5, 0.6], dtype=np.float32),
        "l2_pre60s_cancel_age_lt1s_limit_spoof_share": np.array([0.1, 0.2], dtype=np.float32),
        "l2_pre60s_cancel_age_gt10s_collapse_asym": np.array([0.0, 0.1], dtype=np.float32),
        "l2_pre60s_active_sweep_minus_passive_asym": np.array([0.2, -0.2], dtype=np.float32),
    })
    mat, vm = _join_l2_by_code_decision_ns(
        np.array(["000001", "000001", "000001"], dtype=object),
        np.array([t_w1, t_w2, t_w2 + 1000], dtype=np.int64),
        l2_ok,
    )
    assert np.isclose(mat[0, 0], 0.4) and np.isclose(mat[1, 0], -0.3) and np.isnan(mat[2, 0])
    assert vm.tolist() == [1.0, 1.0, 0.0]

    l2_bad = l2_ok.set_column(
        3, "max_l2_available_at_ns", pa.array([t_w1 + 1, t_w2], type=pa.int64())
    )
    with pytest.raises(CausalLeakageError):
        _join_l2_by_code_decision_ns(
            np.array(["000001"], dtype=object),
            np.array([t_w1], dtype=np.int64),
            l2_bad,
        )

    # 3) _select_clusters_no_clone 保留 3m/5m 短期限敏感特征并将早盘静态代表封顶 <= 24
    rng = np.random.default_rng(11)
    n = 300
    f_short = rng.normal(size=n)
    f_clone = f_short + rng.normal(scale=0.05, size=n)  # 高相关同一簇
    y_3m = f_short * 10.0 + rng.normal(scale=0.5, size=n)
    y_sess = rng.normal(scale=10.0, size=n)  # 与 f_short 无关
    morning_cols = rng.normal(size=(n, 35))
    Z = np.column_stack([f_short, f_clone, morning_cols]).astype(np.float32)
    f_names = ["f_short_best", "f_clone_worse", *[f"sse_m_{i:02d}__win_0930_0935" for i in range(35)]]
    adm, meta = _select_clusters_no_clone(
        Z,
        f_names,
        y_targets_by_h={"3m": y_3m, "session_end": y_sess},
        clone_threshold=0.95,
        max_morning_static_reps=24,
    )
    assert meta["scoring_mode"] == "multi_horizon_entry_and_hazard_max_abs_corr"
    assert meta["morning_static_kept"] <= 24
    assert meta["morning_static_capped_count"] >= 11
    assert 0 in adm or 1 in adm
    assert sum(1 for nm in meta["admitted_names"] if nm.startswith("sse_m_")) <= 24


def test_r1_p0_2_stock_ex_ante_sweep_curve_and_t3_depth_truncation() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import W4ConcaveSizingSpec
    from research.t0_wave4_joint_oof.continuous_sizing import (
        build_stock_ex_ante_sweep_curve,
        evaluate_q_execution_and_objective,
    )

    fb_curve = (np.array([0.0, 100_000.0]), np.array([2.0, 10.0]))
    # 个股事前阶梯构造 + 超出 100k 锚点严格凸二次递增惩罚
    xs, ys = build_stock_ex_ante_sweep_curve(3.0, 9.0, 250_000.0, base_half_spread_bp=2.0, fallback_book_curve=fb_curve)
    np.testing.assert_allclose(xs, [0.0, 25_000.0, 100_000.0, 250_000.0])
    assert float(ys[3]) > 23.0
    np.testing.assert_allclose(ys, [2.0, 5.0, 11.0, 35.375])

    # 缺失时回退 book.json
    got_fb = build_stock_ex_ante_sweep_curve(float("nan"), 9.0, 250_000.0, base_half_spread_bp=2.0, fallback_book_curve=fb_curve)
    assert got_fb is fb_curve

    # t0+3s 实际十档深度截断 entry_filled_ratio（仅在成交阶段生效）
    sp = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
        gross_edge_lcb_bp=40.0, horizon_minutes=15.0, d10_opp_rmb=200_000.0,
        prior_20d_3m_turnover_med_rmb=1_000_000.0, phi=0.70, base_half_spread_bp=2.0,
        entry_base_px=10.0, realized_entry_base_px=10.0, realized_entry_d10_rmb=50_000.0,
        bid1=9.998, ask1=10.002, last_px=10.0,
        book_entry_curve_xs=tuple(float(v) for v in xs),
        book_entry_curve_ys=tuple(float(v) for v in ys),
    )
    ev_ex_ante = evaluate_q_execution_and_objective(spec=sp, qty=10_000, use_realized_entry_sweep=False)
    ev_exec = evaluate_q_execution_and_objective(spec=sp, qty=10_000, exit_base_px=10.04, use_realized_entry_sweep=True)
    assert ev_ex_ante.entry_filled_ratio == pytest.approx(1.0)
    assert ev_exec.entry_filled_ratio == pytest.approx(0.5, abs=1e-9)


def test_r1_p0_4_inline_horizon_shortening_and_dynamic_bellman() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import DEFAULT_ACK_LAG_NS, W4ConcaveSizingSpec
    from research.t0_wave4_joint_oof.continuous_sizing import solve_batch_waterfilling_q_star

    # 资金充裕选高总利 60m；资金受限时 λ_t > 0 自动缩短至高周转 5m
    spec_5m = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
        gross_edge_lcb_bp=40.0, horizon_minutes=5.0, d10_opp_rmb=2_000_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=2.0,
        edge_is_base_spread_net=True, entry_base_px=10.0, bid1=9.998, ask1=10.002, last_px=10.0,
        horizon_tag="5m", expected_f5_tail_loss_bp=220.0,
    )
    spec_60m = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
        gross_edge_lcb_bp=48.0, horizon_minutes=60.0, d10_opp_rmb=2_000_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=2.0,
        edge_is_base_spread_net=True, entry_base_px=10.0, bid1=9.998, ask1=10.002, last_px=10.0,
        horizon_tag="60m", expected_f5_tail_loss_bp=220.0,
    )
    cands = [
        {"code": f"00000{i}", "spec": spec_60m, "horizon_specs": {"5m": spec_5m, "60m": spec_60m}, "uncommitted_sellable_shares": 100_000}
        for i in range(1, 5)
    ]
    wf_rich = solve_batch_waterfilling_q_star(cands, avail_purchasing_power_rmb=50_000_000.0)
    assert wf_rich["lambda_t_rmb_per_rmb"] == 0.0
    assert all(a["selected_horizon"] == "60m" for a in wf_rich["allocations"])

    wf_tight = solve_batch_waterfilling_q_star(cands, avail_purchasing_power_rmb=180_000.0)
    assert wf_tight["cash_constrained"] is True and wf_tight["lambda_t_rmb_per_rmb"] > 0.0
    assert any(a["selected_horizon"] == "5m" for a in wf_tight["allocations"])
    assert wf_tight["total_encumbered_rmb"] <= 180_000.0 + 1e-6

    # 账簿内联动态 Bellman 停时使用实际成交股数与统一 fold_km E[L_F5]
    t0 = 10 * 3600 * 1_000_000_000
    t_ck = t0 + 120 * 1_000_000_000
    t_ex = t0 + 3600 * 1_000_000_000
    sig = CandidateSignal(
        date="2024-06-24", decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
        exit_at_ns=t_ex, horizon_tag="60m", code="000001", market="XSHE", board="00",
        pool_slice="CSI300", regime_source="grid18", side="buy",
        resid_edge_bp=40.0, resid_edge_lcb_bp=40.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=40.0,
        exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0, net_edge_lcb_bp=32.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=2_000_000.0,
        suggested_order_rmb=50_000.0, ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.04,
        order_limit_px=10.2, w4_sizing_spec=spec_60m,
        w4_horizon_specs={"5m": spec_5m, "60m": spec_60m},
        w4_horizon_exec_meta={
            "5m": {"exit_at_ns": t0 + 300 * 1_000_000_000, "exit_snap_ns": t0 + 300 * 1_000_000_000},
            "60m": {"exit_at_ns": t_ex, "exit_snap_ns": t_ex},
        },
        w4_expected_f5_tail_loss_bp_by_h={"5m": 220.0, "60m": 220.0},
        w4_bellman_checkpoints=(
            {
                "sub_t_ns": t_ck,
                "clock_source": "unified_intraday",
                "mark_price": 10.01,
                "sub_cont_map": {"15m": -40.0},
                "sub_haz_map": {"15m": 0.10},
                "c_sweep_now_bp": 4.0,
                "c_maker_by_horizon_bp": 2.0,
                "sub_exit_locked_t3": False,
                "sub_exit_exec_px": 10.01,
            },
            {
                "sub_t_ns": t_ck + 60 * 1_000_000_000,
                "clock_source": "unified_intraday",
                "mark_price": 10.01,
                "sub_cont_map": {"15m": -40.0},
                "sub_haz_map": {"15m": 0.10},
                "c_sweep_now_bp": 4.0,
                "c_maker_by_horizon_bp": 2.0,
                "sub_exit_locked_t3": False,
                "sub_exit_exec_px": 10.01,
            },
        ),
    )
    ld = DynamicT1RelayLedger(
        current_date="2024-06-24", initial_equity_rmb=100_000_000.0,
        initial_free_cash_rmb=5_000_000.0, initial_settled_shares={"000001": 9_500_000},
        initial_marks={"000001": 10.0}, limit_up_prices={"000001": 11.0}, limit_down_prices={"000001": 9.0},
        code_boards={"000001": "00"}, ack_lag_ns=DEFAULT_ACK_LAG_NS,
    )
    res_b = ld.run_signal_stream(
        trading_dates=["2024-06-24"], signals=[sig],
        daily_close_marks={"2024-06-24": {"000001": 10.0}},
        daily_limit_ups={"2024-06-24": {"000001": 11.0}},
        daily_limit_downs={"2024-06-24": {"000001": 9.0}},
        enable_w4_waterfilling_q_star=True,
    )
    assert res_b["summary"]["w4_inline_bellman_stops"] == 1
    assert res_b["summary"]["max_conservation_err_rmb"] < 1e-6


def test_r1_p0_5_multi_incumbent_waterline_replacement() -> None:
    from research.t0_relay_ledger.dynamic_t1_ledger import DEFAULT_ACK_LAG_NS, W4ConcaveSizingSpec

    day_s = "2024-06-24"
    t0 = 10 * 3600 * 1_000_000_000
    t1 = t0 + 60 * 1_000_000_000
    t_ex = t0 + 3600 * 1_000_000_000

    # 两只弱老仓各占 ~90k，单卖任一只不足以全额资助强挑战者 B (~180k)
    def _mk_sig(code: str, t_dec: int, edge_bp: float, order_rmb: float, max_not: float) -> CandidateSignal:
        sp = W4ConcaveSizingSpec(
            board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
            gross_edge_lcb_bp=edge_bp, horizon_minutes=60.0, d10_opp_rmb=2_000_000.0,
            prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=1.0,
            max_entry_notional_rmb=max_not, edge_is_base_spread_net=True,
            entry_base_px=10.0, bid1=9.999, ask1=10.001, last_px=10.0,
        )
        return CandidateSignal(
            date=day_s, decision_at_ns=t_dec, info_available_at_ns=t_dec - 1_000_000_000,
            exit_at_ns=t_ex, horizon_tag="60m", code=code, market="XSHE", board="00",
            pool_slice="CSI300", regime_source="grid18", side="buy",
            resid_edge_bp=edge_bp * 0.2, resid_edge_lcb_bp=edge_bp * 0.2, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=edge_bp,
            exec_mode="ioc_sweep", cost_est_bp=8.0, cost_ucb_bp=8.0, net_edge_lcb_bp=edge_bp - 8.0,
            prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=2_000_000.0,
            suggested_order_rmb=order_rmb, ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.02,
            order_limit_px=10.2, w4_sizing_spec=sp,
        )

    s_a1 = _mk_sig("000001", t0, 20.0, 90_000.0, 90_000.0)
    s_a2 = _mk_sig("000002", t0, 20.0, 90_000.0, 90_000.0)
    s_b = _mk_sig("000003", t1, 120.0, 180_000.0, 200_000.0)

    def _quote() -> dict[str, np.ndarray]:
        return {
            "decision_at_ns": np.array([t0, t1], dtype=np.int64),
            "pre_bid1": np.array([10.0, 10.0], dtype=np.float32),
            "pre_ask1": np.array([10.002, 10.002], dtype=np.float32),
            "entry_next_bid1": np.array([10.0, 10.0], dtype=np.float32),
            "entry_next_ask1": np.array([10.002, 10.002], dtype=np.float32),
            "entry_buy_sweep_extra_bp": np.array([0.0, 0.0], dtype=np.float32),
            "entry_sell_sweep_extra_bp": np.array([0.0, 0.0], dtype=np.float32),
            "state_flags": np.array([FLAG_BOOK_VALID, FLAG_BOOK_VALID], dtype=np.uint8),
            "pre_d10_ask_rmb": np.array([2_000_000.0, 2_000_000.0], dtype=np.float32),
            "pre_d10_bid_rmb": np.array([2_000_000.0, 2_000_000.0], dtype=np.float32),
        }

    quotes = {(day_s, c): _quote() for c in ("000001", "000002", "000003")}
    ld = DynamicT1RelayLedger(
        current_date=day_s, initial_equity_rmb=3_190_000.0,
        initial_free_cash_rmb=190_000.0,
        initial_settled_shares={"000001": 100_000, "000002": 100_000, "000003": 100_000},
        initial_marks={"000001": 10.0, "000002": 10.0, "000003": 10.0},
        limit_up_prices={"000001": 11.0, "000002": 11.0, "000003": 11.0},
        limit_down_prices={"000001": 9.0, "000002": 9.0, "000003": 9.0},
        code_boards={"000001": "00", "000002": "00", "000003": "00"},
        ack_lag_ns=DEFAULT_ACK_LAG_NS,
    )
    res_rep = ld.run_signal_stream(
        trading_dates=[day_s], signals=[s_a1, s_a2, s_b],
        daily_close_marks={day_s: {"000001": 10.0, "000002": 10.0, "000003": 10.0}},
        daily_limit_ups={day_s: {"000001": 11.0, "000002": 11.0, "000003": 11.0}},
        daily_limit_downs={day_s: {"000001": 9.0, "000002": 9.0, "000003": 9.0}},
        intraday_panel_quotes=quotes,
        enable_w4_waterfilling_q_star=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=50.0,
    )
    sm = res_rep["summary"]
    assert sm["w4_rmb_replacement_triggered_count"] == 1
    assert sm["w4_multi_incumbent_replacements"] == 1
    assert sm["w4_replacement_incumbents_evicted_total"] == 2
    assert sm["w4_rmb_replacement_executed_count"] == 1
    assert sm["max_conservation_err_rmb"] < 1e-6

    # 迟滞门控反例：过高 switch_hysteresis_rmb 必须阻止换仓
    ld_no = DynamicT1RelayLedger(
        current_date=day_s, initial_equity_rmb=3_190_000.0,
        initial_free_cash_rmb=190_000.0,
        initial_settled_shares={"000001": 100_000, "000002": 100_000, "000003": 100_000},
        initial_marks={"000001": 10.0, "000002": 10.0, "000003": 10.0},
        limit_up_prices={"000001": 11.0, "000002": 11.0, "000003": 11.0},
        limit_down_prices={"000001": 9.0, "000002": 9.0, "000003": 9.0},
        code_boards={"000001": "00", "000002": "00", "000003": "00"},
        ack_lag_ns=DEFAULT_ACK_LAG_NS,
    )
    res_no = ld_no.run_signal_stream(
        trading_dates=[day_s], signals=[s_a1, s_a2, s_b],
        daily_close_marks={day_s: {"000001": 10.0, "000002": 10.0, "000003": 10.0}},
        daily_limit_ups={day_s: {"000001": 11.0, "000002": 11.0, "000003": 11.0}},
        daily_limit_downs={day_s: {"000001": 9.0, "000002": 9.0, "000003": 9.0}},
        intraday_panel_quotes=quotes,
        enable_w4_waterfilling_q_star=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=50_000.0,
    )
    assert res_no["summary"]["w4_rmb_replacement_triggered_count"] == 0
    assert res_no["summary"]["max_conservation_err_rmb"] < 1e-6


def test_v1_inline_bellman_stop_ioc_sweep_identity_and_future_invariance() -> None:
    """B1/B2 对抗性单测：事前 ex_ante_expected_net_pnl_rmb 零前视 + 内联 Bellman 动态重算与 100% IOC 同尺恒等式。"""
    from dataclasses import replace as _replace
    from research.t0_relay_ledger.dynamic_t1_ledger import DEFAULT_ACK_LAG_NS, W4ConcaveSizingSpec
    from research.t0_wave4_joint_oof.continuous_sizing import (
        build_stock_ex_ante_sweep_curve,
        evaluate_q_execution_and_objective,
        solve_batch_waterfilling_q_star,
    )

    # --- B1: 多期限与单期限 ex_ante_expected_net_pnl_rmb 对 realized_* 毒值完全不变 ---
    base_5m = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
        gross_edge_lcb_bp=40.0, horizon_minutes=5.0, d10_opp_rmb=400_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.0,
        horizon_tag="5m", expected_f5_tail_loss_bp=220.0,
        realized_entry_base_px=10.01, realized_entry_sweep_extra_bp=2.0,
        realized_entry_d10_rmb=400_000.0, realized_exit_base_px=10.05,
    )
    base_15m = _replace(base_5m, gross_edge_lcb_bp=55.0, horizon_minutes=15.0, horizon_tag="15m", realized_exit_base_px=10.065)
    pois_5m = _replace(
        base_5m, realized_entry_base_px=99999.0, realized_entry_sweep_extra_bp=99999.0,
        realized_entry_d10_rmb=99999.0, realized_exit_base_px=99999.0,
    )
    pois_15m = _replace(
        base_15m, realized_entry_base_px=99999.0, realized_entry_sweep_extra_bp=99999.0,
        realized_entry_d10_rmb=99999.0, realized_exit_base_px=99999.0,
    )
    mh_clean = solve_batch_waterfilling_q_star(
        [{"code": "000001", "spec": base_15m, "horizon_specs": {"5m": base_5m, "15m": base_15m}, "uncommitted_sellable_shares": 100_000}],
        avail_purchasing_power_rmb=200_000.0,
    )["allocations"][0]
    mh_pois = solve_batch_waterfilling_q_star(
        [{"code": "000001", "spec": pois_15m, "horizon_specs": {"5m": pois_5m, "15m": pois_15m}, "uncommitted_sellable_shares": 100_000}],
        avail_purchasing_power_rmb=200_000.0,
    )["allocations"][0]
    assert mh_clean["q_star"] > 0 and mh_clean["q_star"] == mh_pois["q_star"]
    assert mh_clean["ex_ante_expected_net_pnl_rmb"] == mh_pois["ex_ante_expected_net_pnl_rmb"]
    assert mh_clean["eval_result"].expected_net_pnl_rmb != mh_pois["eval_result"].expected_net_pnl_rmb

    sh_clean = solve_batch_waterfilling_q_star(
        [{"code": "000001", "spec": base_15m, "uncommitted_sellable_shares": 100_000}],
        avail_purchasing_power_rmb=200_000.0,
    )["allocations"][0]
    sh_pois = solve_batch_waterfilling_q_star(
        [{"code": "000001", "spec": pois_15m, "uncommitted_sellable_shares": 100_000}],
        avail_purchasing_power_rmb=200_000.0,
    )["allocations"][0]
    assert sh_clean["q_star"] > 0 and sh_clean["q_star"] == sh_pois["q_star"]
    assert sh_clean["ex_ante_expected_net_pnl_rmb"] == sh_pois["ex_ante_expected_net_pnl_rmb"]
    assert sh_clean["eval_result"].expected_net_pnl_rmb != sh_pois["eval_result"].expected_net_pnl_rmb

    # --- B2 (i): sub_t_ns + 3s 执行字段投毒（含锁板变体）下内联决策逐位不变 ---
    day_s = "2024-06-24"
    t0 = 10 * 3600 * 1_000_000_000
    t_ck_hold = t0 + 120 * 1_000_000_000
    t_ck_exit = t0 + 240 * 1_000_000_000
    t_ex_60m = t0 + 3600 * 1_000_000_000
    sw_curve = build_stock_ex_ante_sweep_curve(4.0, 18.0, 200_000.0, base_half_spread_bp=10.0)
    assert sw_curve is not None
    sw_xs = tuple(float(v) for v in sw_curve[0])
    sw_ys = tuple(float(v) for v in sw_curve[1])

    def _run_bm_case(
        *,
        side: str,
        free_cash_rmb: float,
        max_entry_notional_rmb: float,
        touch_px: float,
        exit_sweep_bp: float,
        exit_d10_rmb: float,
        poison_post_t3: bool,
        locked_t3_variant: bool = False,
        bogus_static_c_sweep: float = 999.0,
        entry_base_px: float | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        eb = entry_base_px if entry_base_px is not None else (10.01 if side == "buy" else 9.99)
        sp_5m = W4ConcaveSizingSpec(
            board="00", side=side, ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
            gross_edge_lcb_bp=40.0, horizon_minutes=5.0, d10_opp_rmb=200_000.0,
            prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
            max_entry_notional_rmb=max_entry_notional_rmb,
            edge_is_base_spread_net=True, entry_base_px=eb, bid1=9.99, ask1=10.01, last_px=10.0,
            book_entry_curve_xs=sw_xs, book_entry_curve_ys=sw_ys,
            book_exit_curve_xs=sw_xs, book_exit_curve_ys=sw_ys,
            horizon_tag="5m", expected_f5_tail_loss_bp=220.0,
        )
        sp_60m = _replace(sp_5m, gross_edge_lcb_bp=55.0, horizon_minutes=60.0, horizon_tag="60m")
        post_touch = 99999.0 if poison_post_t3 else touch_px
        post_sw = 99999.0 if poison_post_t3 else exit_sweep_bp
        post_d10 = 99999.0 if poison_post_t3 else exit_d10_rmb
        post_f5_px = 99999.0 if poison_post_t3 else (10.05 if locked_t3_variant else None)
        ck_base = {
            "clock_source": "unified_intraday",
            "mark_price": 10.0,
            "sub_pre_bid1": 9.99,
            "sub_pre_ask1": 10.01,
            "sub_spread_bp": 20.0,
            "sub_pre_d10_opp_rmb": 200_000.0,
            "sub_pre_sweep_25k_bp": 4.0,
            "sub_pre_sweep_100k_bp": 18.0,
            "ld_px": 9.0,
            "lu_px": 11.0,
            "c_sweep_now_bp": bogus_static_c_sweep,
            "c_maker_by_horizon_bp": bogus_static_c_sweep,
            "sub_exit_touch_px": post_touch,
            "sub_exit_sweep_extra_bp": post_sw,
            "sub_exit_d10_rmb": post_d10,
            "sub_exit_locked_t3": locked_t3_variant,
            "f5_settle_date": ("2024-06-25" if locked_t3_variant else None),
            "f5_settle_clock_ns": ((9 * 3600 + 35 * 60) * 1_000_000_000 if locked_t3_variant else None),
            "f5_settle_px": post_f5_px,
        }
        sig_bm = CandidateSignal(
            date=day_s, decision_at_ns=t0, info_available_at_ns=t0 - 1_000_000_000,
            exit_at_ns=t_ex_60m, horizon_tag="60m", code="000001", market="XSHE", board="00",
            pool_slice="CSI300", regime_source="unified_intraday", side=side,
            resid_edge_bp=55.0, resid_edge_lcb_bp=55.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=55.0,
            exec_mode="ioc_sweep", cost_est_bp=20.0, cost_ucb_bp=20.0, net_edge_lcb_bp=35.0,
            prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=200_000.0,
            suggested_order_rmb=35_000.0, ref_price=10.0, entry_exec_px=eb, exit_exec_px=touch_px,
            order_limit_px=(10.2 if side == "buy" else 9.8),
            w4_sizing_spec=sp_60m,
            w4_horizon_specs={"5m": sp_5m, "60m": sp_60m},
            w4_horizon_exec_meta={
                "5m": {"exit_at_ns": t0 + 300 * 1_000_000_000, "exit_snap_ns": t0 + 300 * 1_000_000_000},
                "60m": {"exit_at_ns": t_ex_60m, "exit_snap_ns": t_ex_60m},
            },
            w4_expected_f5_tail_loss_bp_by_h={"5m": 220.0, "60m": 220.0},
            w4_bellman_checkpoints=(
                {**ck_base, "sub_t_ns": t_ck_hold, "sub_cont_map": {"15m": 30.0}, "sub_haz_map": {"15m": 0.01}},
                {**ck_base, "sub_t_ns": t_ck_exit, "sub_cont_map": {"15m": -45.0}, "sub_haz_map": {"15m": 0.12}},
                {**ck_base, "sub_t_ns": t_ck_exit + 60 * 1_000_000_000, "sub_cont_map": {"15m": -45.0}, "sub_haz_map": {"15m": 0.12}},
            ),
        )
        ld_bm = DynamicT1RelayLedger(
            current_date=day_s, initial_equity_rmb=90_000_000.0 + free_cash_rmb,
            initial_free_cash_rmb=free_cash_rmb,
            initial_settled_shares={"000001": 9_000_000},
            initial_marks={"000001": 10.0},
            limit_up_prices={"000001": 11.0},
            limit_down_prices={"000001": 9.0},
            code_boards={"000001": "00"},
            ack_lag_ns=DEFAULT_ACK_LAG_NS,
            record_history=True,
        )
        res = ld_bm.run_signal_stream(
            trading_dates=[day_s], signals=[sig_bm],
            daily_close_marks={day_s: {"000001": 10.0}},
            daily_limit_ups={day_s: {"000001": 11.0}},
            daily_limit_downs={day_s: {"000001": 9.0}},
            enable_w4_waterfilling_q_star=True,
        )
        return res, ld_bm.w4_inline_bellman_eval_trace

    def _dec_sig(tr: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [
            (r["sub_t_ns"], r["qty"], r["action"], r["reason"], r["c_sweep_live_bp"], r["c_maker_live_bp"], r["delta_v_rmb"])
            for r in tr
        ]

    res_buy_clean, tr_buy_clean = _run_bm_case(
        side="buy", free_cash_rmb=5_000_000.0, max_entry_notional_rmb=1_000_000.0,
        touch_px=9.98, exit_sweep_bp=15.0, exit_d10_rmb=200_000.0, poison_post_t3=False,
    )
    res_buy_pois, tr_buy_pois = _run_bm_case(
        side="buy", free_cash_rmb=5_000_000.0, max_entry_notional_rmb=1_000_000.0,
        touch_px=9.98, exit_sweep_bp=15.0, exit_d10_rmb=200_000.0, poison_post_t3=True,
    )
    res_buy_lck, tr_buy_lck = _run_bm_case(
        side="buy", free_cash_rmb=5_000_000.0, max_entry_notional_rmb=1_000_000.0,
        touch_px=9.98, exit_sweep_bp=15.0, exit_d10_rmb=200_000.0, poison_post_t3=False, locked_t3_variant=True,
    )
    assert res_buy_clean["summary"]["w4_inline_bellman_stops"] == 1
    assert res_buy_pois["summary"]["w4_inline_bellman_stops"] == 1
    assert res_buy_lck["summary"]["w4_inline_bellman_stops"] == 1
    assert _dec_sig(tr_buy_clean) == _dec_sig(tr_buy_pois)
    assert _dec_sig(tr_buy_clean) == _dec_sig(tr_buy_lck)

    # --- B2 (ii): c_sweep_live_bp 随实时 leg.remaining_shares 缩放，忽略静态 999.0 ---
    _res_small, tr_small = _run_bm_case(
        side="buy", free_cash_rmb=12_000.0, max_entry_notional_rmb=1_000_000.0,
        touch_px=9.98, exit_sweep_bp=15.0, exit_d10_rmb=200_000.0, poison_post_t3=False,
    )
    q_small = int(tr_small[0]["qty"])
    q_large = int(tr_buy_clean[0]["qty"])
    cs_small = float(tr_small[0]["c_sweep_live_bp"])
    cs_large = float(tr_buy_clean[0]["c_sweep_live_bp"])
    assert 0 < q_small < q_large
    assert 0.0 < cs_small < cs_large < 999.0

    # --- B2 (iii): 买卖双侧内联 Bellman 100% IOC 止损成交价与净 PnL 与 evaluate_q_execution_and_objective 误差 < 1e-6 RMB ---
    for side_chk, touch_chk in (("buy", 9.98), ("sell", 10.02)):
        res_s, tr_s = _run_bm_case(
            side=side_chk, free_cash_rmb=5_000_000.0, max_entry_notional_rmb=1_000_000.0,
            touch_px=touch_chk, exit_sweep_bp=15.0, exit_d10_rmb=200_000.0, poison_post_t3=False,
        )
        exit_rec = tr_s[-1]
        assert exit_rec["action"] == "exit" and exit_rec["stop_exec_px"] is not None
        stop_px = float(exit_rec["stop_exec_px"])
        qty_s = int(exit_rec["qty"])
        if side_chk == "buy":
            assert stop_px < touch_chk
        else:
            assert stop_px > touch_chk
        ref_spec = W4ConcaveSizingSpec(
            board="00", side=side_chk, ref_price=10.0, limit_down_px=9.0, limit_up_px=11.0,
            gross_edge_lcb_bp=55.0, horizon_minutes=60.0, d10_opp_rmb=200_000.0,
            prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
            calibrated_maker_cap_rmb=0.0, maker_exit_curve_xs=None, maker_exit_curve_ys=None,
            edge_is_base_spread_net=True, entry_base_px=(10.01 if side_chk == "buy" else 9.99),
            bid1=9.99, ask1=10.01, last_px=10.0,
            book_entry_curve_xs=sw_xs, book_entry_curve_ys=sw_ys,
            book_exit_curve_xs=sw_xs, book_exit_curve_ys=sw_ys,
            realized_exit_base_px=touch_chk, realized_exit_sweep_extra_bp=15.0,
        )
        ev_ref = evaluate_q_execution_and_objective(
            spec=ref_spec, qty=qty_s, exit_base_px=touch_chk,
            use_realized_entry_sweep=False, use_realized_exit_sweep=True,
        )
        assert abs(stop_px - float(ev_ref.exit_exec_px)) < 1e-12
        assert abs(float(res_s["summary"]["pure_t0_net_pnl_rmb"]) - float(ev_ref.expected_net_pnl_rmb)) < 1e-6
        assert float(res_s["summary"]["max_conservation_err_rmb"]) < 1e-6
