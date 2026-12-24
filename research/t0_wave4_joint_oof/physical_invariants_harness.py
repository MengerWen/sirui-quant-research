"""波次 4 Layer-0 物理不变量与单账本恒等式自动化防呆检验套件（L0-1..L0-3）。

提供三项可机读、零 SQL、零裸读 Parquet 的硬防呆能力：
1. L0-1 黑箱未来投毒不变性检验（含正控制）：替换 > t0 的扫单冲击、未来 F5 锁板位、
   当日收盘价与 T+1 数据，断言 <= t0 唤醒掩码、特征、(h*, q*) 与日涨跌停价逐位不变；
2. L0-2 零 Alpha 单账本三方恒等式检验：恒定价 P(t)==10.00（含已知价差/冲击/封板率）
   与正边际 q*>0 端到端跑通 label -> q* -> DynamicT1RelayLedger，断言预期净收益 RMB ==
   优化器目标值 RMB == 账簿实结净 PnL RMB（误差 < 1e-6 RMB），且释放时间 >= t_fill + ack_lag；
3. L0-3 V5 单页接缝归因表生成与零证券代码校验。
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import numpy as np

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import CausalLeakageError
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
    DynamicT1RelayLedger,
    INITIAL_EQUITY_RMB,
    W4ConcaveSizingSpec,
)
from research.t0_track_b.panel_v2_schema import (
    FLAG_BOOK_VALID,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
)
from research.t0_wave3_joint_oof.data_loader import load_authoritative_pit_daily_limits_and_adj

from .continuous_sizing import (
    evaluate_q_execution_and_objective,
    expected_100k_entry_sweep_extra_bp,
    solve_optimal_order_shares_q_star,
)
from .decay_curve_engine import (
    _apply_lcb_calibration,
    build_dual_anchor_horizon_targets,
    calibrate_post_selection_horizon_d_val,
)
from .orchestrator import (
    _build_signals_from_predictions,
    compute_w4_unbiased_wakeup_masks,
)
from .stopping_and_replacement import StoppingAndReplacementConfig

SECOND_NS = 1_000_000_000
MINUTE_NS = 60 * SECOND_NS
SEAM_TABLE_SCHEMA = "t0fp.wave4.seam_attribution_table.v1"


def _make_poison_test_bundle(*, poison_future: bool, inject_leak: bool = False) -> tuple[Any, dict[str, bytes]]:
    """构造用于 L0-1 黑箱未来投毒的确定性 2 日双行合成面板与内存 daily_ref Parquet。"""
    import io
    import pyarrow as pa
    import pyarrow.parquet as pq

    dates = ("2024-06-24", "2024-06-25")
    t0 = 10 * 3600 * SECOND_NS
    t_exit_5m = t0 + 5 * MINUTE_NS
    t_exit_15m = t0 + 15 * MINUTE_NS
    t_exit_60m = t0 + 60 * MINUTE_NS

    # Day 0 row 0: causal decision row; Day 1 row 1: future T+1 row
    en_buy_sw = np.array([99999.0 if poison_future else 1.5, 99999.0 if poison_future else 2.0], dtype=np.float32)
    en_sell_sw = np.array([99999.0 if poison_future else 1.5, 99999.0 if poison_future else 2.0], dtype=np.float32)
    en_bid1 = np.array([9.99, 99999.0 if poison_future else 9.99], dtype=np.float32)
    en_ask1 = np.array([10.01, 99999.0 if poison_future else 10.01], dtype=np.float32)
    sf_0 = FLAG_BOOK_VALID | (FLAG_ENTRY_NEXT_BUY_LOCKED | FLAG_ENTRY_NEXT_SELL_LOCKED if poison_future else 0)
    state_flags = np.array([sf_0, FLAG_BOOK_VALID], dtype=np.uint8)
    close_d0 = 99999.0 if poison_future else 10.05
    close_d1 = 99999.0 if poison_future else 10.20

    # 仅在人为正控制 (inject_leak=True) 下把未来投毒写入 <= t0 的 pre_d10 / pre_ask1
    pre_ask_0 = (99999.0 if (poison_future and inject_leak) else 10.01)
    pre_d10_ask_0 = (500.0 if (poison_future and inject_leak) else 800_000.0)

    exit_data = {
        "3m": {
            "bid1": np.array([10.02, close_d1], dtype=np.float32),
            "ask1": np.array([10.04, close_d1 + 0.02], dtype=np.float32),
            "buy_locked": np.array([poison_future, False], dtype=bool),
            "sell_locked": np.array([poison_future, False], dtype=bool),
            "exit_at_ns": np.array([t0 + 3 * MINUTE_NS, t0 + 3 * MINUTE_NS], dtype=np.int64),
        },
        "5m": {
            "bid1": np.array([10.03, close_d1], dtype=np.float32),
            "ask1": np.array([10.05, close_d1 + 0.02], dtype=np.float32),
            "buy_locked": np.array([poison_future, False], dtype=bool),
            "sell_locked": np.array([poison_future, False], dtype=bool),
            "exit_at_ns": np.array([t_exit_5m, t_exit_5m], dtype=np.int64),
        },
        "15m": {
            "bid1": np.array([10.05, close_d1], dtype=np.float32),
            "ask1": np.array([10.07, close_d1 + 0.02], dtype=np.float32),
            "buy_locked": np.array([poison_future, False], dtype=bool),
            "sell_locked": np.array([poison_future, False], dtype=bool),
            "exit_at_ns": np.array([t_exit_15m, t_exit_15m], dtype=np.int64),
        },
        "60m": {
            "bid1": np.array([10.06, close_d1], dtype=np.float32),
            "ask1": np.array([10.08, close_d1 + 0.02], dtype=np.float32),
            "buy_locked": np.array([poison_future, False], dtype=bool),
            "sell_locked": np.array([poison_future, False], dtype=bool),
            "exit_at_ns": np.array([t_exit_60m, t_exit_60m], dtype=np.int64),
        },
    }

    bundle = SimpleNamespace(
        market="XSHE",
        dates=dates,
        day_idx=np.array([0, 1], dtype=np.int32),
        code_id=np.array([0, 0], dtype=np.int32),
        codes_vocab=("000001",),
        board_code=np.array([2, 2], dtype=np.uint8),
        trigger_kind=np.array([1, 1], dtype=np.uint8),
        decision_at_ns=np.array([t0, t0], dtype=np.int64),
        state_flags=state_flags,
        pre_bid1=np.array([9.99, 10.00], dtype=np.float32),
        pre_ask1=np.array([pre_ask_0, 10.02], dtype=np.float32),
        last_price=np.array([10.00, 10.01], dtype=np.float32),
        turnover_3m_rmb=np.array([5_000_000.0, 5_000_000.0], dtype=np.float32),
        entry_1m_vwap=np.array([10.00, 10.01], dtype=np.float32),
        entry_next_snap_bid1=en_bid1,
        entry_next_snap_ask1=en_ask1,
        entry_buy_sweep_extra_bp=en_buy_sw,
        entry_sell_sweep_extra_bp=en_sell_sw,
        spread_bp=np.array([20.0, 20.0], dtype=np.float32),
        dist_to_limit_up_bp=np.array([500.0, 500.0], dtype=np.float32),
        dist_to_limit_down_bp=np.array([500.0, 500.0], dtype=np.float32),
        beta_20d_mkt=np.array([1.0, 1.0], dtype=np.float32),
        snap_flow_signed_15s=np.array([0.1, 0.1], dtype=np.float32),
        pre_d10_ask_rmb=np.array([pre_d10_ask_0, 800_000.0], dtype=np.float32),
        pre_d10_bid_rmb=np.array([800_000.0, 800_000.0], dtype=np.float32),
        exit_data_by_horizon=exit_data,
        daily_close_marks={
            "2024-06-24": {"000001": close_d0},
            "2024-06-25": {"000001": close_d1},
        },
    )

    tbl = pa.table({
        "date": ["2024-06-23", "2024-06-24", "2024-06-25"],
        "code": ["000001", "000001", "000001"],
        "market": ["XSHE", "XSHE", "XSHE"],
        "close": [10.00, close_d0, close_d1],
        "prev_close": [9.95, 10.00, close_d0],
        "limit_up": [10.95, 11.00, 99999.0 if poison_future else 11.06],
        "limit_down": [8.96, 9.00, 0.01 if poison_future else 9.05],
        "is_suspended": [False, False, False],
        "is_st": [False, False, False],
    })
    buf = io.BytesIO()
    pq.write_table(tbl, buf)
    s3_blobs = {
        "outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/2024-06.parquet": buf.getvalue()
    }
    return bundle, s3_blobs


class _InMemoryS3Stub:
    def __init__(self, blobs: Mapping[str, bytes]) -> None:
        self._blobs = dict(blobs)

    def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
        val = self._blobs.get(key)
        if val is None and not missing:
            raise FileNotFoundError(key)
        return val

    def get(self, key: str) -> bytes | None:
        return self._blobs.get(key)


def _snapshot_causal_decisions(
    bundle: Any,
    s3_blobs: Mapping[str, bytes],
    *,
    poison_future: bool = False,
) -> dict[str, Any]:
    from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    pit = load_authoritative_pit_daily_limits_and_adj(
        s3=_InMemoryS3Stub(s3_blobs),
        catalog=cat,
        dates=bundle.dates,
        markets=("XSHE",),
        max_date=DEV_MAX_DATE,
    )
    day0 = bundle.dates[0]
    base_valid = np.array([(int(sf) & FLAG_BOOK_VALID) != 0 for sf in bundle.state_flags], dtype=bool)
    off_adm, allow_b, allow_s, _ = compute_w4_unbiased_wakeup_masks(
        trigger_kind=bundle.trigger_kind,
        base_valid_mask=base_valid,
        spread_bp=bundle.spread_bp,
        max_spread_cap=60.0,
        dist_to_limit_up_bp=bundle.dist_to_limit_up_bp,
        dist_to_limit_down_bp=bundle.dist_to_limit_down_bp,
    )
    pred_lcb = {
        "3m": np.array([12.0], dtype=np.float64),
        "5m": np.array([18.0], dtype=np.float64),
        "15m": np.array([35.0], dtype=np.float64),
        "60m": np.array([25.0], dtype=np.float64),
    }
    pred_haz = {h: np.array([0.01], dtype=np.float64) for h in pred_lcb}
    sigs, _ = _build_signals_from_predictions(
        market="XSHE",
        side="buy",
        regime="confirmed_wakeup",
        test_rows=np.array([0], dtype=np.int64),
        bundle=bundle,
        pred_entry_lcb_by_h=pred_lcb,
        pred_haz_by_h=pred_haz,
        r7_by_market_board={},
        lim_up=pit["limit_up"],
        lim_dn=pit["limit_down"],
        phi_val=0.70,
        base_valid_mask=base_valid,
        allow_wake_mask=allow_b,
        stopping_cfg=StoppingAndReplacementConfig(),
    )
    if len(sigs) != 1:
        return {
            "off_adm_0": bool(off_adm[0]),
            "allow_buy_0": bool(allow_b[0]),
            "allow_sell_0": bool(allow_s[0]),
            "limit_up_d0": float(pit["limit_up"][day0]["000001"]),
            "limit_down_d0": float(pit["limit_down"][day0]["000001"]),
            "sigs_count": len(sigs),
        }
    s0 = sigs[0]
    sp0 = s0.w4_sizing_spec
    assert sp0 is not None
    # 场景 A：缺失新鲜 <= t0 盘口时 fail-closed 跳过换仓，不读取未来 is_exit_f5_locked
    ld = DynamicT1RelayLedger(
        current_date=day0,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=10_000_000.0,
        initial_settled_shares={"000001": 9_000_000},
        initial_marks={"000001": 10.00},
        limit_up_prices=pit["limit_up"][day0],
        limit_down_prices=pit["limit_down"][day0],
        code_boards={"000001": "00"},
    )
    rep_res = ld.run_signal_stream(
        trading_dates=[day0],
        signals=[replace(s0, entry_filled_ratio=1.0)],
        daily_close_marks={day0: {"000001": 10.00}},
        daily_limit_ups={day0: pit["limit_up"][day0]},
        daily_limit_downs={day0: pit["limit_down"][day0]},
        min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True,
        enable_w4_waterfilling_q_star=True,
        intraday_panel_quotes=None,
    )
    # 场景 B：紧现金下持有老腿 A（000001，is_exit_f5_locked 投毒），挑战者 B（000002）在 dec_b 到达；
    # 盘口表同时含 <= dec_b 新鲜因果快照与 > dec_b 未来投毒快照，断言换仓评估与触发决定逐位不变
    t0 = int(s0.decision_at_ns)
    dec_b = t0 + 60 * SECOND_NS
    lu_d0 = float(pit["limit_up"][day0]["000001"])
    ld_d0 = float(pit["limit_down"][day0]["000001"])
    lu_map_2 = {"000001": lu_d0, "000002": lu_d0}
    ld_map_2 = {"000001": ld_d0, "000002": ld_d0}
    spec_a = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.00, limit_down_px=ld_d0, limit_up_px=lu_d0,
        gross_edge_lcb_bp=12.0, horizon_minutes=60.0, d10_opp_rmb=800_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.00,
    )
    spec_b = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.00, limit_down_px=ld_d0, limit_up_px=lu_d0,
        gross_edge_lcb_bp=80.0, horizon_minutes=15.0, d10_opp_rmb=800_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.00,
    )
    sig_a = CandidateSignal(
        date=day0, decision_at_ns=t0, info_available_at_ns=t0 - SECOND_NS,
        exit_at_ns=t0 + 60 * MINUTE_NS, horizon_tag="60m", code="000001", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="confirmed_wakeup", side="buy",
        resid_edge_bp=12.0, resid_edge_lcb_bp=12.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=12.0,
        exec_mode="ioc_sweep", cost_est_bp=20.0, cost_ucb_bp=20.0, net_edge_lcb_bp=3.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=800_000.0,
        suggested_order_rmb=40_000.0, ref_price=10.00, entry_exec_px=10.01, exit_exec_px=10.05,
        entry_snap_ns=t0 + 3 * SECOND_NS, exit_snap_ns=t0 + 60 * MINUTE_NS,
        is_exit_f5_locked=bool(poison_future), entry_filled_ratio=1.0, w4_sizing_spec=spec_a,
    )
    sig_b = CandidateSignal(
        date=day0, decision_at_ns=dec_b, info_available_at_ns=dec_b - SECOND_NS,
        exit_at_ns=dec_b + 15 * MINUTE_NS, horizon_tag="15m", code="000002", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="confirmed_wakeup", side="buy",
        resid_edge_bp=80.0, resid_edge_lcb_bp=80.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=80.0,
        exec_mode="ioc_sweep", cost_est_bp=20.0, cost_ucb_bp=20.0, net_edge_lcb_bp=60.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=800_000.0,
        suggested_order_rmb=35_000.0, ref_price=10.00, entry_exec_px=10.01, exit_exec_px=10.08,
        entry_snap_ns=dec_b + 3 * SECOND_NS, exit_snap_ns=dec_b + 15 * MINUTE_NS,
        entry_filled_ratio=1.0, w4_sizing_spec=spec_b,
    )
    fut_px = 99999.0 if poison_future else 9.99
    fut_ask = 99999.0 if poison_future else 10.01
    fut_sw = 99999.0 if poison_future else 1.5
    fut_sf = FLAG_BOOK_VALID | (FLAG_ENTRY_NEXT_SELL_LOCKED if poison_future else 0)
    fresh_quotes = {
        (day0, "000001"): {
            "decision_at_ns": np.array([t0, dec_b, dec_b + 60 * SECOND_NS], dtype=np.int64),
            "pre_bid1": np.array([9.99, 9.99, fut_px], dtype=np.float32),
            "pre_ask1": np.array([10.01, 10.01, fut_ask], dtype=np.float32),
            "entry_next_bid1": np.array([9.99, 9.99, fut_px], dtype=np.float32),
            "entry_next_ask1": np.array([10.01, 10.01, fut_ask], dtype=np.float32),
            "entry_buy_sweep_extra_bp": np.array([1.5, 1.5, fut_sw], dtype=np.float32),
            "entry_sell_sweep_extra_bp": np.array([1.5, 1.5, fut_sw], dtype=np.float32),
            "state_flags": np.array([FLAG_BOOK_VALID, FLAG_BOOK_VALID, fut_sf], dtype=np.uint8),
            "pre_d10_ask_rmb": np.array([800_000.0, 800_000.0, 800_000.0], dtype=np.float32),
            "pre_d10_bid_rmb": np.array([800_000.0, 800_000.0, 800_000.0], dtype=np.float32),
        },
        (day0, "000002"): {
            "decision_at_ns": np.array([dec_b, dec_b + 60 * SECOND_NS], dtype=np.int64),
            "pre_bid1": np.array([9.99, fut_px], dtype=np.float32),
            "pre_ask1": np.array([10.01, fut_ask], dtype=np.float32),
            "entry_next_bid1": np.array([9.99, fut_px], dtype=np.float32),
            "entry_next_ask1": np.array([10.01, fut_ask], dtype=np.float32),
            "entry_buy_sweep_extra_bp": np.array([1.5, fut_sw], dtype=np.float32),
            "entry_sell_sweep_extra_bp": np.array([1.5, fut_sw], dtype=np.float32),
            "state_flags": np.array([FLAG_BOOK_VALID, fut_sf], dtype=np.uint8),
            "pre_d10_ask_rmb": np.array([800_000.0, 800_000.0], dtype=np.float32),
            "pre_d10_bid_rmb": np.array([800_000.0, 800_000.0], dtype=np.float32),
        },
    }
    ld_fresh = DynamicT1RelayLedger(
        current_date=day0,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=50_000.0,
        initial_settled_shares={"000001": 4_997_500, "000002": 4_997_500},
        initial_marks={"000001": 10.00, "000002": 10.00},
        limit_up_prices=lu_map_2,
        limit_down_prices=ld_map_2,
        code_boards={"000001": "00", "000002": "00"},
    )
    rep_fresh = ld_fresh.run_signal_stream(
        trading_dates=[day0],
        signals=[sig_a, sig_b],
        daily_close_marks={day0: {"000001": 10.00, "000002": 10.00}},
        daily_limit_ups={day0: lu_map_2},
        daily_limit_downs={day0: ld_map_2},
        min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True,
        enable_w4_waterfilling_q_star=True,
        intraday_panel_quotes=fresh_quotes,
    )
    rep_evals_fresh = int(rep_fresh["summary"]["w4_rmb_replacement_evals"])
    rep_triggered_fresh = int(rep_fresh["summary"]["w4_rmb_replacement_triggered_count"])
    assert rep_evals_fresh >= 1, "L0-1 新鲜盘口换仓场景必须实际触发置换评估"
    return {
        "off_adm_0": bool(off_adm[0]),
        "allow_buy_0": bool(allow_b[0]),
        "allow_sell_0": bool(allow_s[0]),
        "limit_up_d0": float(pit["limit_up"][day0]["000001"]),
        "limit_down_d0": float(pit["limit_down"][day0]["000001"]),
        "h_star": str(s0.horizon_tag),
        "suggested_order_rmb": float(s0.suggested_order_rmb),
        "order_limit_px": float(s0.order_limit_px or 0.0),
        "net_edge_lcb_bp": float(s0.net_edge_lcb_bp),
        "gross_edge_lcb_bp": float(s0.gross_edge_lcb_bp),
        "spec_ref_price": float(sp0.ref_price),
        "spec_entry_base_px": float(sp0.entry_base_px or 0.0),
        "spec_d10_opp_rmb": float(sp0.d10_opp_rmb),
        "rep_skipped_stale_quote": int(rep_res["summary"]["w4_rmb_replacement_skipped_stale_quote_count"]),
        "rep_triggered": int(rep_res["summary"]["w4_rmb_replacement_triggered_count"]),
        "rep_evals_fresh": rep_evals_fresh,
        "rep_triggered_fresh": rep_triggered_fresh,
        "sigs_count": len(sigs),
    }


def run_blackbox_future_poisoning_invariance_check(*, inject_leak: bool = False) -> dict[str, Any]:
    """L0-1：黑箱未来投毒不变性检验（inject_leak=True 作正控制验证能检出人为泄漏）。"""
    b_clean, s3_clean = _make_poison_test_bundle(poison_future=False, inject_leak=False)
    b_poison, s3_poison = _make_poison_test_bundle(poison_future=True, inject_leak=inject_leak)
    snap_a = _snapshot_causal_decisions(b_clean, s3_clean, poison_future=False)
    snap_b = _snapshot_causal_decisions(b_poison, s3_poison, poison_future=True)
    diffs: dict[str, tuple[Any, Any]] = {}
    for k in sorted(set(snap_a.keys()) | set(snap_b.keys())):
        va, vb = snap_a.get(k), snap_b.get(k)
        if isinstance(va, float) and isinstance(vb, float):
            if not (math.isfinite(va) and math.isfinite(vb) and abs(va - vb) <= 0.0):
                diffs[k] = (va, vb)
        elif va != vb:
            diffs[k] = (va, vb)
    if diffs:
        raise CausalLeakageError(f"L0-1 未来投毒不变性违约: {diffs}")
    return {
        "passed": True,
        "inject_leak": bool(inject_leak),
        "fields_checked": sorted(snap_a.keys()),
        "zero_diffs": True,
        "rep_evals_fresh": int(snap_a["rep_evals_fresh"]),
        "rep_triggered_fresh": int(snap_a["rep_triggered_fresh"]),
    }


def run_zero_alpha_single_ledger_identity_check(*, tol_rmb: float = 1e-6) -> dict[str, Any]:
    """L0-2：恒定价 P(t)==10.00 零 Alpha 与正边际端到端 label->PAVA->risk_adj->q*->ledger 三方恒等式校验。"""
    day_s = "2024-06-24"
    t0 = 10 * 3600 * SECOND_NS
    t_exit = t0 + 15 * MINUTE_NS
    ref_mid = 10.00
    pre_b = 9.99
    pre_a = 10.01
    lu_px = 11.00
    ld_px = 9.00
    d10_opp = 800_000.0
    adv_3m = 5_000_000.0
    phi = 0.70
    ent_curve_xs = (0.0, 50_000.0, 100_000.0, 300_000.0)
    ent_curve_ys = (10.0, 14.0, 18.0, 30.0)
    ex_curve_xs = (0.0, 50_000.0, 100_000.0, 300_000.0)
    ex_curve_ys = (10.0, 13.0, 16.0, 26.0)
    ent_curve_np = (np.asarray(ent_curve_xs, dtype=np.float64), np.asarray(ent_curve_ys, dtype=np.float64))
    ex_curve_np = (np.asarray(ex_curve_xs, dtype=np.float64), np.asarray(ex_curve_ys, dtype=np.float64))
    n_val = 120
    val_dates = [f"2024-06-{10 + (i % 6):02d}" for i in range(n_val)]

    def _build_const_targets(ex_bid_val: float, sweep_bp: float, n: int) -> dict[str, Any]:
        return build_dual_anchor_horizon_targets(
            market="XSHE",
            side="buy",
            pre_bid1=np.full(n, pre_b, dtype=np.float64),
            pre_ask1=np.full(n, pre_a, dtype=np.float64),
            entry_next_bid1=np.full(n, pre_b, dtype=np.float64),
            entry_next_ask1=np.full(n, pre_a, dtype=np.float64),
            entry_buy_sweep_extra_bp=np.full(n, sweep_bp, dtype=np.float64),
            entry_sell_sweep_extra_bp=np.full(n, sweep_bp, dtype=np.float64),
            entry_1m_vwap=np.full(n, ref_mid, dtype=np.float64),
            spread_bp=np.full(n, 20.0, dtype=np.float64),
            limit_down_px=np.full(n, ld_px, dtype=np.float64),
            limit_up_px=np.full(n, lu_px, dtype=np.float64),
            exit_by_horizon={
                "15m": {
                    "bid1": np.full(n, ex_bid_val, dtype=np.float64),
                    "ask1": np.full(n, ex_bid_val + 0.02, dtype=np.float64),
                    "locked": np.zeros(n, dtype=bool),
                }
            },
            horizon_source_types={"15m": "r_clock_l10"},
            day_idx=np.zeros(n, dtype=np.int64),
            f5_settle_day_idx=np.zeros(n, dtype=np.int64),
            is_f5_locked=np.zeros(n, dtype=bool),
            cutoff_limit_ret_bp=np.full(n, -1000.0, dtype=np.float64),
            realized_f5_ret_bp=np.full(n, np.nan, dtype=np.float64),
            markets=np.full(n, "XSHE", dtype=object),
            boards=np.full(n, "00", dtype=object),
            boundary_day_idx=1,
        )

    # --- Check A: 恒定价 P(t)==10.00 零 Alpha: label -> PAVA -> q* == 0，探针 q=2000 三方误差 < 1e-6 RMB ---
    t_zero = _build_const_targets(pre_b, 5.0, n_val)
    y_zero_arr = np.asarray(t_zero["entry_targets"]["15m"], dtype=np.float64)
    label_gross_zero_bp = float(y_zero_arr[0])
    cal_zero = calibrate_post_selection_horizon_d_val(
        val_raw_pred_by_h={"15m": np.full(n_val, label_gross_zero_bp, dtype=np.float64)},
        val_true_by_h={"15m": y_zero_arr},
        val_dates=val_dates,
        min_bin_obs=30,
    )
    pava_lcb_zero_bp = float(
        _apply_lcb_calibration(
            np.array([label_gross_zero_bp], dtype=np.float64),
            cal_zero["per_horizon"]["15m"],
            cal_zero["per_horizon_models"]["15m"],
            post_selection_model=None,
        )[0]
    )
    q_zero = solve_optimal_order_shares_q_star(
        board="00",
        side="buy",
        ref_price=ref_mid,
        limit_down_px=ld_px,
        limit_up_px=lu_px,
        gross_edge_lcb_bp=pava_lcb_zero_bp,
        horizon_minutes=15.0,
        lambda_t_bp_per_min=0.0,
        d10_opp_rmb=d10_opp,
        prior_20d_3m_turnover_med_rmb=adv_3m,
        phi=phi,
        free_cash_rmb=5_000_000.0,
        base_half_spread_bp=10.0,
        book_entry_curve=ent_curve_np,
        book_exit_curve=ex_curve_np,
        edge_is_base_spread_net=True,
        entry_base_px=pre_a,
        bid1=pre_b,
        ask1=pre_a,
        last_px=ref_mid,
    )
    assert q_zero.q_star == 0, f"零 Alpha 下 q* 必须为 0，实测 {q_zero.q_star}"

    spec_zero_base = W4ConcaveSizingSpec(
        board="00",
        side="buy",
        ref_price=ref_mid,
        limit_down_px=ld_px,
        limit_up_px=lu_px,
        gross_edge_lcb_bp=pava_lcb_zero_bp,
        horizon_minutes=15.0,
        d10_opp_rmb=d10_opp,
        prior_20d_3m_turnover_med_rmb=adv_3m,
        phi=phi,
        base_half_spread_bp=10.0,
        edge_is_base_spread_net=True,
        entry_base_px=pre_a,
        book_entry_curve_xs=ent_curve_xs,
        book_entry_curve_ys=ent_curve_ys,
        book_exit_curve_xs=ex_curve_xs,
        book_exit_curve_ys=ex_curve_ys,
        bid1=pre_b,
        ask1=pre_a,
        last_px=ref_mid,
    )
    matched_sw_bp_zero = expected_100k_entry_sweep_extra_bp(spec_zero_base)
    spec_zero_real = replace(
        spec_zero_base,
        realized_entry_base_px=pre_a,
        realized_entry_sweep_extra_bp=matched_sw_bp_zero,
        realized_exit_base_px=pre_b,
    )
    ev_zero_opt = evaluate_q_execution_and_objective(
        spec=spec_zero_base, qty=2000, use_realized_entry_sweep=False, use_realized_exit_sweep=False
    )
    ev_zero_real = evaluate_q_execution_and_objective(
        spec=spec_zero_real, qty=2000, exit_base_px=pre_b, use_realized_entry_sweep=True
    )
    ld_zero = DynamicT1RelayLedger(
        current_date=day_s,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=5_000_000.0,
        initial_settled_shares={"000001": 9_500_000},
        initial_marks={"000001": ref_mid},
        limit_up_prices={"000001": lu_px},
        limit_down_prices={"000001": ld_px},
        code_boards={"000001": "00"},
        ack_lag_ns=DEFAULT_ACK_LAG_NS,
    )
    t_fill_in = t0 + 3 * SECOND_NS
    t_ack_in = t_fill_in + DEFAULT_ACK_LAG_NS
    ld_zero.submit_buy_first_entry(
        order_id="z_en", leg_id="z_leg", code="000001", qty=2000,
        order_limit_px=ev_zero_real.price_cage_limit_px,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=ref_mid,
    )
    from research.t0_relay_ledger.dynamic_t1_ledger import FillEvent
    ld_zero.on_buy_first_entry_fill(
        FillEvent(
            order_id="z_en", leg_role="buy_first_entry", code="000001", side="buy",
            t_order_send_ns=t0 + 1_000_000, t_fill_exch_ns=t_fill_in, t_ack_ns=t_ack_in,
            filled_shares=2000, fill_px=ev_zero_real.entry_exec_px,
            fee_rmb=2000.0 * ev_zero_real.entry_exec_px * DEFAULT_BUY_FEE_RATE,
        )
    )
    ld_zero.on_buy_first_entry_ack("z_en", t_ack_in)
    t_fill_ex = t_exit
    t_ack_ex = t_fill_ex + DEFAULT_ACK_LAG_NS
    ld_zero.submit_buy_first_exit(order_id="z_ex", leg_id="z_leg", t_order_send_ns=t_exit - 1_000_000, ref_px=pre_b)
    ld_zero.on_buy_first_exit_fill(
        FillEvent(
            order_id="z_ex", leg_role="buy_first_exit", code="000001", side="sell",
            t_order_send_ns=t_exit - 1_000_000, t_fill_exch_ns=t_fill_ex, t_ack_ns=t_ack_ex,
            filled_shares=2000, fill_px=ev_zero_real.exit_exec_px,
            fee_rmb=2000.0 * ev_zero_real.exit_exec_px * DEFAULT_SELL_FEE_RATE,
        )
    )
    free_before_ack = ld_zero.free_cash_rmb
    ld_zero.on_buy_first_exit_ack("z_ex", t_ack_ex)
    free_after_ack = ld_zero.free_cash_rmb
    assert free_after_ack > free_before_ack
    zero_ledger_pnl_rmb = ld_zero.total_equity_net_rmb - INITIAL_EQUITY_RMB
    err_zero_opt_vs_real = abs(ev_zero_opt.expected_net_pnl_rmb - ev_zero_real.expected_net_pnl_rmb)
    err_zero_opt_vs_led = abs(ev_zero_opt.expected_net_pnl_rmb - zero_ledger_pnl_rmb)
    assert err_zero_opt_vs_real < tol_rmb and err_zero_opt_vs_led < tol_rmb, (
        f"L0-2 零 Alpha 探针三方误差越界: opt={ev_zero_opt.expected_net_pnl_rmb:.8f}, "
        f"real={ev_zero_real.expected_net_pnl_rmb:.8f}, ledger={zero_ledger_pnl_rmb:.8f}"
    )

    # --- Check B: 正边际 q* > 0 端到端 label -> PAVA -> 非零封板率扣减 -> q* -> run_signal_stream 三方恒等式 ---
    ex_bid_pos = 10.07
    t_pos = _build_const_targets(ex_bid_pos, 0.0, n_val)
    y_pos_arr = np.asarray(t_pos["entry_targets"]["15m"], dtype=np.float64)
    gross_pos_raw_bp = float(y_pos_arr[0])
    cal_pos = calibrate_post_selection_horizon_d_val(
        val_raw_pred_by_h={"15m": np.full(n_val, gross_pos_raw_bp, dtype=np.float64)},
        val_true_by_h={"15m": y_pos_arr},
        val_dates=val_dates,
        min_bin_obs=30,
    )
    pava_lcb_pos_bp = float(
        _apply_lcb_calibration(
            np.array([gross_pos_raw_bp], dtype=np.float64),
            cal_pos["per_horizon"]["15m"],
            cal_pos["per_horizon_models"]["15m"],
            post_selection_model=None,
        )[0]
    )
    p_haz = 0.02
    e_loss_bp = 500.0
    risk_adj_pos_bp = pava_lcb_pos_bp - p_haz * e_loss_bp
    q_pos_nohaz = solve_optimal_order_shares_q_star(
        board="00",
        side="buy",
        ref_price=ref_mid,
        limit_down_px=ld_px,
        limit_up_px=lu_px,
        gross_edge_lcb_bp=pava_lcb_pos_bp,
        horizon_minutes=15.0,
        lambda_t_bp_per_min=0.0,
        d10_opp_rmb=d10_opp,
        prior_20d_3m_turnover_med_rmb=adv_3m,
        phi=phi,
        free_cash_rmb=5_000_000.0,
        base_half_spread_bp=10.0,
        book_entry_curve=ent_curve_np,
        book_exit_curve=ex_curve_np,
        edge_is_base_spread_net=True,
        entry_base_px=pre_a,
        bid1=pre_b,
        ask1=pre_a,
        last_px=ref_mid,
    )
    q_pos = solve_optimal_order_shares_q_star(
        board="00",
        side="buy",
        ref_price=ref_mid,
        limit_down_px=ld_px,
        limit_up_px=lu_px,
        gross_edge_lcb_bp=risk_adj_pos_bp,
        horizon_minutes=15.0,
        lambda_t_bp_per_min=0.0,
        d10_opp_rmb=d10_opp,
        prior_20d_3m_turnover_med_rmb=adv_3m,
        phi=phi,
        free_cash_rmb=5_000_000.0,
        base_half_spread_bp=10.0,
        book_entry_curve=ent_curve_np,
        book_exit_curve=ex_curve_np,
        edge_is_base_spread_net=True,
        entry_base_px=pre_a,
        bid1=pre_b,
        ask1=pre_a,
        last_px=ref_mid,
    )
    assert q_pos_nohaz.q_star > 0 and q_pos.q_star > 0
    assert q_pos.q_star <= q_pos_nohaz.q_star and q_pos.pi_rmb_star < q_pos_nohaz.pi_rmb_star
    # 实盘价格按 risk_adj_pos_bp 等价的退出价对齐，验证三方恒等式（含冲击曲线与非零封板率风险调整）
    ex_bid_pos_adj = pre_a * (1.0 + risk_adj_pos_bp * 1e-4)
    spec_pos_base = W4ConcaveSizingSpec(
        board="00",
        side="buy",
        ref_price=ref_mid,
        limit_down_px=ld_px,
        limit_up_px=lu_px,
        gross_edge_lcb_bp=risk_adj_pos_bp,
        horizon_minutes=15.0,
        d10_opp_rmb=d10_opp,
        prior_20d_3m_turnover_med_rmb=adv_3m,
        phi=phi,
        base_half_spread_bp=10.0,
        edge_is_base_spread_net=True,
        entry_base_px=pre_a,
        book_entry_curve_xs=ent_curve_xs,
        book_entry_curve_ys=ent_curve_ys,
        book_exit_curve_xs=ex_curve_xs,
        book_exit_curve_ys=ex_curve_ys,
        bid1=pre_b,
        ask1=pre_a,
        last_px=ref_mid,
    )
    matched_sw_pos = expected_100k_entry_sweep_extra_bp(spec_pos_base)
    spec_pos_real = replace(
        spec_pos_base,
        realized_entry_base_px=pre_a,
        realized_entry_sweep_extra_bp=matched_sw_pos,
        realized_exit_base_px=ex_bid_pos_adj,
    )
    ev_pos = evaluate_q_execution_and_objective(
        spec=spec_pos_real, qty=q_pos.q_star, exit_base_px=ex_bid_pos_adj, use_realized_entry_sweep=True
    )
    sig_pos = CandidateSignal(
        date=day_s,
        decision_at_ns=t0,
        info_available_at_ns=t0 - SECOND_NS,
        exit_at_ns=t_exit,
        horizon_tag="15m",
        code="000001",
        market="XSHE",
        board="00",
        pool_slice="CSI300",
        regime_source="grid18",
        side="buy",
        resid_edge_bp=risk_adj_pos_bp,
        resid_edge_lcb_bp=risk_adj_pos_bp,
        beta_h=1.0,
        beta_20d_mkt=1.0,
        mkt_drift_bp=0.0,
        mkt_drift_lcb_bp=0.0,
        mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=risk_adj_pos_bp,
        exec_mode="ioc_sweep",
        cost_est_bp=20.0,
        cost_ucb_bp=20.0,
        net_edge_lcb_bp=float(q_pos.pi_rmb_star / q_pos.planned_notional_rmb * 1e4),
        prior_20d_3m_turnover_med_rmb=adv_3m,
        pre_opp_l2_depth_rmb=d10_opp,
        suggested_order_rmb=q_pos.planned_notional_rmb,
        ref_price=ref_mid,
        entry_exec_px=ev_pos.entry_exec_px,
        exit_exec_px=ev_pos.exit_exec_px,
        entry_snap_ns=t0 + 3 * SECOND_NS,
        exit_snap_ns=t_exit,
        order_limit_px=ev_pos.price_cage_limit_px,
        w4_sizing_spec=spec_pos_real,
    )
    ld_pos = DynamicT1RelayLedger(
        current_date=day_s,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=5_000_000.0,
        initial_settled_shares={"000001": 9_500_000},
        initial_marks={"000001": ref_mid},
        limit_up_prices={"000001": lu_px},
        limit_down_prices={"000001": ld_px},
        code_boards={"000001": "00"},
        ack_lag_ns=DEFAULT_ACK_LAG_NS,
        record_history=True,
    )
    res_pos = ld_pos.run_signal_stream(
        trading_dates=[day_s],
        signals=[sig_pos],
        daily_close_marks={day_s: {"000001": ref_mid}},
        daily_limit_ups={day_s: {"000001": lu_px}},
        daily_limit_downs={day_s: {"000001": ld_px}},
        target_ticket_rmb=None,
        min_notional_mode="continuous_q_star",
        enable_w4_waterfilling_q_star=True,
    )
    led_pos_pnl_rmb = float(res_pos["summary"]["pure_t0_net_pnl_rmb"])
    err_pos_opt_vs_real = abs(q_pos.pi_rmb_star - ev_pos.expected_net_pnl_rmb)
    err_pos_opt_vs_led = abs(q_pos.pi_rmb_star - led_pos_pnl_rmb)
    assert err_pos_opt_vs_real < tol_rmb and err_pos_opt_vs_led < tol_rmb, (
        f"L0-2 正边际三方误差越界: opt={q_pos.pi_rmb_star:.8f}, "
        f"real={ev_pos.expected_net_pnl_rmb:.8f}, ledger={led_pos_pnl_rmb:.8f}"
    )
    # 校验资金释放时间严格 >= t_fill + ack_lag（A 股 T+1 模式下今日买入股数保持 locked，仅自由现金在 ack 后释放）
    release_snaps = [
        sn for sn in ld_pos.snapshots
        if sn.pending_buy_frozen_cash_rmb == 0.0
        and sn.free_cash_rmb > 5_000_000.0
    ]
    assert release_snaps, "缺少平仓回款释放后的账簿快照"
    first_release_local_ns = min(int(sn.ts_abs_ns) % 86_400_000_000_000 for sn in release_snaps)
    pre_release_snaps = [
        sn for sn in ld_pos.snapshots
        if (t0 + 3 * SECOND_NS) <= (int(sn.ts_abs_ns) % 86_400_000_000_000) < (t_exit + DEFAULT_ACK_LAG_NS)
    ]
    assert pre_release_snaps and all(sn.free_cash_rmb < 5_000_000.0 for sn in pre_release_snaps), (
        "检测到资金在 t_fill + ack_lag 之前提前释放"
    )
    assert first_release_local_ns >= (t_exit + DEFAULT_ACK_LAG_NS), (
        f"账簿快照显示资金早于 t_fill + ack_lag 释放: {first_release_local_ns} < {t_exit + DEFAULT_ACK_LAG_NS}"
    )
    assert (int(ld_pos._last_relay_release_ack_ns) % 86_400_000_000_000) >= (t_exit + DEFAULT_ACK_LAG_NS), (
        f"资金释放早于 t_fill + ack_lag: release={ld_pos._last_relay_release_ack_ns} < {t_exit + DEFAULT_ACK_LAG_NS}"
    )
    return {
        "passed": True,
        "tol_rmb": float(tol_rmb),
        "pava_source_zero": str(cal_zero["pava_calibration_source"]),
        "pava_source_pos": str(cal_pos["pava_calibration_source"]),
        "hazard_prob_tested": float(p_haz),
        "hazard_e_loss_bp_tested": float(e_loss_bp),
        "expected_100k_entry_sweep_bp": float(matched_sw_pos),
        "zero_alpha_q_star": int(q_zero.q_star),
        "zero_alpha_err_opt_vs_real_rmb": float(err_zero_opt_vs_real),
        "zero_alpha_err_opt_vs_ledger_rmb": float(err_zero_opt_vs_led),
        "positive_edge_q_star_no_haz": int(q_pos_nohaz.q_star),
        "positive_edge_q_star": int(q_pos.q_star),
        "positive_edge_opt_rmb": float(q_pos.pi_rmb_star),
        "positive_edge_real_rmb": float(ev_pos.expected_net_pnl_rmb),
        "positive_edge_ledger_rmb": float(led_pos_pnl_rmb),
        "positive_edge_err_opt_vs_real_rmb": float(err_pos_opt_vs_real),
        "positive_edge_err_opt_vs_ledger_rmb": float(err_pos_opt_vs_led),
        "ack_lag_ns_enforced": int(DEFAULT_ACK_LAG_NS),
        "release_ack_ns_verified": int(ld_pos._last_relay_release_ack_ns),
    }


def build_wave4_seam_attribution_table() -> dict[str, Any]:
    """L0-3：构建 V5 单页接缝归因表（严格零证券代码、零合约代码）。"""
    rows = [
        {
            "cost_or_timing_item": "收益锚点 (entry_touch)",
            "label_layer": "t0+3s 触碰价 en_a(买)/en_b(卖) 至退出侧盘口；沪市缺失回退 W4-P16 触碰延迟基线；不预扣 fee_bp 或 100k 扫单冲击",
            "optimizer_layer": "严格 <= t0 的 pre_ask1(买)/pre_bid1(卖) 作为 ex-ante 基准价，与 risk_adj_gross_lcb_h 对齐",
            "execution_ledger_layer": "t0+3s 实测 en_a/en_b（或沪市触碰延迟基线）叠加曲线比例缩放后的真实扫单滑点",
            "deducted_count": "0 次预扣（仅作参考锚点）",
            "timestamp_rule": "决策 <= t0；成交 >= t0+3s",
            "owner_module": "decay_curve_engine.py -> continuous_sizing.py -> orchestrator.py",
        },
        {
            "cost_or_timing_item": "买卖基础价差 (half_spread)",
            "label_layer": "已隐含在 touch-to-touch (en_a -> ex_b 或 en_b -> ex_a) 标签中",
            "optimizer_layer": "edge_is_base_spread_net=True，仅扣超出 base half-spread 的增量冲击，杜绝双扣",
            "execution_ledger_layer": "以 en_a/en_b 与 ex_b/ex_a 触碰价成交，自然体现双边基础价差",
            "deducted_count": "恰好 1 次",
            "timestamp_rule": "入场 <= t0 估值 / t0+3s 成交；平仓 t_exit",
            "owner_module": "decay_curve_engine.py / continuous_sizing.py",
        },
        {
            "cost_or_timing_item": "扫单增量冲击 (sweep_impact)",
            "label_layer": "不预扣 100k 扫单冲击（entry_label_100k_sweep_pre_deducted=False）",
            "optimizer_layer": "book.json 冲击曲线按 q*P/phi 计算凸增量成本（入场全扫、出场 <= maker_cap 走挂单表且超额走 taker UCB）",
            "execution_ledger_layer": "按 real_entry_sweep_extra_bp * I_book(q*P/phi) / I_book(100k) 比例折算实际成交价；换仓 IOC 退出强制 calibrated_maker_cap_rmb=0.0",
            "deducted_count": "恰好 1 次",
            "timestamp_rule": "t0+3s 实测或 dec_ns+3s 换仓平仓",
            "owner_module": "continuous_sizing.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "交易所价格笼子 (±2% / 10 tick)",
            "label_layer": "裁剪至官方 PIT 涨跌停价 [limit_down, limit_up]",
            "optimizer_layer": "select_cage_base_price(side, bid1, ask1, last_px) 定基准并掩码剔除超笼网格点",
            "execution_ledger_layer": "超笼部分封顶/托底于 cage_px 并按可用深度截断 entry_filled_ratio",
            "deducted_count": "硬约束截断（非叠加扣费）",
            "timestamp_rule": "决策与发单刻 <= t0 / t_ack_A",
            "owner_module": "continuous_sizing.py / stopping_and_replacement.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "双边交易税费 (6.8 bp)",
            "label_layer": "不预扣 fee_bp（entry_label_fee_pre_deducted=False）",
            "optimizer_layer": "统一由 _evaluate_q_grid_vectorized 扣 buy_fee_rate 与 sell_fee_rate",
            "execution_ledger_layer": "按真实成交价与成交股数逐笔扣 buy_fee_rate 与 sell_fee_rate",
            "deducted_count": "恰好 1 次",
            "timestamp_rule": "按成交事件记账",
            "owner_module": "continuous_sizing.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "封板风险尾损 (hazard & F5)",
            "label_layer": "成熟行取盘中首个开板快照（除权复权）；窗口末仍封死返回 s_di=n_d 交分层 KM 100% 右删失",
            "optimizer_layer": "废除 haz>=0.15 悬崖；代入 risk_adj_gross_lcb(h) = gross_lcb(h) - p_haz(h)*E[L_F5(board, fold_km_h)] 联合寻优 (h*, q*)",
            "execution_ledger_layer": "退出侧封板或 Bellman t+3s 封板均走 _resolve_w4_f5_settlement_per_horizon；未结 leg 维持锁定不造假平仓",
            "deducted_count": "事前 1 次期望尾损；事后按实际 F5 开板结算",
            "timestamp_rule": "t_exit = min(14:56:57, sub_t + 3s)；开板时刻 = dec2 + 3s",
            "owner_module": "km_censoring.py / decay_curve_engine.py / orchestrator.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "资金影子成本与回执延迟 (lambda_t & ack_lag)",
            "label_layer": "不扣资金影子成本",
            "optimizer_layer": "同刻批次注水分配二分求解统一资金影子价 lambda_t >= 0（满现金时 lambda_t=0）",
            "execution_ledger_layer": "仅已过 ack_lag（>= 50ms）确认回款可跨票接力；换仓要求 [dec_ns-15s, dec_ns] 新鲜盘口且释放在 dec_ns+3s+ack_lag 之后",
            "deducted_count": "优化器约束；账簿物理时延门控",
            "timestamp_rule": "t_release >= t_fill + ack_lag（>= 50ms）",
            "owner_module": "continuous_sizing.py / stopping_and_replacement.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "市场漂移与分期限 Beta 对冲",
            "label_layer": "使用分期限 beta_h（裁剪 [0.10, 3.50]，缺省回退 beta_20d_mkt）剥离市场中价收益；KM cutoff 同步去市场",
            "optimizer_layer": "双向 MarketDriftHead 经 compute_symmetric_gross_edge_lcb 无单向门禁合成 entry 与 cont_mid 预测",
            "execution_ledger_layer": "账簿四列拆账独立核算 pure_t0、期货基差、动态对冲与两融过夜息（误差 < 1e-6 RMB）",
            "deducted_count": "对称剥离与合成（零双扣）",
            "timestamp_rule": "bar_end_ns + 5s <= decision_at_ns",
            "owner_module": "data_loader.py / decay_curve_engine.py / orchestrator.py / dynamic_t1_ledger.py",
        },
    ]
    payload: dict[str, Any] = {
        "schema": SEAM_TABLE_SCHEMA,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "wave": "wave4-route-a-p0-v3",
        "single_ledger_identity_tol_rmb": 1e-6,
        "conservation_tol_rmb": 1e-6,
        "ack_lag_ms_min": 50,
        "staleness_guard_seconds": 15,
        "arch2_min_f_fut": 0.10,
        "morning_szse344_unlock_clock": "09:35:05",
        "rows": rows,
    }
    assert_zero_security_codes(payload)
    return payload


def write_wave4_seam_attribution_tables(out_dir: str | Path) -> tuple[Path, Path]:
    """落盘 V5 单页接缝归因表 .json 与 .md，并严格执行零证券代码检查。"""
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    payload = build_wave4_seam_attribution_table()
    assert_zero_security_codes(payload)
    json_path = out_p / "wave4_seam_attribution_table.json"
    md_path = out_p / "wave4_seam_attribution_table.md"

    json_text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    json_path.write_text(json_text, encoding="utf-8")

    md_lines = [
        "# Wave 4 Route A P0 v3 单页接缝归因表（V5 净室盲审基线）",
        "",
        f"- Schema: `{payload['schema']}`",
        "- 守恒与三方恒等式容差: `< 1e-6 RMB`",
        "- 最小回执延迟: `>= 50ms`；换仓盘口新鲜度硬窗: `[dec_ns - 15s, dec_ns]`",
        "- ARCH2 拐点下界: `f_fut >= 0.10`（保留 `0.00` 诊断点）；深市 `morning_szse344_prior_score_decayed` 解锁: `09:35:05`",
        "",
        "| 接缝项目 | 标签层 | 优化器层 | 成交/账簿层 | 扣除次数 | 时间戳规则 | 责任模块 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in payload["rows"]:
        md_lines.append(
            f"| {r['cost_or_timing_item']} | {r['label_layer']} | {r['optimizer_layer']} | "
            f"{r['execution_ledger_layer']} | {r['deducted_count']} | {r['timestamp_rule']} | `{r['owner_module']}` |"
        )
    md_text = "\n".join(md_lines) + "\n"
    assert_zero_security_codes(md_text, path="wave4_seam_attribution_table.md")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path
