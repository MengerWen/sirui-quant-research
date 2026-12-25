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
from research.t0_wave3_joint_oof.data_loader import (
    MarketPanelBundle,
    load_authoritative_pit_daily_limits_and_adj,
)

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
    spec_b_5m = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.00, limit_down_px=ld_d0, limit_up_px=lu_d0,
        gross_edge_lcb_bp=65.0, horizon_minutes=5.0, d10_opp_rmb=800_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.00,
        horizon_tag="5m", expected_f5_tail_loss_bp=220.0,
        realized_entry_base_px=(99999.0 if poison_future else 10.01),
        realized_entry_sweep_extra_bp=(99999.0 if poison_future else 1.5),
        realized_entry_d10_rmb=(99999.0 if poison_future else 800_000.0),
        realized_exit_base_px=(99999.0 if poison_future else 10.065),
        realized_exit_sweep_extra_bp=(99999.0 if poison_future else 1.5),
    )
    spec_b = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.00, limit_down_px=ld_d0, limit_up_px=lu_d0,
        gross_edge_lcb_bp=80.0, horizon_minutes=15.0, d10_opp_rmb=800_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.00,
        horizon_tag="15m", expected_f5_tail_loss_bp=220.0,
        realized_entry_base_px=(99999.0 if poison_future else 10.01),
        realized_entry_sweep_extra_bp=(99999.0 if poison_future else 1.5),
        realized_entry_d10_rmb=(99999.0 if poison_future else 800_000.0),
        realized_exit_base_px=(99999.0 if poison_future else 10.08),
        realized_exit_sweep_extra_bp=(99999.0 if poison_future else 1.5),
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
        w4_horizon_specs={"5m": spec_b_5m, "15m": spec_b},
        w4_horizon_exec_meta={
            "5m": {"exit_at_ns": dec_b + 5 * MINUTE_NS, "exit_snap_ns": dec_b + 5 * MINUTE_NS},
            "15m": {"exit_at_ns": dec_b + 15 * MINUTE_NS, "exit_snap_ns": dec_b + 15 * MINUTE_NS},
        },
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
    rep_rejected_hyst_fresh = int(rep_fresh["summary"]["w4_rmb_replacement_rejected_hysteresis_count"])
    assert rep_evals_fresh >= 1, "L0-1 新鲜盘口换仓场景必须实际触发置换评估"
    assert rep_triggered_fresh == 1, "L0-1 场景 B 多期限挑战者 B 必须不受 realized_* 毒值影响并触发换仓"

    # 场景 C：内联 w4_bellman_checkpoints 在 sub_t_ns 之后的执行字段被注入 99999.0 毒值时决策逐位不变
    spec_bm_5m = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.00, limit_down_px=ld_d0, limit_up_px=lu_d0,
        gross_edge_lcb_bp=38.0, horizon_minutes=5.0, d10_opp_rmb=400_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.00,
        horizon_tag="5m", expected_f5_tail_loss_bp=220.0,
    )
    spec_bm_60m = W4ConcaveSizingSpec(
        board="00", side="buy", ref_price=10.00, limit_down_px=ld_d0, limit_up_px=lu_d0,
        gross_edge_lcb_bp=48.0, horizon_minutes=60.0, d10_opp_rmb=400_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, phi=0.70, base_half_spread_bp=10.0,
        edge_is_base_spread_net=True, entry_base_px=10.01, bid1=9.99, ask1=10.01, last_px=10.00,
        horizon_tag="60m", expected_f5_tail_loss_bp=220.0,
    )
    bm_post_val = 99999.0 if poison_future else 10.00
    bm_post_sw = 99999.0 if poison_future else 3.0
    bm_post_d10 = 99999.0 if poison_future else 400_000.0
    sig_bm = CandidateSignal(
        date=day0, decision_at_ns=t0, info_available_at_ns=t0 - SECOND_NS,
        exit_at_ns=t0 + 60 * MINUTE_NS, horizon_tag="60m", code="000001", market="XSHE",
        board="00", pool_slice="CSI300", regime_source="unified_intraday", side="buy",
        resid_edge_bp=48.0, resid_edge_lcb_bp=48.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=48.0,
        exec_mode="ioc_sweep", cost_est_bp=20.0, cost_ucb_bp=20.0, net_edge_lcb_bp=28.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=400_000.0,
        suggested_order_rmb=40_000.0, ref_price=10.00, entry_exec_px=10.01, exit_exec_px=10.05,
        entry_snap_ns=t0 + 3 * SECOND_NS, exit_snap_ns=t0 + 60 * MINUTE_NS,
        entry_filled_ratio=1.0, w4_sizing_spec=spec_bm_60m,
        w4_horizon_specs={"5m": spec_bm_5m, "60m": spec_bm_60m},
        w4_horizon_exec_meta={
            "5m": {"exit_at_ns": t0 + 5 * MINUTE_NS, "exit_snap_ns": t0 + 5 * MINUTE_NS},
            "60m": {"exit_at_ns": t0 + 60 * MINUTE_NS, "exit_snap_ns": t0 + 60 * MINUTE_NS},
        },
        w4_expected_f5_tail_loss_bp_by_h={"5m": 220.0, "60m": 220.0},
        w4_bellman_checkpoints=(
            {
                "sub_t_ns": t0 + 120 * SECOND_NS,
                "clock_source": "unified_intraday",
                "mark_price": 10.00,
                "sub_pre_bid1": 9.99,
                "sub_pre_ask1": 10.01,
                "sub_spread_bp": 20.0,
                "sub_pre_d10_opp_rmb": 400_000.0,
                "sub_pre_sweep_25k_bp": 3.0,
                "sub_pre_sweep_100k_bp": 12.0,
                "ld_px": ld_d0,
                "lu_px": lu_d0,
                "sub_cont_map": {"15m": 25.0},
                "sub_haz_map": {"15m": 0.01},
                "c_sweep_now_bp": (99999.0 if poison_future else 1.0),
                "c_maker_by_horizon_bp": (99999.0 if poison_future else 1.0),
                "sub_exit_touch_px": bm_post_val,
                "sub_exit_sweep_extra_bp": bm_post_sw,
                "sub_exit_d10_rmb": bm_post_d10,
                "sub_exit_locked_t3": False,
                "f5_settle_px": bm_post_val,
            },
            {
                "sub_t_ns": t0 + 240 * SECOND_NS,
                "clock_source": "unified_intraday",
                "mark_price": 10.00,
                "sub_pre_bid1": 9.99,
                "sub_pre_ask1": 10.01,
                "sub_spread_bp": 20.0,
                "sub_pre_d10_opp_rmb": 400_000.0,
                "sub_pre_sweep_25k_bp": 3.0,
                "sub_pre_sweep_100k_bp": 12.0,
                "ld_px": ld_d0,
                "lu_px": lu_d0,
                "sub_cont_map": {"15m": -45.0},
                "sub_haz_map": {"15m": 0.12},
                "c_sweep_now_bp": (99999.0 if poison_future else 1.0),
                "c_maker_by_horizon_bp": (99999.0 if poison_future else 1.0),
                "sub_exit_touch_px": bm_post_val,
                "sub_exit_sweep_extra_bp": bm_post_sw,
                "sub_exit_d10_rmb": bm_post_d10,
                "sub_exit_locked_t3": False,
                "f5_settle_px": bm_post_val,
            },
            {
                "sub_t_ns": t0 + 300 * SECOND_NS,
                "clock_source": "unified_intraday",
                "mark_price": 10.00,
                "sub_pre_bid1": 9.99,
                "sub_pre_ask1": 10.01,
                "sub_spread_bp": 20.0,
                "sub_pre_d10_opp_rmb": 400_000.0,
                "sub_pre_sweep_25k_bp": 3.0,
                "sub_pre_sweep_100k_bp": 12.0,
                "ld_px": ld_d0,
                "lu_px": lu_d0,
                "sub_cont_map": {"15m": -45.0},
                "sub_haz_map": {"15m": 0.12},
                "c_sweep_now_bp": (99999.0 if poison_future else 1.0),
                "c_maker_by_horizon_bp": (99999.0 if poison_future else 1.0),
                "sub_exit_touch_px": bm_post_val,
                "sub_exit_sweep_extra_bp": bm_post_sw,
                "sub_exit_d10_rmb": bm_post_d10,
                "sub_exit_locked_t3": False,
                "f5_settle_px": bm_post_val,
            },
        ),
    )
    ld_bm = DynamicT1RelayLedger(
        current_date=day0,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=5_000_000.0,
        initial_settled_shares={"000001": 9_500_000},
        initial_marks={"000001": 10.00},
        limit_up_prices={"000001": lu_d0},
        limit_down_prices={"000001": ld_d0},
        code_boards={"000001": "00"},
        record_history=True,
    )
    res_bm = ld_bm.run_signal_stream(
        trading_dates=[day0],
        signals=[sig_bm],
        daily_close_marks={day0: {"000001": 10.00}},
        daily_limit_ups={day0: {"000001": lu_d0}},
        daily_limit_downs={day0: {"000001": ld_d0}},
        min_notional_mode="continuous_q_star",
        enable_w4_waterfilling_q_star=True,
    )
    bellman_inline_stops = int(res_bm["summary"]["w4_inline_bellman_stops"])
    assert bellman_inline_stops == 1 and len(ld_bm.w4_inline_bellman_eval_trace) == 3
    bellman_decisions_sig = tuple(
        (
            int(r["sub_t_ns"]),
            int(r["qty"]),
            str(r["action"]),
            str(r["reason"]),
            round(float(r["c_sweep_live_bp"]), 10),
            round(float(r["c_maker_live_bp"]), 10),
            round(float(r["delta_v_rmb"]), 10),
        )
        for r in ld_bm.w4_inline_bellman_eval_trace
    )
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
        "rep_rejected_hyst_fresh": rep_rejected_hyst_fresh,
        "bellman_inline_stops": bellman_inline_stops,
        "bellman_decisions_sig": bellman_decisions_sig,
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
        "bellman_inline_stops": int(snap_a["bellman_inline_stops"]),
        "bellman_decisions_checked": len(snap_a["bellman_decisions_sig"]),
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


def run_thin_book_never_f5_locked_check() -> dict[str, Any]:
    """L0-4 (R1-P0-2/8)：验证 Snap v4 双市对称薄盘口 (<100k) 永不误判为 F5 锁死或污染 hazard，且正常平仓守恒。"""
    from research.t0_relay_ledger.dynamic_t1_ledger import DEFAULT_ACK_LAG_NS
    from research.t0_wave3_joint_oof.data_loader import FLAG_OPEN5M_RCLOCK_TIMELY
    from research.t0_wave4_joint_oof.continuous_sizing import build_stock_ex_ante_sweep_curve
    from research.t0_wave4_joint_oof.orchestrator import _build_signals_from_predictions, _is_entry_locked_flag

    t0 = 10 * 3600 * SECOND_NS
    t_exit = t0 + 15 * 60 * SECOND_NS
    day_s = "2024-06-24"
    results_by_market: dict[str, dict[str, Any]] = {}

    for mkt, code, board, b_id in (("XSHE", "000001", "00", 2), ("XSHG", "600000", "60", 0)):
        # 验证双市对称解锁语义：FLAG_OPEN5M_RCLOCK_TIMELY=128 且无物理空侧/封板位 -> buy/sell 均不锁
        sf_thin = int(FLAG_BOOK_VALID | FLAG_OPEN5M_RCLOCK_TIMELY)
        assert _is_entry_locked_flag(sf_thin, mkt, "buy", is_snap_v4=True) is False
        assert _is_entry_locked_flag(sf_thin, mkt, "sell", is_snap_v4=True) is False

        # 平盘 10.00 元 (涨跌停 9.00/11.00)，十档深度 60,000 RMB (<100k)
        curve = build_stock_ex_ante_sweep_curve(4.0, 12.0, 60_000.0, base_half_spread_bp=5.0)
        assert curve is not None and len(curve[0]) == 3

        bundle = MarketPanelBundle(
            market=mkt,
            dates=(day_s,),
            feature_names=("snap_spread_bp",),
            X=np.array([[10.0]], dtype=np.float32),
            l2_valid_mask=np.array([1.0], dtype=np.float32),
            day_idx=np.array([0], dtype=np.int32),
            code_id=np.array([0], dtype=np.int32),
            codes_vocab=(code,),
            board_code=np.array([b_id], dtype=np.uint8),
            slot_id=np.array([0], dtype=np.uint8),
            trigger_kind=np.array([0], dtype=np.uint8),
            decision_at_ns=np.array([t0], dtype=np.int64),
            state_flags=np.array([sf_thin], dtype=np.uint8),
            pre_bid1=np.array([9.995], dtype=np.float32),
            pre_ask1=np.array([10.005], dtype=np.float32),
            last_price=np.array([10.0], dtype=np.float32),
            turnover_1m_rmb=np.array([200_000.0], dtype=np.float32),
            turnover_3m_rmb=np.array([600_000.0], dtype=np.float32),
            entry_1m_vwap=np.array([10.005], dtype=np.float32),
            entry_1m_volume=np.array([20_000.0], dtype=np.float32),
            entry_next_snap_bid1=np.array([9.995], dtype=np.float32),
            entry_next_snap_ask1=np.array([10.005], dtype=np.float32),
            entry_buy_sweep_extra_bp=np.array([4.0], dtype=np.float32),
            entry_sell_sweep_extra_bp=np.array([4.0], dtype=np.float32),
            spread_bp=np.array([10.0], dtype=np.float32),
            snap_l10_imb=np.array([0.0], dtype=np.float32),
            snap_flow_signed_15s=np.array([0.0], dtype=np.float32),
            snap_flow_signed_60s=np.array([0.0], dtype=np.float32),
            snap_book_slope_buy=np.array([1.0], dtype=np.float32),
            snap_book_slope_sell=np.array([1.0], dtype=np.float32),
            dist_to_limit_up_bp=np.array([1000.0], dtype=np.float32),
            dist_to_limit_down_bp=np.array([1000.0], dtype=np.float32),
            beta_20d_mkt=np.array([1.0], dtype=np.float32),
            beta_h_by_horizon={"15m": np.array([1.0], dtype=np.float32)},
            exit_data_by_horizon={
                "15m": {
                    "bid1": np.array([10.05], dtype=np.float32),
                    "ask1": np.array([10.06], dtype=np.float32),
                    "vwap_1m": np.array([10.055], dtype=np.float32),
                    "next_bid1": np.array([10.05], dtype=np.float32),
                    "next_ask1": np.array([10.06], dtype=np.float32),
                    "buy_locked": np.array([False], dtype=bool),
                    "sell_locked": np.array([False], dtype=bool),
                    "exit_at_ns": np.array([t_exit], dtype=np.int64),
                }
            },
            daily_close_marks={day_s: {code: 10.0}},
            daily_turnover_3m={day_s: {code: 600_000.0}},
            daily_vol_bp={day_s: {code: 100.0}},
            daily_depth_proxy_rmb={day_s: {code: 60_000.0}},
            pre_d10_ask_rmb=np.array([60_000.0], dtype=np.float32),
            pre_d10_bid_rmb=np.array([60_000.0], dtype=np.float32),
            entry_next_d10_ask_rmb=np.array([60_000.0], dtype=np.float32),
            entry_next_d10_bid_rmb=np.array([60_000.0], dtype=np.float32),
            pre_buy_sweep_25k_bp=np.array([4.0], dtype=np.float32),
            pre_buy_sweep_100k_bp=np.array([12.0], dtype=np.float32),
            pre_sell_sweep_25k_bp=np.array([4.0], dtype=np.float32),
            pre_sell_sweep_100k_bp=np.array([12.0], dtype=np.float32),
            has_open5m_rclock_timely_flag=True,
            is_snap_v4=True,
        )
        # 检查标签层 hazard_target == 0.0
        tgt = build_dual_anchor_horizon_targets(
            market=mkt,
            side="buy",
            pre_bid1=bundle.pre_bid1,
            pre_ask1=bundle.pre_ask1,
            entry_next_bid1=bundle.entry_next_snap_bid1,
            entry_next_ask1=bundle.entry_next_snap_ask1,
            entry_buy_sweep_extra_bp=bundle.entry_buy_sweep_extra_bp,
            entry_sell_sweep_extra_bp=bundle.entry_sell_sweep_extra_bp,
            entry_1m_vwap=bundle.entry_1m_vwap,
            spread_bp=bundle.spread_bp,
            limit_down_px=np.array([9.0], dtype=np.float64),
            limit_up_px=np.array([11.0], dtype=np.float64),
            exit_by_horizon=bundle.exit_data_by_horizon,
            horizon_source_types={"15m": "r_clock_l10"},
            day_idx=bundle.day_idx,
            f5_settle_day_idx=np.array([0], dtype=np.int32),
            is_f5_locked=np.array([False], dtype=bool),
            cutoff_limit_ret_bp=np.array([0.0], dtype=np.float64),
            realized_f5_ret_bp=np.array([0.0], dtype=np.float64),
            markets=np.array([mkt], dtype=object),
            boards=np.array([board], dtype=object),
            boundary_day_idx=1,
            purge_days=0,
            r7_by_market_board={},
        )
        haz_v = float(tgt["hazard_targets"]["15m"][0])
        assert haz_v == 0.0, f"{mkt} 薄盘口 hazard_target 被污染: {haz_v}"

        sigs, _info = _build_signals_from_predictions(
            market=mkt,
            side="buy",
            regime="unified_intraday",
            test_rows=np.array([0], dtype=np.int32),
            bundle=bundle,
            pred_entry_lcb_by_h={"15m": np.array([35.0], dtype=np.float64)},
            pred_haz_by_h={"15m": np.array([0.0], dtype=np.float64)},
            r7_by_market_board={},
            lim_up={day_s: {code: 11.0}},
            lim_dn={day_s: {code: 9.0}},
            phi_val=0.70,
            prior_t3m_row=np.array([600_000.0], dtype=np.float32),
            prior_depth_row=np.array([60_000.0], dtype=np.float32),
        )
        assert len(sigs) == 1, f"{mkt} 薄盘口未发射有效信号"
        sig = sigs[0]
        assert sig.is_exit_f5_locked is False
        assert sig.suggested_order_rmb > 0.0
        assert sig.entry_filled_ratio > 0.0

        ld = DynamicT1RelayLedger(
            current_date=day_s,
            initial_equity_rmb=INITIAL_EQUITY_RMB,
            initial_free_cash_rmb=5_000_000.0,
            initial_settled_shares={code: 9_500_000},
            initial_marks={code: 10.0},
            limit_up_prices={code: 11.0},
            limit_down_prices={code: 9.0},
            code_boards={code: board},
            ack_lag_ns=DEFAULT_ACK_LAG_NS,
        )
        res = ld.run_signal_stream(
            trading_dates=[day_s],
            signals=[sig],
            daily_close_marks={day_s: {code: 10.0}},
            daily_limit_ups={day_s: {code: 11.0}},
            daily_limit_downs={day_s: {code: 9.0}},
            target_ticket_rmb=None,
            min_notional_mode="continuous_q_star",
            enable_w4_waterfilling_q_star=True,
        )
        sm = res["summary"]
        assert int(sm["filled_entries"]) == 1
        assert int(sm["filled_exits"]) == 1
        assert int(sm["f5_locked_events"]) == 0
        assert int(sm["unresolved_open_legs"]) == 0
        assert float(sm["max_conservation_err_rmb"]) < 1e-6
        results_by_market[mkt] = {
            "hazard_target": haz_v,
            "is_f5_locked": bool(sig.is_exit_f5_locked),
            "suggested_order_rmb": float(sig.suggested_order_rmb),
            "filled_entries": int(sm["filled_entries"]),
            "filled_exits": int(sm["filled_exits"]),
            "f5_locked_events": int(sm["f5_locked_events"]),
            "max_conservation_err_rmb": float(sm["max_conservation_err_rmb"]),
        }
    return {
        "passed": True,
        "depth_rmb_tested": 60_000.0,
        "markets": results_by_market,
    }


def run_minute_staleness_lunch_firewall_rclock0935_and_6betah_check() -> dict[str, Any]:
    """L0-5 (R1-P0-1/3/7/8)：验证午休防火墙、90s 新鲜度门、1m 侧车命中、09:35:05 R-clock 拥堵屏蔽与 6 期限 beta_h。"""
    import io
    import pyarrow as pa
    import pyarrow.parquet as pq
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_joint_oof.data_loader import (
        ALL_6_BETA_H_COLS,
        ALL_6_BETA_H_HORIZONS,
        DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
        FLAG_OPEN5M_RCLOCK_TIMELY,
        S3_XSHE_SNAP_V4,
        S3_XSHG_L2_V3,
        S3_XSHG_SNAP_V4,
        SNAP_V4_RCLOCK_FEATURE_COLS,
        _vectorized_align_minute_table,
        build_authoritative_plugin_registry,
        load_market_panel_compact,
    )
    from research.t0_wave4_joint_oof.feature_mount import (
        S3_SSE340_COLLECTION,
        S3_W4_TRACK2,
        W4_DAILY_COLS,
        W4_MINUTE_COLS,
        attach_wave4_track2_features_to_panel,
    )
    from research.t0_track_b.panel_v2_schema import AUCTION_TWO_SEG_COLS, BASE_SNAPSHOT_V2_COLS, ETF_159_LEAD_COLS, HORIZON_NAMES_V2
    from research.t0_wave2.dual_base_synthesis_v1 import BRIDGE_DAILY_ALPHA_COLS
    from hashlib import sha256 as _sha256

    def _pb(tbl: pa.Table) -> bytes:
        buf = io.BytesIO()
        pq.write_table(tbl, buf)
        return buf.getvalue()

    day_s = "2024-06-24"
    # A/B/C: 午休防火墙 (13:03 vs 11:20), 90s 过期防火墙 (13:49:30 vs 13:25), 新鲜命中 (13:49:30 vs 13:49:00)
    t_1120 = (11 * 3600 + 20 * 60) * SECOND_NS
    t_1303 = (13 * 3600 + 3 * 60) * SECOND_NS
    t_1325 = (13 * 3600 + 25 * 60) * SECOND_NS
    t_1349 = (13 * 3600 + 49 * 60) * SECOND_NS
    t_134930 = t_1349 + 30 * SECOND_NS

    min_tbl_lunch = pa.table({
        "code": ["600000"],
        "bar_end_ns": np.array([t_1120], dtype=np.int64),
        "fut_avail_ns": np.array([t_1120], dtype=np.int64),
        "w4_s1_price_vol_elasticity_5m": np.array([2.5], dtype=np.float32),
    })
    m_lunch, _, _, st_lunch = _vectorized_align_minute_table(
        dec_codes=np.array(["600000"], dtype=object),
        dec_ns=np.array([t_1303], dtype=np.int64),
        dec_is_grid=np.array([False]),
        min_table=min_tbl_lunch,
        feat_cols=("w4_s1_price_vol_elasticity_5m",),
        day_str=day_s,
        spot_check_fn_enabled=False,
        enforce_same_half_day=True,
        max_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    )
    assert np.isnan(m_lunch[0, 0]) and st_lunch["lunch_blocked_rows"] == 1

    min_tbl_stale = pa.table({
        "code": ["600000", "600000"],
        "bar_end_ns": np.array([t_1325, t_1349], dtype=np.int64),
        "fut_avail_ns": np.array([t_1325, t_1349], dtype=np.int64),
        "w4_s1_price_vol_elasticity_5m": np.array([3.5, 7.5], dtype=np.float32),
    })
    m_stale, _, _, st_stale = _vectorized_align_minute_table(
        dec_codes=np.array(["600000"], dtype=object),
        dec_ns=np.array([t_134930], dtype=np.int64),
        dec_is_grid=np.array([False]),
        min_table=min_tbl_stale.slice(0, 1),
        feat_cols=("w4_s1_price_vol_elasticity_5m",),
        day_str=day_s,
        spot_check_fn_enabled=False,
        enforce_same_half_day=True,
        max_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    )
    assert np.isnan(m_stale[0, 0]) and st_stale["stale_blocked_rows"] == 1

    m_fresh, _, _, st_fresh = _vectorized_align_minute_table(
        dec_codes=np.array(["600000"], dtype=object),
        dec_ns=np.array([t_134930], dtype=np.int64),
        dec_is_grid=np.array([False]),
        min_table=min_tbl_stale,
        feat_cols=("w4_s1_price_vol_elasticity_5m",),
        day_str=day_s,
        spot_check_fn_enabled=False,
        enforce_same_half_day=True,
        max_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    )
    assert np.isclose(float(m_fresh[0, 0]), 7.5) and st_fresh["hit_rows"] == 1

    # D & E: Snap v4 flag_open5m_rclock_timely==0 屏蔽 09:40 SSE340/SZSE344/*_0935，且 6 列 beta_h 全部可区分加载
    t_0940 = (9 * 3600 + 40 * 60) * SECOND_NS
    expected_betas = {
        "3m": 0.80,
        "5m": 0.95,
        "15m": 1.10,
        "30m": 1.25,
        "60m": 1.40,
        "session_end": 1.65,
    }
    sse_all_340_cols = [f"sse_f_{i:03d}__win_0930_0935" for i in range(340)]
    sse_col = sse_all_340_cols[0]
    reg = build_authoritative_plugin_registry(
        {
            "w3_d130_tplusone_gainmass_0935": 34_505_000_000_000,
            "overnight_gap_barra_resid_bp": 34_200_000_000_000,
        },
        strict=False,
    )

    def _snap_v4_bytes(code_s: str, b_id: int) -> bytes:
        cols: dict[str, Any] = {
            "date": [day_s, day_s],
            "code": [code_s, code_s],
            "market_board": np.array([b_id, b_id], dtype=np.uint8),
            "trigger_kind": np.array([0, 0], dtype=np.uint8),
            "slot_id": np.array([0, 1], dtype=np.uint8),
            "state_flags": np.array([FLAG_BOOK_VALID, FLAG_BOOK_VALID | FLAG_OPEN5M_RCLOCK_TIMELY], dtype=np.uint8),
            "exit_lock_flags": np.array([0, 0], dtype=np.uint32),
            "decision_at_ns": np.array([t_0940, t_0940 + 60 * SECOND_NS], dtype=np.int64),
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
            "entry_next_d10_ask_rmb": np.array([1_200_000.0, 1_200_000.0], dtype=np.float32),
            "entry_next_d10_bid_rmb": np.array([1_100_000.0, 1_100_000.0], dtype=np.float32),
            "pre_buy_sweep_25k_bp": np.array([1.0, 1.0], dtype=np.float32),
            "pre_buy_sweep_100k_bp": np.array([3.0, 3.0], dtype=np.float32),
            "pre_sell_sweep_25k_bp": np.array([1.0, 1.0], dtype=np.float32),
            "pre_sell_sweep_100k_bp": np.array([3.0, 3.0], dtype=np.float32),
        }
        for c_rc in SNAP_V4_RCLOCK_FEATURE_COLS:
            cols[c_rc] = np.array([4.5, 4.5], dtype=np.float32)
        for c_v2 in (*BASE_SNAPSHOT_V2_COLS, *AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS):
            cols.setdefault(c_v2, np.array([2.0, 2.0], dtype=np.float32))
        for h_v2 in HORIZON_NAMES_V2:
            cols[f"exit_{h_v2}_bid1"] = np.array([10.02, 10.02], dtype=np.float32)
            cols[f"exit_{h_v2}_ask1"] = np.array([10.03, 10.03], dtype=np.float32)
            cols[f"exit_{h_v2}_vwap_1m"] = np.array([10.025, 10.025], dtype=np.float32)
            cols[f"exit_{h_v2}_next_bid1"] = np.array([10.02, 10.02], dtype=np.float32)
            cols[f"exit_{h_v2}_next_ask1"] = np.array([10.03, 10.03], dtype=np.float32)
        tbl = pa.table(cols).replace_schema_metadata({b"t0fp_panel_schema": b"snap_v4_448b"})
        return _pb(tbl)

    daily_w3_sh = _pb(pa.table({
        "date": [day_s],
        "code": ["600000"],
        "beta_20d_mkt": np.array([1.0], dtype=np.float32),
        **{f"beta_h_{hk}": np.array([bv], dtype=np.float32) for hk, bv in expected_betas.items()},
        "overnight_gap_barra_resid_bp": np.array([1.0], dtype=np.float32),
        "w3_d130_tplusone_gainmass_0935": np.array([8.8], dtype=np.float32),
    }))
    daily_w3_sz = _pb(pa.table({
        "date": [day_s],
        "code": ["000001"],
        "beta_20d_mkt": np.array([1.0], dtype=np.float32),
        **{f"beta_h_{hk}": np.array([bv], dtype=np.float32) for hk, bv in expected_betas.items()},
        "overnight_gap_barra_resid_bp": np.array([1.0], dtype=np.float32),
        "w3_d130_tplusone_gainmass_0935": np.array([8.8], dtype=np.float32),
    }))
    w2_sz_cols: dict[str, Any] = {"date": [day_s], "code": ["000001"], "morning_szse344_prior_score_raw": np.array([5.5], dtype=np.float32)}
    for c_w2 in BRIDGE_DAILY_ALPHA_COLS:
        if c_w2 not in ("morning_szse344_prior_score_decayed", "overnight_gap_barra_resid_bp"):
            w2_sz_cols[c_w2] = np.array([1.0], dtype=np.float32)
    sse_raw = _pb(pa.table({
        "date": [day_s],
        "code": ["600000"],
        **{c: np.array([9.9], dtype=np.float32) for c in sse_all_340_cols},
    }))
    w4_d_sh = _pb(pa.table({"date": [day_s], "code": ["600000"], **{c: np.array([1.5], dtype=np.float32) for c in W4_DAILY_COLS}}))
    w4_m_sh = _pb(pa.table({
        "code": ["600000"],
        "bar_end_ns": np.array([t_0940], dtype=np.int64),
        "fut_avail_ns": np.array([t_0940], dtype=np.int64),
        **{c: np.array([2.2], dtype=np.float32) for c in W4_MINUTE_COLS},
    }))
    objs = {
        f"{S3_XSHG_SNAP_V4}/{day_s}.parquet": _snap_v4_bytes("600000", 0),
        f"{S3_XSHE_SNAP_V4}/{day_s}.parquet": _snap_v4_bytes("000001", 2),
        "outputs/sirui/imported/wangly/t0fp-wave3/track-a-factors-20261223/daily_priors_w3_xshg.parquet": daily_w3_sh,
        "outputs/sirui/imported/wangly/t0fp-wave3/track-a-factors-20261223/daily_priors_w3_xshe.parquet": daily_w3_sz,
        "outputs/sirui/imported/wangly/t0fp-wave2/track-c-xshe-clean-bridge-20261223/daily_priors.parquet": _pb(pa.table(w2_sz_cols)),
        f"{S3_W4_TRACK2}/daily_priors_w4_xshg.parquet": w4_d_sh,
        f"{S3_W4_TRACK2}/minute_features_w4_xshg/{day_s}.parquet": w4_m_sh,
        S3_SSE340_COLLECTION: json.dumps({
            "schema_version": 1, "exchange": "XSHG", "columns": sse_all_340_cols,
            "banks": [{"root": "/home/wenjie/hdd-store/outputs/sirui/b0", "dates": [day_s]}],
        }).encode("utf-8"),
        f"outputs/sirui/b0/model328/shards/date={day_s}.parquet": sse_raw,
        f"outputs/sirui/b0/day_receipts/{day_s}/model328/receipt.json": json.dumps({
            "artifacts": [{"role": "panel", "sha256": _sha256(sse_raw).hexdigest()}]
        }).encode("utf-8"),
    }

    class _FakeS3:
        bucket = "fake"
        max_bytes = 256 * 1024 * 1024
        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            return objs.get(key)

    cat = DevSealedCatalog(max_date="2025-09-30")
    b_sh = load_market_panel_compact(
        market="XSHG",
        dates=(day_s,),
        admitted_track_a_cols=("w3_d130_tplusone_gainmass_0935",),
        registry=reg,
        s3=_FakeS3(),  # type: ignore[arg-type]
        catalog=cat,
        horizons=ALL_6_BETA_H_HORIZONS,
        spot_check_minute_align=False,
        prefetch_workers=1,
        snap_prefix_override=S3_XSHG_SNAP_V4,
        l2_prefix_override=S3_XSHG_L2_V3,
        enforce_minute_same_half_day=True,
        max_minute_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
        include_w4_unified_context_cols=True,
        cap_depth_proxy_at_400k=False,
    )
    assert b_sh.is_snap_v4 is True and b_sh.has_open5m_rclock_timely_flag is True
    for hk, bv in expected_betas.items():
        assert hk in b_sh.beta_h_by_horizon, f"缺少 beta_h_{hk}"
        assert np.isclose(float(b_sh.beta_h_by_horizon[hk][0]), bv, atol=1e-5)
    assert len({round(float(b_sh.beta_h_by_horizon[hk][0]), 4) for hk in ALL_6_BETA_H_HORIZONS}) == 6

    attach_wave4_track2_features_to_panel(
        b_sh,
        s3=_FakeS3(),  # type: ignore[arg-type]
        catalog=cat,
        max_date="2024-06-28",
        attach_barra17=False,
        attach_sse340=True,
        prefetch_workers=1,
    )
    f_sh = {c: i for i, c in enumerate(b_sh.feature_names)}
    # row 0: timely=0 -> 屏蔽 SSE340、*_0935 与 w4_s8；因果 rclock_5m_* 不受影响
    assert np.isnan(b_sh.X[0, f_sh[sse_col]])
    assert np.isnan(b_sh.X[0, f_sh["w3_d130_tplusone_gainmass_0935"]])
    assert np.isnan(b_sh.X[0, f_sh["w4_s8_t1_gain_overhang_x_gap_exhaustion"]])
    assert np.isfinite(b_sh.X[0, f_sh["rclock_5m_upper_wick_ratio"]])
    # row 1: timely=128 -> 放行
    assert np.isfinite(b_sh.X[1, f_sh[sse_col]])
    assert np.isfinite(b_sh.X[1, f_sh["w3_d130_tplusone_gainmass_0935"]])
    assert np.isfinite(b_sh.X[1, f_sh["w4_s8_t1_gain_overhang_x_gap_exhaustion"]])

    b_sz = load_market_panel_compact(
        market="XSHE",
        dates=(day_s,),
        admitted_track_a_cols=("w3_d130_tplusone_gainmass_0935",),
        registry=reg,
        s3=_FakeS3(),  # type: ignore[arg-type]
        catalog=cat,
        horizons=ALL_6_BETA_H_HORIZONS,
        spot_check_minute_align=False,
        prefetch_workers=1,
        snap_prefix_override=S3_XSHE_SNAP_V4,
        include_w2_szse344_prior=True,
        cap_depth_proxy_at_400k=False,
    )
    f_sz = {c: i for i, c in enumerate(b_sz.feature_names)}
    assert np.isnan(b_sz.X[0, f_sz["morning_szse344_prior_score_decayed"]])
    assert np.isfinite(b_sz.X[1, f_sz["morning_szse344_prior_score_decayed"]])
    assert len({round(float(b_sz.beta_h_by_horizon[hk][0]), 4) for hk in ALL_6_BETA_H_HORIZONS}) == 6

    return {
        "passed": True,
        "lunch_firewall_blocked": True,
        "stale_90s_blocked": True,
        "fresh_1m_sidecar_hit": True,
        "rclock0935_masked_sse340_szse344_and_w4s8": True,
        "beta_h_6_horizons_loaded_distinguishably": list(ALL_6_BETA_H_COLS),
        "beta_h_values": expected_betas,
    }


def build_wave4_seam_attribution_table() -> dict[str, Any]:
    """L0-3：构建 Wave 4 Route 1 P0 v4 单页接缝归因表（严格零证券代码、零合约代码）。"""
    rows = [
        {
            "cost_or_timing_item": "Snap v4 面板 / L2 v3 精确连接 / 236m 1m 侧车与 11:29:00 退出对齐 (R1-P0-1 / A2.1)",
            "label_layer": "统一盘中单树 unified_intraday 保留 l2_pre60s_*、open_gap_rclock_bp、rclock_5m_* 与触发上下文列；0x38 仅防守禁训仅入测驱动 Bellman 逃生",
            "optimizer_layer": "_select_clusters_no_clone 按全部 avail_hs entry 与 hazard 最大 |corr| 选代表，防止硬编码长期限误删 3m/5m 特征",
            "execution_ledger_layer": "L2 v3 按精确 (code, decision_at_ns) 连接全量 Grid18 U Wakeup；分钟侧车强制午休防火墙与 90s 新鲜度门；data_loader._exit_decision_ns_v4 直接委托 panel_v4_schema.exit_decision_ns_v4 对齐 C++ panel.hpp（h==5 上午 11:29:00、(11:29, 11:30] 截齐 11:29:00、午后 14:56:00，pm_wake_max_ns=14:55:00）",
            "deducted_count": "时间因果硬门（非叠加扣费）",
            "timestamp_rule": "max_l2_available_at_ns <= decision_at_ns；午后严禁配上午 bar 且 age <= 90s；上午退出封顶 11:29:00",
            "owner_module": "data_loader.py / panel_v4_schema.py / feature_mount.py / decay_curve_engine.py / orchestrator.py",
        },
        {
            "cost_or_timing_item": "收益锚点与薄盘口解耦 (R1-P0-2)",
            "label_layer": "t0+3s 触碰价 en_a(买)/en_b(卖) 至退出侧盘口；Snap v4 双市对称仅物理空侧/封死判锁，<100k 正常薄盘口永不置 locked/hazard=1",
            "optimizer_layer": "优先使用 Snap v4 个股级事前 (<= t0) 扫单阶梯 [0, 25k, 100k, pre_d10_rmb] 构造冲击曲线，缺失回退 book.json",
            "execution_ledger_layer": "t0+3s 实测深度与扫单价差并封顶/托底于 cage_px，超深度按 realized_entry_d10_rmb 截断 entry_filled_ratio",
            "deducted_count": "基础价差恰好 1 次；扫单增量恰好 1 次",
            "timestamp_rule": "事前阶梯 <= t0；实测深度与扫单 >= t0+3s",
            "owner_module": "continuous_sizing.py / orchestrator.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "6 期限分期限 Beta 对冲 (R1-P0-3)",
            "label_layer": "完整补载 beta_h_3m/5m/15m/30m/60m/session_end（合成旧夹具通过 optional_cols 容错）",
            "optimizer_layer": "按期限对应裁剪 [0.10, 3.50] 的 beta_h 剥离市场收益，仅缺失/非有限处回退 beta_20d_mkt",
            "execution_ledger_layer": "账簿四列拆账独立核算 pure_t0、期货基差、动态对冲与两融过夜息（误差 < 1e-6 RMB）",
            "deducted_count": "对称剥离与合成（零双扣）",
            "timestamp_rule": "bar_end_ns + 5s <= decision_at_ns",
            "owner_module": "data_loader.py / orchestrator.py / dynamic_t1_ledger.py",
        },
        {
            "cost_or_timing_item": "账簿内联 (h*(lambda_t), q*(lambda_t)) 与统一 fold_km (R1-P0-4)",
            "label_layer": "开仓与盘中 Bellman 统一使用同一份折内 fold_km_h 预期尾损 E[L_F5(board, fold_km_h)]；物理分离 <=sub_t_ns 事前盘口与 sub_t_ns+3s 执行字段",
            "optimizer_layer": "CandidateSignal 透传 w4_horizon_specs；同刻注水按 lam_rate*(h_min/h_ref)*C 联合选优 (h*(lambda_t), q*(lambda_t))，返回纯事前 ex_ante_expected_net_pnl_rmb",
            "execution_ledger_layer": "内联 w4_bellman_check 决策前按实时 leg.remaining_shares 与 <=sub_t_ns 盘口重算 c_sweep_live_bp / c_maker_live_bp，退出后再按 100% IOC 扫单 evaluate_q_execution_and_objective(calibrated_maker_cap_rmb=0.0) 与 sub_exit_touch_px/sweep/d10 同尺计价并钳制 [ld_px, lu_px]",
            "deducted_count": "事前期望尾损 1 次；100% IOC 主动扫单冲击 1 次；双边税费恰好 1 次",
            "timestamp_rule": "决策前严禁读 sub_t_ns+3s 执行字段；t_release >= t_fill + ack_lag（>= 50ms）；t_exit = min(14:56:57, sub_t + 3s)",
            "owner_module": "continuous_sizing.py / stopping_and_replacement.py / dynamic_t1_ledger.py / orchestrator.py",
        },
        {
            "cost_or_timing_item": "多老仓水线组合换仓 (R1-P0-5)",
            "label_layer": "实时按 [dec_ns-15s, dec_ns] 新鲜因果盘口重估老仓剩余边际净利与 IOC 平仓冲击",
            "optimizer_layer": "_eval_challenger_proj_gain 先剥离全部 realized_* 字段，严格读取纯 <=t0 的 allocations[i]['ex_ante_expected_net_pnl_rmb']；按水线升序组合 1..k 只老仓最大化合计净增量",
            "execution_ledger_layer": "仅当合计净增量 > switch_hysteresis_rmb 时同时触发 IOC 退出；待全部老仓 ack 释放后按真实 avail_b 以连续 q* 定量挑战者 B",
            "deducted_count": "实时迟滞门控；零 realized_* 前视泄漏；资金守恒误差 < 1e-6 RMB",
            "timestamp_rule": "投影严格 <= dec_ns；挑战者发单 >= max(t_ack_a for a in S)",
            "owner_module": "continuous_sizing.py / dynamic_t1_ledger.py / stopping_and_replacement.py",
        },
        {
            "cost_or_timing_item": "早期折 D_val 饥荒保护与收缩 LCB 兜底 (R1-P0-6)",
            "label_layer": "仅当去重后 len(uniq_val_days) >= 18（确保 D_val_cal >= 10 日）时执行 40%/1d/60% 切分早停",
            "optimizer_layer": "更短早期折禁用早停复用，改用保守固定 80 轮并将全部 val_days 投入 PAVA-HAC 校准",
            "execution_ledger_layer": "兜底公式改为 (1-w)*mu_prior + w*(raw+bias) - sz*se_pred，避免强正信号被硬压成负值",
            "deducted_count": "保守收缩（非置零/压负截断）",
            "timestamp_rule": "核心训练 < val_start - 1d purge；校准严格样本外",
            "owner_module": "decay_curve_engine.py",
        },
        {
            "cost_or_timing_item": "09:35:05 R-clock 拥堵门禁与早盘静态列隔离 (R1-P0-7)",
            "label_layer": "Snap v4 设 has_open5m_rclock_timely_flag=True（legacy 夹具 False）；bit7=0 时强制将 >=09:35:05 静态 E-clock 列（SSE340/SZSE344/*_0935/w4_s8）置 NaN",
            "optimizer_layer": "纯 09:30-09:35 静态快照列绑定 minutes_since_0930 时段衰减并在 _select_clusters_no_clone 限制代表上限 <= 24",
            "execution_ledger_layer": "因果 R-clock 列（rclock_5m_* 与 open_gap_rclock_bp）不受静态 E-clock 拥堵门禁误伤",
            "deducted_count": "因果时序门控与代表上限",
            "timestamp_rule": "flag_open5m_rclock_timely (1<<7) 缺失/为 0 时 fail-closed 屏蔽",
            "owner_module": "data_loader.py / feature_mount.py / decay_curve_engine.py",
        },
        {
            "cost_or_timing_item": "Layer-0 物理证伪器 L0-1..L0-5 (R1-P0-8)",
            "label_layer": "强化 L0-1（场景 B 多期限 w4_horizon_specs 注入 realized_* 99999.0 毒值 + 场景 C w4_bellman_checkpoints 执行字段 99999.0 毒值）、L0-2 零 Alpha 三方恒等式、L0-3 AST 零命中与 V5 接缝表",
            "optimizer_layer": "保留 L0-4 薄盘口永不误判 F5/hazard 与 L0-5 午休/90s 新鲜度/09:35:05 拥堵门/6 期限 beta_h，新增内联 Bellman 100% IOC 扫单同尺与未来不变性单测",
            "execution_ledger_layer": "全量 7 套 pytest + ast-grep 12/12 + check_guardrails --strict-tools + 7 冻结文件与父契约 SHA-256 零漂移验收",
            "deducted_count": "零容忍硬门控",
            "timestamp_rule": "I/O <= 2025-09-30；0 SQL / 0 SSH / 0 OOF",
            "owner_module": "physical_invariants_harness.py / test_wave4_longitudinal_invariants.py",
        },
        {
            "cost_or_timing_item": "Gate G2 v3 三档分流 / 封顶工期外推 / memory.stat 准入 / 双机信号包拆分 (A2/A3/A4)",
            "label_layer": "干净底座首轮归零 (clean_base_consecutive_nonpositive_entering=0)；废除研发淘汰门上 28 臂独立 Šidák 与双尺合取；移除已废除过渡尺 mat_w3_p16 54 臂全量重放",
            "optimizer_layer": "配对增量唯一绑定 w3_w4_matched_entry_exit_ruler 上 pure_t0_net_bp，四档优先级 target_achieved_stop(MBB max-t) -> auto_advance_wave5 -> human_review_pause -> branch_circuit_break；单折 300k/150k 封顶拟合耗时按 15 折外推消除 10 倍双重计费",
            "execution_ledger_layer": "后台线程连续采样 Linux cgroup memory.stat 两阶段分项准入（加载拟合私有面板/aux_pool/worker 瞬时峰值 + 账簿 shared_ctx 结构下界）<= 85 GiB 与可达盘口裁剪(.copy())；verify-v4-and-unlock-step4b 拒空/unknown 版本并绑定解锁回执；Step 4.B 支持 signals-only/ledgers-only 双机拆分（支持 --local-s3-root 只读本地镜像，4 份信号包绑定 readiness/curves SHA-256 验签，末步原子递增 TrialLedger 8->9/3->4）及邹哥汇报 --strict JSON 契约",
            "deducted_count": "非扣费治理与门禁（TrialLedger 诚实单次递增）",
            "timestamp_rule": "MBB 固定种子、默认 5 日块长、>=1000 次重抽样仅在 >=+4.1 bp/d 留出期审批启用",
            "owner_module": "contracts.py / orchestrator.py / verify_guard_efficiency.py / run_t0_wave4_joint_oof.py",
        },
    ]
    payload: dict[str, Any] = {
        "schema": SEAM_TABLE_SCHEMA,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "wave": "wave4-route1-merged-a2-prep",
        "revision": "v4_merged_b1_fix",
        "single_ledger_identity_tol_rmb": 1e-6,
        "conservation_tol_rmb": 1e-6,
        "ack_lag_ms_min": 50,
        "staleness_guard_seconds": 15,
        "minute_max_staleness_seconds": 90,
        "pm_wake_max_hms": "14:55:00",
        "d_val_purged_split_min_days": 18,
        "morning_static_cluster_rep_cap": 24,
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
        "# Wave 4 Route 1 合流版（A2/A3/A4）单页接缝归因表（V5 净室盲审基线）",
        "",
        f"- Schema: `{payload['schema']}`",
        f"- Wave: `{payload['wave']}` (`{payload['revision']}`)",
        "- 守恒与三方恒等式容差: `< 1e-6 RMB`",
        "- 最小回执延迟: `>= 50ms`；换仓盘口新鲜度硬窗: `[dec_ns - 15s, dec_ns]`；分钟侧车新鲜度上限: `90s`（同半日午休防火墙）",
        "- `D_val` 40%/1d/60% 切分门: `>= 18` 个唯一交易日（更短早期折固定 80 轮无早停复用）；早盘静态代表上限: `<= 24`",
        "- `pm_wake_max_ns`: `14:55:00`；上午 `h==5` 与 `(11:29, 11:30]` 严格对齐 `11:29:00`；`FLAG_OPEN5M_RCLOCK_TIMELY = 128`（`0x80`）",
        "- Gate G2 v3: 干净底座首轮归零，废除研发淘汰门上 28 臂独立 Šidák 与双尺合取，移除 `mat_w3_p16` 54 臂重放，唯一绑定同尺 `pure_t0_net_bp`",
        "- 工期与内存门: `300k/150k` 封顶按 15 折外推消除双重计费；后台线程连续采样 Linux cgroup `memory.stat` 两阶段分项准入（加载拟合 + 账簿 shared_ctx）<= 85 GiB 与可达盘口裁剪",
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
