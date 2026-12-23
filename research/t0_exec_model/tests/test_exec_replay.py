"""波次 3 轨 B（P1/P6/R1–R7）全套合成逐笔反例与条件逆向偏差证伪单元测试。"""
from __future__ import annotations

import json
from pathlib import Path
import random
import subprocess
import sys

import numpy as np
import pytest

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    CatalogBoundaryError,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, T1StockInventory, eval_kernel_sha256
from research.t0_exec_model import (
    AsymmetricExecCostModel,
    BOOK_MARKET_BOARDS,
    BOOK_POOLS,
    BookSnapshotState,
    ConditionalExitCalibrationTable,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_SEND_LAT_NS,
    EXPECTED_BOOK_JSON_SHA256,
    EXPECTED_DEV_CATALOG_SHA256,
    EXPECTED_EVAL_KERNEL_SHA256,
    EXPECTED_WAVE_SPEC_SCHEMA_SHA256,
    F5SettlementInfo,
    FEE_BP,
    L2TickEvent,
    LotRejectTelemetry,
    MANDATORY_POOL_SLICES,
    MIN_NOTIONAL_LEGACY_RMB,
    MIN_NOTIONAL_SLICED_RMB,
    PRICE_BUCKET_LABELS,
    SlicedBookImpactModel,
    WARMUP_CUTOFF_DATE,
    calibrate_from_replay_records,
    extract_latency_quantile_ns,
    load_stage0_latency_profile,
    normalize_market_board,
    price_to_bucket,
    replay_maker_exit_window,
    resolve_book_group_keys,
    size_sliced_t0_order,
    sweep_book_ladder_shares,
    validate_cond_state,
    validate_warmup_calibration_dates,
)
from research.t0_track_b.panel_v2_schema import DECISION_CUTOFFS_NS_V2, PM_AUCTION_NS, SECOND_NS

REPO_ROOT = Path(__file__).resolve().parents[3]
STAGE0_DIR = Path(r"E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222/stage0-wenjie-doris")
BOOK_JSON = STAGE0_DIR / "book.json"
CLI_SCRIPT = REPO_ROOT / "scripts" / "calibrate_w3_asymmetric_exec.py"

BASE_T_EXIT = DECISION_CUTOFFS_NS_V2[1]  # 09:35:00
BASE_T_PLACE = BASE_T_EXIT - 60 * SECOND_NS  # 09:34:00


def _default_cs(
    pred_drift_bp: float = 0.0,
    queue_ahead_ratio: float = 1.0,
    ofi_60s: float = 0.0,
    spread_ticks: float = 2.0,
    available_at_ns: int = BASE_T_PLACE - SECOND_NS,
) -> dict[str, float | int]:
    return {
        "pred_drift_bp": pred_drift_bp,
        "queue_ahead_ratio": queue_ahead_ratio,
        "ofi_60s": ofi_60s,
        "spread_ticks": spread_ticks,
        "available_at_ns": available_at_ns,
    }


def _snap(
    t_ns: int,
    bid1: float,
    ask1: float,
    bid_qty: int = 1000,
    ask_qty: int = 1000,
    *,
    bid2: tuple[float, int] | None = None,
    ask2: tuple[float, int] | None = None,
    halted: bool = False,
) -> BookSnapshotState:
    bids = ((bid1, bid_qty),) if bid1 > 0 else ()
    asks = ((ask1, ask_qty),) if ask1 > 0 else ()
    if bid2 is not None and bids:
        bids = (bids[0], bid2)
    if ask2 is not None and asks:
        asks = (asks[0], ask2)
    return BookSnapshotState(
        event_time_ns=t_ns,
        receive_time_ns=t_ns,
        bid_levels=bids,
        ask_levels=asks,
        halted=halted,
    )


def test_01_frozen_hashes_and_ast_zero_raw_parquet() -> None:
    assert eval_kernel_sha256() == EXPECTED_EVAL_KERNEL_SHA256
    assert file_sha256(Path(dev_catalog.__file__).resolve()) == EXPECTED_DEV_CATALOG_SHA256
    assert file_sha256(Path(wave_spec_schema.__file__).resolve()) == EXPECTED_WAVE_SPEC_SCHEMA_SHA256
    assert file_sha256(BOOK_JSON) == EXPECTED_BOOK_JSON_SHA256

    violations = scan_ast_raw_parquet_violations(REPO_ROOT / "research" / "t0_exec_model")
    violations += scan_source_for_raw_parquet_violations(
        CLI_SCRIPT.read_text(encoding="utf-8"),
        rel_path=CLI_SCRIPT.name,
    )
    assert violations == []


def test_02_real_book_20_groups_7_slices_monotonic_interp_and_tick_floor() -> None:
    model = SlicedBookImpactModel.from_book_json_path(BOOK_JSON)
    assert len(model.group_keys_present) == 20
    assert model.q_yuan == (50_000.0, 100_000.0, 200_000.0, 500_000.0, 1_000_000.0)

    # 7 大切片精确映射（含 CSI1800 / NON_INDEX_LIQUID / CUSTOM 冲突校验）
    assert resolve_book_group_keys("XSHE", "chinext", "NON_INDEX_LIQUID") == ("XSHE.chinext.other",)
    assert resolve_book_group_keys("XSHG", "main", "CSI1800", native_pool="csi500") == ("XSHG.main.csi500",)
    assert resolve_book_group_keys("XSHG", "main", "CSI1800") == ("XSHG.main.csi500", "XSHG.main.csi1000")
    assert resolve_book_group_keys("XSHE", "main", "CUSTOM_VOL_DEPTH_TOP_BASKET", native_pool="csi2000") == (
        "XSHE.main.csi2000",
    )
    assert len(resolve_book_group_keys("XSHE", "main", "CUSTOM_VOL_DEPTH_TOP_BASKET")) == 5

    with pytest.raises(ValueError):
        resolve_book_group_keys("XSHG", "main", "CSI1800", native_pool="csi2000")
    with pytest.raises(ValueError):
        normalize_market_board("XSHG", "chinext")

    # 亚 5 万单调线性插值：extra(20k) == 0.4 * extra(50k), extra(30k) == 0.6 * extra(50k)
    r20 = model.estimate_entry_impact_bp("XSHE", "chinext", "CSI1000", 1, "buy", 20_000.0, pre_mid=20.0)
    r30 = model.estimate_entry_impact_bp("XSHE", "chinext", "CSI1000", 1, "buy", 30_000.0, pre_mid=20.0)
    r50 = model.estimate_entry_impact_bp("XSHE", "chinext", "CSI1000", 1, "buy", 50_000.0, pre_mid=20.0)
    r100 = model.estimate_entry_impact_bp("XSHE", "chinext", "CSI1000", 1, "buy", 100_000.0, pre_mid=20.0)
    assert 0.0 < r20["extra_sweep_bp"] < r30["extra_sweep_bp"] < r50["extra_sweep_bp"] < r100["extra_sweep_bp"]
    assert r20["extra_sweep_bp"] == pytest.approx(0.4 * r50["extra_sweep_bp"], rel=1e-9)
    assert r30["extra_sweep_bp"] == pytest.approx(0.6 * r50["extra_sweep_bp"], rel=1e-9)

    # 修复真实 book.json 09:30 XSHE.chinext.csi1000 在 500k -> 1000k 间的幸存者非单调反转
    e500 = model.interpolate_extra_sweep_bp("XSHE.chinext.csi1000", 2, "buy", 500_000.0)
    e1000 = model.interpolate_extra_sweep_bp("XSHE.chinext.csi1000", 2, "buy", 1_000_000.0)
    assert e1000 >= e500

    # 低价股 1-tick 最小半价差地板：5 元股半价差地板 = 0.5 * 0.01 / 5.0 * 1e4 = 10 bp
    low_px = model.estimate_entry_impact_bp(
        "XSHE", "main", "CSI300", 1, "buy", 20_000.0, pre_mid=5.0, spread_bp=2.0
    )
    assert low_px["tick_floor_bp"] == pytest.approx(10.0)
    assert low_px["half_spread_used_bp"] == pytest.approx(10.0)

    # 所有 20 组 × 全 90 时段 × 买卖双侧单调不减
    for m, b in BOOK_MARKET_BOARDS:
        for pk in BOOK_POOLS:
            gk = f"{m}.{b}.{pk}"
            for ci in range(len(model.cutoffs)):
                for s in ("buy", "sell"):
                    es = [model.interpolate_extra_sweep_bp(gk, ci, s, q) for q in (20_000, 30_000, 50_000, 100_000, 500_000, 1_000_000)]
                    assert es == sorted(es)


def test_03_stage0_latency_histogram_extraction_positive_floor() -> None:
    edges = [0, 1000, 10_000, 100_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000,
             20_000_000, 50_000_000, 100_000_000, 200_000_000, 500_000_000, 1_000_000_000,
             2_000_000_000, 5_000_000_000, 10_000_000_000, 30_000_000_000, 60_000_000_000,
             300_000_000_000, 900_000_000_000, 3_600_000_000_000, 86_400_000_000_000]
    counts = [0.0] * 23
    counts[9] = 90.0   # <= 50ms
    counts[10] = 6.0   # <= 100ms (cum 96%)
    counts[11] = 4.0   # <= 200ms
    assert extract_latency_quantile_ns(edges, counts, 0.95) == 100_000_000
    assert extract_latency_quantile_ns(edges, counts, 0.50) == 50_000_000

    # 真实 Stage0 events.json（沪市 R==E 桶 0，深市缺省）必须守住 >= 50ms 正地板，严禁取 0
    prof_sh = load_stage0_latency_profile(STAGE0_DIR, group_key="XSHG.main.csi300")
    assert prof_sh.raw_trade_p95_ns == 0
    assert prof_sh.source_has_independent_r_clock is False
    assert prof_sh.floor_applied is True
    assert prof_sh.effective_ack_lag_ns == DEFAULT_ACK_LAG_NS
    assert prof_sh.stress_ack_lag_ns >= prof_sh.effective_ack_lag_ns

    prof_sz = load_stage0_latency_profile(STAGE0_DIR, group_key="XSHE.chinext.csi1000")
    assert prof_sz.raw_trade_p95_ns is None
    assert prof_sz.effective_ack_lag_ns == DEFAULT_ACK_LAG_NS
    assert prof_sz.clock_p95_ns is not None and prof_sz.clock_p95_ns > 0
    assert_zero_security_codes(prof_sz.to_dict())


def test_04_p6_four_cap_sizing_csi2000_lot_cliff_and_telemetry() -> None:
    # 四重上限各自生效
    r_depth = size_sliced_t0_order(
        board="00", side="buy", ref_price=10.0, target_ticket_rmb=100_000.0,
        prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=120_000.0, inv_cap_rmb=200_000.0,
    )
    assert r_depth.binding_cap == "opp_l2_depth_25pct"
    assert r_depth.raw_budget_rmb == pytest.approx(30_000.0)
    assert r_depth.shares == 3000

    # 中证 2000 50~100 元股价：25,000 元 / 85 元 = 294 -> 整手 200 股 = 17,000 元
    # 传统 20k 门槛发生整手拒单断崖；20k/30k 档 10k 门槛正常放行！
    r_legacy = size_sliced_t0_order(
        board="300", side="buy", ref_price=85.0, target_ticket_rmb=25_000.0,
        prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        min_notional_mode="legacy_100k_parity",
    )
    assert r_legacy.shares == 0
    assert r_legacy.lot_rejected is True
    assert r_legacy.budget_rejected is False
    assert r_legacy.min_notional_rmb == MIN_NOTIONAL_LEGACY_RMB

    r_sliced = size_sliced_t0_order(
        board="300", side="buy", ref_price=85.0, target_ticket_rmb=25_000.0,
        prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        min_notional_mode="sliced_20k_30k",
    )
    assert r_sliced.shares == 200
    assert r_sliced.planned_notional_rmb == pytest.approx(17_000.0)
    assert r_sliced.lot_rejected is False
    assert r_sliced.min_notional_rmb == MIN_NOTIONAL_SLICED_RMB

    # 科创板 688：200 股起 + 1 股递增；卖出不足 200 股允许一次性零股全清
    r_star_buy_reject = size_sliced_t0_order(
        board="688", side="buy", ref_price=120.0, target_ticket_rmb=20_000.0,
        prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
    )
    assert r_star_buy_reject.lot_rejected is True and r_star_buy_reject.reason == "below_star_200_min_lot"

    r_star_buy_ok = size_sliced_t0_order(
        board="688", side="buy", ref_price=100.0, target_ticket_rmb=25_550.0,
        prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
    )
    assert r_star_buy_ok.shares == 255

    r_star_sell_odd = size_sliced_t0_order(
        board="688", side="sell", ref_price=120.0, target_ticket_rmb=30_000.0,
        prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inventory=T1StockInventory(sellable_shares=150, buy_quota_rmb=0.0),
    )
    assert r_star_sell_odd.shares == 150 and r_star_sell_odd.lot_rejected is False

    # 5 档股价桶监控台账
    assert [price_to_bucket(p) for p in (8.0, 20.0, 40.0, 85.0, 150.0)] == list(PRICE_BUCKET_LABELS)
    tel = LotRejectTelemetry()
    tel.record("CSI2000", r_legacy)
    tel.record("CSI2000", r_sliced)
    s50_100 = tel.summary_for("CSI2000", "50-100")
    assert s50_100["budget_eligible"] == 2
    assert s50_100["lot_rejected"] == 1
    assert s50_100["lot_reject_rate"] == pytest.approx(0.5)
    assert_zero_security_codes(tel.to_dict())


def test_05_r1_m_T_anchoring_early_fill_and_timeout_decomposition() -> None:
    # 场景 A：买先腿在 10.01 挂卖一提前成交，随后价格上涨到 m_T = 10.05（踏空 4bp 计入锚定成本）
    pre = _snap(BASE_T_PLACE - SECOND_NS, 9.99, 10.01, bid_qty=500, ask_qty=200)
    mid_snap = _snap(BASE_T_PLACE + 20 * SECOND_NS, 9.99, 10.01, bid_qty=500, ask_qty=200)
    t_snap = _snap(BASE_T_EXIT, 10.04, 10.06, bid_qty=2000, ask_qty=2000)
    t3_snap = _snap(BASE_T_EXIT + 3 * SECOND_NS, 10.04, 10.06, bid_qty=2000, ask_qty=2000)
    events = [
        L2TickEvent(BASE_T_PLACE + 5 * SECOND_NS, BASE_T_PLACE + 5 * SECOND_NS, "trade", 1, 1, 10.01, 500, "B", bid_id=200, ask_id=100),
    ]
    rec_fill = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="main", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=300, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_snap,
        timeout_sweep_snapshot=t3_snap, events=events, cond_state=_default_cs(),
        intermediate_snapshots=(mid_snap,),
    )
    assert rec_fill.filled_maker_shares == 300 and rec_fill.swept_rem_shares == 0
    assert rec_fill.exit_cost_anchored_bp == pytest.approx((10.05 - 10.01) / 10.05 * 1e4, rel=1e-9)
    assert rec_fill.early_fill_opportunity_bp == pytest.approx((10.05 - 10.00) / 10.05 * 1e4, rel=1e-9)
    assert rec_fill.nofill_adverse_drift_bp == 0.0

    # 场景 B：未成交超时扫单，T -> T+3s 暴跌，验证 exit_cost == nofill_adverse_drift + sweep_impact 精确守恒
    t_snap_b = _snap(BASE_T_EXIT, 9.99, 10.01, bid_qty=2000, ask_qty=2000)
    t3_snap_b = _snap(BASE_T_EXIT + 3 * SECOND_NS, 9.95, 9.97, bid_qty=100, ask_qty=2000, bid2=(9.93, 500))
    rec_miss = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="main", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=300, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_snap_b,
        timeout_sweep_snapshot=t3_snap_b, events=[], cond_state=_default_cs(pred_drift_bp=-10.0),
    )
    assert rec_miss.filled_maker_shares == 0 and rec_miss.swept_rem_shares == 300
    expected_vwap = (100 * 9.95 + 200 * 9.93) / 300.0
    assert rec_miss.realized_exit_px == pytest.approx(expected_vwap, rel=1e-9)
    assert rec_miss.exit_cost_anchored_bp == pytest.approx(
        rec_miss.nofill_adverse_drift_bp + rec_miss.sweep_impact_at_timeout_bp, rel=1e-9
    )
    assert rec_miss.nofill_adverse_drift_bp == pytest.approx((10.00 - 9.96) / 10.00 * 1e4, rel=1e-9)


def test_06_r2_cond_state_causality_firewall() -> None:
    with pytest.raises(CausalLeakageError):
        validate_cond_state(_default_cs(available_at_ns=BASE_T_PLACE + 1), t_place_ns=BASE_T_PLACE)

    pre = _snap(BASE_T_PLACE - SECOND_NS, 9.99, 10.01)
    t_s = _snap(BASE_T_EXIT, 9.99, 10.01)
    with pytest.raises(CausalLeakageError):
        replay_maker_exit_window(
            date="2024-03-04", market="XSHE", board="main", pool_slice="CSI300", slot_idx=1, horizon="5m",
            entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
            send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
            timeout_sweep_snapshot=t_s, events=[], cond_state=_default_cs(available_at_ns=BASE_T_PLACE + 100),
        )

    # 缺字段或负 queue_ahead_ratio 硬拒
    with pytest.raises(ValueError):
        validate_cond_state({"pred_drift_bp": 0.0, "ofi_60s": 0.0, "spread_ticks": 1.0})
    with pytest.raises(ValueError):
        validate_cond_state(_default_cs(queue_ahead_ratio=-0.1))


def test_07_r3_send_latency_queue_position_and_exact_fifo() -> None:
    pre = _snap(BASE_T_PLACE - SECOND_NS, 9.99, 10.01, bid_qty=500, ask_qty=500)
    t_s = _snap(BASE_T_EXIT, 9.99, 10.01, bid_qty=1000, ask_qty=1000)
    # 1) 在 [t_place, t_place + send_lat] 内发生 800 股对手成交，我方尚未入簿绝不成交
    ev_before_arr = [
        L2TickEvent(BASE_T_PLACE + 10_000_000, BASE_T_PLACE + 10_000_000, "trade", 1, 1, 10.01, 800, "B", bid_id=20, ask_id=10),
    ]
    rec_early = replay_maker_exit_window(
        date="2024-03-04", market="XSHG", board="main", pool_slice="CSI300", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
        timeout_sweep_snapshot=t_s, events=ev_before_arr, cond_state=_default_cs(),
    )
    assert rec_early.filled_maker_shares == 0

    # 2) 入簿后同价对手成交先扣完 Q_ahead=500，超出 150 股部分成交，余下 50 股超时扫买一
    ev_partial = [
        L2TickEvent(BASE_T_PLACE + SECOND_NS, BASE_T_PLACE + SECOND_NS, "trade", 1, 1, 10.01, 650, "B", bid_id=200, ask_id=100),
    ]
    rec_part = replay_maker_exit_window(
        date="2024-03-04", market="XSHG", board="main", pool_slice="CSI300", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
        timeout_sweep_snapshot=t_s, events=ev_partial, cond_state=_default_cs(),
    )
    assert rec_part.filled_maker_shares == 150
    assert rec_part.swept_rem_shares == 50
    assert rec_part.fill_fraction == pytest.approx(0.75)
    assert rec_part.realized_exit_px == pytest.approx((150 * 10.01 + 50 * 9.99) / 200.0)

    # 3) 成交价严格穿透挂单价（10.02 > 10.01）时无视队头直接全部成交
    ev_through = [
        L2TickEvent(BASE_T_PLACE + SECOND_NS, BASE_T_PLACE + SECOND_NS, "trade", 1, 1, 10.02, 100, "B", bid_id=200, ask_id=100),
    ]
    rec_th = replay_maker_exit_window(
        date="2024-03-04", market="XSHG", board="main", pool_slice="CSI300", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
        timeout_sweep_snapshot=t_s, events=ev_through, cond_state=_default_cs(),
    )
    assert rec_th.filled_maker_shares == 200
    assert rec_th.diag.strict_cross_triggered is True


def test_08_r3_xshe_non_limit_fak_and_cancel_attribution() -> None:
    pre = _snap(BASE_T_PLACE - SECOND_NS, 9.99, 10.01, bid_qty=500, ask_qty=500)
    t_s = _snap(BASE_T_EXIT, 9.99, 10.01, bid_qty=1000, ask_qty=1000)

    # 反例 1：深市非限价单撤单 + <1s FAK 部分成交残单撤单 + 无 order_id 证明在前的撤单，均严禁虚减队头
    events_bad = [
        L2TickEvent(BASE_T_PLACE - 200_000_000, BASE_T_PLACE - 200_000_000, "order", 1, 1, 10.01, 200, "S", order_id=11, ord_type="M"),
        L2TickEvent(BASE_T_PLACE + 200_000_000, BASE_T_PLACE + 200_000_000, "cancel", 1, 2, 10.01, 200, "S", order_id=11),
        L2TickEvent(BASE_T_PLACE - 100_000_000, BASE_T_PLACE - 100_000_000, "order", 1, 3, 10.01, 200, "S", order_id=12, ord_type="L"),
        L2TickEvent(BASE_T_PLACE + 100_000_000, BASE_T_PLACE + 100_000_000, "trade", 1, 4, 10.01, 100, "B", bid_id=99, ask_id=12),
        L2TickEvent(BASE_T_PLACE + 300_000_000, BASE_T_PLACE + 300_000_000, "cancel", 1, 5, 10.01, 100, "S", order_id=12),
        # 未知/新来的撤单
        L2TickEvent(BASE_T_PLACE + 500_000_000, BASE_T_PLACE + 500_000_000, "cancel", 1, 6, 10.01, 400, "S", order_id=9999),
        # 仅 300 股对手成交，若撤单被误扣则错误成交，正确行为应为 0 成交
        L2TickEvent(BASE_T_PLACE + 2 * SECOND_NS, BASE_T_PLACE + 2 * SECOND_NS, "trade", 1, 7, 10.01, 300, "B", bid_id=100, ask_id=13),
    ]
    rec_bad = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="chinext", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
        timeout_sweep_snapshot=t_s, events=events_bad, cond_state=_default_cs(),
        ahead_order_ids={(1, 11): 200},  # 即使误入 ahead，因非限价单仍被剥离
    )
    assert rec_bad.filled_maker_shares == 0
    assert rec_bad.diag.non_limit_orders_stripped == 1
    assert rec_bad.diag.non_limit_cancels_stripped == 1
    assert rec_bad.diag.fak_cancels_stripped == 1
    assert rec_bad.diag.cancels_attributed_behind == 1

    # 正例 2：明确由 order_id 证明位于我方之前的限价单撤单 400 股后，队头剩 100 股，300 股成交刚好触发我方全成交
    events_good = [
        L2TickEvent(BASE_T_PLACE + 500_000_000, BASE_T_PLACE + 500_000_000, "cancel", 1, 1, 10.01, 400, "S", order_id=501),
        L2TickEvent(BASE_T_PLACE + 2 * SECOND_NS, BASE_T_PLACE + 2 * SECOND_NS, "trade", 1, 2, 10.01, 300, "B", bid_id=600, ask_id=502),
    ]
    rec_good = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="chinext", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
        timeout_sweep_snapshot=t_s, events=events_good, cond_state=_default_cs(),
        ahead_order_ids={(1, 501): 400, (1, 502): 100},
    )
    assert rec_good.diag.cancels_proven_ahead == 1
    assert rec_good.filled_maker_shares == 200

    # 防双扣：排在前的订单先被成交 400 股，再收到迟到/残余撤单，不能把剩余 100 股再减成负数
    events_no_double = [
        L2TickEvent(BASE_T_PLACE + SECOND_NS, BASE_T_PLACE + SECOND_NS, "trade", 1, 1, 10.01, 400, "B", bid_id=600, ask_id=501),
        L2TickEvent(BASE_T_PLACE + 2 * SECOND_NS, BASE_T_PLACE + 2 * SECOND_NS, "cancel", 1, 2, 10.01, 400, "S", order_id=501),
    ]
    rec_nd = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="chinext", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_s,
        timeout_sweep_snapshot=t_s, events=events_no_double, cond_state=_default_cs(),
        ahead_order_ids={(1, 501): 400, (1, 502): 100},
    )
    assert rec_nd.filled_maker_shares == 0


def test_09_r3_limit_down_and_limit_up_f5_rollover_plus_closing_auction_filter() -> None:
    pre = _snap(BASE_T_PLACE - SECOND_NS, 9.99, 10.01)
    # 跌停锁死（bid_levels 为空）：未提供 f5_settlement 必须报错；提供则准确顺延
    t_dn = _snap(BASE_T_EXIT, 0.0, 9.00)
    with pytest.raises(ValueError):
        replay_maker_exit_window(
            date="2024-03-04", market="XSHE", board="main", pool_slice="CSI1000", slot_idx=1, horizon="5m",
            entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
            send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_dn,
            timeout_sweep_snapshot=t_dn, events=[], cond_state=_default_cs(pred_drift_bp=-30.0),
        )

    f5_dn = F5SettlementInfo(settle_px=8.50, settle_date="2024-03-05", settle_clock_ns=34_200_000_000_000)
    rec_dn = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="main", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_dn,
        timeout_sweep_snapshot=t_dn,
        # 注入 14:57:01 收盘集合竞价事件，验证被物理剥离
        events=[L2TickEvent(PM_AUCTION_NS + SECOND_NS, PM_AUCTION_NS + SECOND_NS, "trade", 1, 1, 10.50, 9999, "B", bid_id=2, ask_id=1)],
        cond_state=_default_cs(pred_drift_bp=-30.0),
        f5_settlement=f5_dn,
    )
    assert rec_dn.is_f5_locked is True
    assert rec_dn.f5_settle_date == "2024-03-05"
    assert rec_dn.realized_exit_px == pytest.approx(8.50)
    assert rec_dn.diag.closing_auction_events_excluded == 1
    assert rec_dn.exit_cost_anchored_bp == pytest.approx((9.00 - 8.50) / 9.00 * 1e4, rel=1e-9)

    # 卖先腿遇涨停锁死（ask_levels 为空）：镜像 F5 顺延
    t_up = _snap(BASE_T_EXIT, 11.00, 0.0)
    f5_up = F5SettlementInfo(settle_px=11.50, settle_date="2024-03-05", settle_clock_ns=34_200_000_000_000)
    rec_up = replay_maker_exit_window(
        date="2024-03-04", market="XSHE", board="main", pool_slice="CSI1000", slot_idx=1, horizon="5m",
        entry_side="sell", q_own_shares=200, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre, horizon_T_snapshot=t_up,
        timeout_sweep_snapshot=t_up, events=[], cond_state=_default_cs(pred_drift_bp=30.0),
        f5_settlement=f5_up,
    )
    assert rec_up.is_f5_locked is True
    assert rec_up.exit_cost_anchored_bp == pytest.approx(-1.0 * (11.00 - 11.50) / 11.00 * 1e4, rel=1e-9)


def test_10_opus_section2_conditional_adverse_drift_falsification() -> None:
    """Opus 盲审第二节核心定量证伪：对比无条件朴素拼装成本 vs m_T 锚定条件成本并断言不利档自动回退吃单。"""
    rng = random.Random(42)
    dates = [f"2024-01-{d:02d}" for d in range(2, 22)]
    records = []
    for d in dates:
        for entry_side in ("buy", "sell"):
            sign_exit = 1.0 if entry_side == "buy" else -1.0
            for regime in ("adverse", "neutral", "favorable"):
                for _ in range(2):
                    if regime == "adverse":
                        s_pred = -14.0 + rng.uniform(-2.0, 2.0)
                        s_ret_T = -12.0 + rng.uniform(-2.0, 2.0)
                        s_ret_T3 = -12.0 + rng.uniform(-3.0, 1.0)
                        opp_qty = 100
                        q_ahead = 1200
                    elif regime == "neutral":
                        s_pred = rng.uniform(-2.0, 2.0)
                        s_ret_T = rng.uniform(-1.0, 1.0)
                        s_ret_T3 = rng.uniform(-0.5, 0.5)
                        opp_qty = 1800
                        q_ahead = 400
                    else:
                        s_pred = 12.0 + rng.uniform(-2.0, 2.0)
                        s_ret_T = 10.0 + rng.uniform(-2.0, 2.0)
                        s_ret_T3 = 2.0 + rng.uniform(-1.0, 1.0)
                        opp_qty = 2500
                        q_ahead = 300

                    hs = 0.01
                    mid0 = 20.0
                    bid0, ask0 = mid0 - hs, mid0 + hs
                    p_lim = ask0 if entry_side == "buy" else bid0
                    m_T = mid0 * (1.0 + sign_exit * s_ret_T * 1e-4)
                    m_T3 = m_T * (1.0 + sign_exit * s_ret_T3 * 1e-4)
                    opp_char = "B" if entry_side == "buy" else "S"

                    rec = replay_maker_exit_window(
                        date=d, market="XSHE", board="chinext", pool_slice="CSI1000", slot_idx=1, horizon="5m",
                        entry_side=entry_side, q_own_shares=400, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
                        send_lat_ns=DEFAULT_SEND_LAT_NS,
                        pre_place_snapshot=_snap(BASE_T_PLACE - SECOND_NS, bid0, ask0, bid_qty=q_ahead, ask_qty=q_ahead),
                        horizon_T_snapshot=_snap(BASE_T_EXIT, m_T - hs, m_T + hs, bid_qty=2000, ask_qty=2000),
                        timeout_sweep_snapshot=_snap(BASE_T_EXIT + 3 * SECOND_NS, m_T3 - hs, m_T3 + hs, bid_qty=2000, ask_qty=2000),
                        events=[L2TickEvent(BASE_T_PLACE + 5 * SECOND_NS, BASE_T_PLACE + 5 * SECOND_NS, "trade", 1, 1, p_lim, opp_qty, opp_char, bid_id=200 if opp_char == "B" else 10, ask_id=10 if opp_char == "B" else 200)],
                        cond_state=_default_cs(pred_drift_bp=sign_exit * s_pred, queue_ahead_ratio=q_ahead / 400.0),
                    )
                    records.append(rec)

    cal = calibrate_from_replay_records(records, use_empirical_terciles=True, min_bin_obs=10)
    audit = cal.r7_falsification_audit
    # 朴素无条件拼装成本大幅低估不利漂移分档的真实锚定成本
    assert audit["adverse_bin_gap_vs_naive_bp"] > 8.0
    assert audit["adverse_bin_maker_auto_disabled"] is True
    assert cal.global_by_bin["adverse"]["recommended_exit_mode"] == "taker_immediate"
    assert cal.global_by_bin["neutral"]["recommended_exit_mode"] == "maker_then_sweep"
    assert audit["ex_ante_policy_cost_bp"] <= audit["always_maker_cost_bp"] + 1e-9
    assert audit["ex_ante_policy_cost_bp"] <= audit["always_taker_cost_bp"] + 1e-9

    # 端到端 AsymmetricExecCostModel 接口契约 11 项必填键校验
    book_model = SlicedBookImpactModel.from_book_json_path(BOOK_JSON)
    model = AsymmetricExecCostModel(book_model, cal, latency_profile=load_stage0_latency_profile(STAGE0_DIR))
    out_adv = model.estimate(
        "XSHE", "chinext", "CSI1000", 1, "buy", 30_000.0, 20.0, 10.0, 400_000.0, "5m",
        _default_cs(pred_drift_bp=-14.0),
    )
    required_keys = {
        "entry_cost_bp", "exit_expected_cost_bp", "exit_cost_lcb_bp", "exit_cost_ucb_bp",
        "exit_maker_fill_prob", "nofill_adverse_drift_bp", "early_fill_opportunity_bp",
        "recommended_exit_mode", "total_roundtrip_cost_bp", "total_roundtrip_cost_ucb_bp", "lot_rejected",
    }
    assert required_keys.issubset(out_adv.keys())
    assert out_adv["recommended_exit_mode"] == "taker_immediate"
    assert out_adv["exit_maker_fill_prob"] == 0.0
    assert out_adv["total_roundtrip_cost_bp"] == pytest.approx(
        out_adv["entry_cost_bp"] + out_adv["exit_expected_cost_bp"] + FEE_BP
    )
    assert out_adv["total_roundtrip_cost_ucb_bp"] == pytest.approx(
        out_adv["entry_cost_bp"] + out_adv["exit_cost_ucb_bp"] + FEE_BP
    )
    assert_zero_security_codes(cal.to_dict())


def test_11_r6_two_sided_mirror_symmetry() -> None:
    mid0 = 20.0
    hs = 0.02
    d_T = 0.05
    d_T3 = 0.03

    rec_buy = replay_maker_exit_window(
        date="2024-03-04", market="XSHG", board="main", pool_slice="CSI300", slot_idx=1, horizon="5m",
        entry_side="buy", q_own_shares=300, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS,
        pre_place_snapshot=_snap(BASE_T_PLACE - SECOND_NS, mid0 - hs, mid0 + hs, 500, 500),
        horizon_T_snapshot=_snap(BASE_T_EXIT, mid0 - d_T - hs, mid0 - d_T + hs, 2000, 2000),
        timeout_sweep_snapshot=_snap(BASE_T_EXIT + 3 * SECOND_NS, mid0 - d_T - d_T3 - hs, mid0 - d_T - d_T3 + hs, 2000, 2000),
        events=[L2TickEvent(BASE_T_PLACE + SECOND_NS, BASE_T_PLACE + SECOND_NS, "trade", 1, 1, mid0 + hs, 600, "B", bid_id=200, ask_id=100)],
        cond_state=_default_cs(pred_drift_bp=-10.0),
    )
    # 镜像卖先腿：价格变动完全取反
    rec_sell = replay_maker_exit_window(
        date="2024-03-04", market="XSHG", board="main", pool_slice="CSI300", slot_idx=1, horizon="5m",
        entry_side="sell", q_own_shares=300, t_place_ns=BASE_T_PLACE, t_exit_ns=BASE_T_EXIT,
        send_lat_ns=DEFAULT_SEND_LAT_NS,
        pre_place_snapshot=_snap(BASE_T_PLACE - SECOND_NS, mid0 - hs, mid0 + hs, 500, 500),
        horizon_T_snapshot=_snap(BASE_T_EXIT, mid0 + d_T - hs, mid0 + d_T + hs, 2000, 2000),
        timeout_sweep_snapshot=_snap(BASE_T_EXIT + 3 * SECOND_NS, mid0 + d_T + d_T3 - hs, mid0 + d_T + d_T3 + hs, 2000, 2000),
        events=[L2TickEvent(BASE_T_PLACE + SECOND_NS, BASE_T_PLACE + SECOND_NS, "trade", 1, 1, mid0 - hs, 600, "S", bid_id=100, ask_id=200)],
        cond_state=_default_cs(pred_drift_bp=10.0),
    )
    assert rec_buy.fill_fraction == pytest.approx(rec_sell.fill_fraction)
    # 因分母分别为 m_T_buy 与 m_T_sell（对称幅度 0.05/20.0），绝对人民币损耗完全相等
    pnl_buy_rmb = (rec_buy.m_T - rec_buy.realized_exit_px) * 300
    pnl_sell_rmb = (rec_sell.realized_exit_px - rec_sell.m_T) * 300
    assert pnl_buy_rmb == pytest.approx(pnl_sell_rmb, rel=1e-9)


def test_12_warmup_date_firewall_blocks_oof() -> None:
    norm, sha = validate_warmup_calibration_dates(["2024-06-28", "2024-01-02"])
    assert norm == ["2024-01-02", "2024-06-28"] and len(sha) == 64

    with pytest.raises(CatalogBoundaryError):
        validate_warmup_calibration_dates(["2024-06-28", "2024-07-01"])

    bad_doc = {
        "schema": "t0fp.wave3.conditional_exit_calibration.v1",
        "source_mode": "bad",
        "max_calibration_date": "2024-07-01",
        "warmup_dates_count": 1,
        "warmup_dates_sha256": "0" * 64,
        "oof_label_days_touched": 0,
        "drift_bin_edges": [-5.0, 5.0],
        "ci_z": 1.644854,
        "min_bin_obs": 1,
        "cells_by_key": {},
        "fallback_by_side_bin": {},
        "global_by_bin": {},
        "r7_falsification_audit": {},
    }
    with pytest.raises(CatalogBoundaryError):
        ConditionalExitCalibrationTable.from_dict(bad_doc)


def test_13_sweep_book_ladder_fail_closed() -> None:
    assert sweep_book_ladder_shares(((10.0, 500),), 100, is_buy_sweep=True, halted=True) == (True, 0.0)
    assert sweep_book_ladder_shares(((10.0, 50),), 100, is_buy_sweep=True, halted=False) == (True, 0.0)
    # 乱序买盘档位必须 fail-closed
    assert sweep_book_ladder_shares(((10.0, 100), (10.1, 100)), 150, is_buy_sweep=False, halted=False) == (True, 0.0)
    locked, vwap = sweep_book_ladder_shares(((10.0, 100), (10.02, 200)), 200, is_buy_sweep=True, halted=False)
    assert locked is False and vwap == pytest.approx((100 * 10.0 + 100 * 10.02) / 200.0)


def test_14_cli_subcommands_end_to_end(tmp_path: Path) -> None:
    env_python = sys.executable

    def _run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [env_python, str(CLI_SCRIPT), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    out_val = tmp_path / "val.json"
    r_val = _run("validate-contracts", "--book-json", str(BOOK_JSON), "--out-json", str(out_val))
    assert r_val.returncode == 0, r_val.stderr
    assert_zero_security_codes(json.loads(out_val.read_text(encoding="utf-8")))

    out_syn = tmp_path / "syn.json"
    r_syn = _run("calibrate-synthetic", "--book-json", str(BOOK_JSON), "--out-json", str(out_syn))
    assert r_syn.returncode == 0, r_syn.stderr
    syn_doc = json.loads(out_syn.read_text(encoding="utf-8"))
    assert syn_doc["max_calibration_date"] <= WARMUP_CUTOFF_DATE
    assert syn_doc["oof_label_days_touched"] == 0
    assert_zero_security_codes(syn_doc)

    out_plan = tmp_path / "plan.json"
    r_plan = _run(
        "calibrate-warmup-doris", "--book-json", str(BOOK_JSON),
        "--dates", "2024-01-02,2024-06-28", "--tau-seconds", "60",
        "--dry-run-plan", "--out-json", str(out_plan),
    )
    assert r_plan.returncode == 0, r_plan.stderr
    plan_doc = json.loads(out_plan.read_text(encoding="utf-8"))
    assert plan_doc["database_queries"] == 0
    assert plan_doc["oof_label_days_touched"] == 0
    assert_zero_security_codes(plan_doc)

    # CLI 层同样硬拒 > 2024-06-28 越界日期
    r_bad = _run(
        "calibrate-warmup-doris", "--book-json", str(BOOK_JSON),
        "--dates", "2024-07-01", "--dry-run-plan", "--out-json", str(tmp_path / "bad.json"),
    )
    assert r_bad.returncode != 0
