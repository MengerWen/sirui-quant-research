"""波次 3 轨 D（1 亿元 T+1 动态现金接力与 7 底仓 × 双现金制度账簿）严苛物理守恒与极端反例单元测试。"""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from algobench.ml.baseline_fill_rules import CLOSE_PM, MINUTE, SECOND
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, SignalEvent
from research.t0_eval_fixture.execution import _offset
from research.t0_relay_ledger import (
    BookSliceImpactModel,
    CandidateSignal,
    CashDeficitError,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
    DEFAULT_SEND_LAG_NS,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FillEvent,
    FuturesOverlayPosition,
    INITIAL_EQUITY_RMB,
    MANDATORY_PORTFOLIO_SLICES,
    PRICE_BUCKETS,
    RelayCausalityError,
    STRESS_ACK_LAG_NS,
    T1InventoryViolationError,
    TRACK_C_SIGNAL_STREAM_V1_1_COLS,
    build_portfolio_template,
    compute_limit_prices,
    compute_price_cage_limit,
    estimate_ack_lag_ns_from_histogram,
    generate_synthetic_multiday_universe_and_signals,
    load_track_c_signal_stream_sealed,
    map_constituent_to_book_group,
    resolve_f5_from_eval_kernel_event,
    resolve_f5_from_lookup_table,
    run_fair_portfolio_race,
    select_causal_custom_vol_depth_basket,
    size_sliced_t0_order,
    validate_track_c_signal_table,
)
from research.t0_wave1_xshg.features_and_models import build_f5_forward_checkpoint_tables
import run_t0_relay_ledger as track_d_cli

RUNTIME_ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222")
CONTRACTS_PATH = RUNTIME_ROOT / "wave3_specs" / "wave3_four_track_contracts.json"
BOOK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"
EVENTS_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "events.json"
CLOCK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "clock.json"


def _basic_three_stock_ledger(
    *,
    free_cash: float = 50_000.0,
    shares_each: int = 10_000,
    px: float = 10.0,
    board: str = "60",
    ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
) -> DynamicT1RelayLedger:
    codes = ("600001", "600002", "600003")
    ld, lu = compute_limit_prices(px, board)
    marks = {c: px for c in codes}
    shares = {c: shares_each for c in codes}
    spot_mv = sum(q * px for q in shares.values())
    return DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=spot_mv + free_cash,
        initial_free_cash_rmb=free_cash,
        initial_settled_shares=shares,
        initial_marks=marks,
        limit_up_prices={c: lu for c in codes},
        limit_down_prices={c: ld for c in codes},
        ack_lag_ns=ack_lag_ns,
        send_lag_ns=DEFAULT_SEND_LAG_NS,
    )


def test_01_frozen_files_sha256_and_ast_zero_raw_parquet() -> None:
    res = track_d_cli.verify_track_d_contracts(
        contracts_json=CONTRACTS_PATH,
        book_json=BOOK_JSON_PATH,
        events_json=EVENTS_JSON_PATH,
        clock_json=CLOCK_JSON_PATH,
    )
    assert res["status"] == "ok"
    assert res["frozen_sha256_all_match"] is True
    assert res["ast_raw_parquet_violations"] == 0
    assert res["book_group_count"] == 20
    assert res["oof_days_touched"] == 0
    assert res["database_queries"] == 0
    assert file_sha256(REPO_ROOT / "research/t0_eval_fixture/eval_kernel.py") == track_d_cli.EXPECTED_EVAL_KERNEL_SHA256
    assert file_sha256(REPO_ROOT / "research/t0_eval_fixture/dev_catalog.py") == track_d_cli.EXPECTED_DEV_CATALOG_SHA256
    assert file_sha256(REPO_ROOT / "research/t0_eval_fixture/wave_spec_schema.py") == track_d_cli.EXPECTED_WAVE_SPEC_SCHEMA_SHA256
    assert file_sha256(BOOK_JSON_PATH) == track_d_cli.EXPECTED_BOOK_JSON_SHA256

    # 负控：确保 AST 扫描器确实捕获裸读
    bad_hits = scan_source_for_raw_parquet_violations("import pyarrow.parquet as pq\nx = pq.read_table('a.parquet')\n")
    assert len(bad_hits) >= 1
    assert scan_ast_raw_parquet_violations(REPO_ROOT / "research/t0_relay_ledger") == []


def test_02_ack_lag_histogram_estimation_and_zero_rejection() -> None:
    # 1) 真实 events.json 退化为 0（仅含 XSHG），必须触发保底 >= 50ms 绝不返回 0
    events_doc = json.loads(EVENTS_JSON_PATH.read_text(encoding="utf-8"))
    clock_doc = json.loads(CLOCK_JSON_PATH.read_text(encoding="utf-8"))
    real_all = estimate_ack_lag_ns_from_histogram(events_doc, clock_doc=clock_doc)
    assert real_all["degenerate_zero_clock"] is True
    assert real_all["effective_ack_lag_ns"] == DEFAULT_ACK_LAG_NS
    assert real_all["effective_ack_lag_ns"] > 0
    assert real_all["clock_quantile_ns"] == 2_000_000_000  # XSHE/全市场 clock.json 真实 p95 上界

    real_clock_fb = estimate_ack_lag_ns_from_histogram(events_doc, clock_doc=clock_doc, use_clock_fallback=True)
    assert real_clock_fb["source"] == "clock_histogram_fallback"
    assert real_clock_fb["effective_ack_lag_ns"] == 2_000_000_000

    # 2) 合成非退化直方图验证加权频数 p95（区别于直接对桶上界求 np.percentile！）
    uppers = [0, 1_000_000, 10_000_000, 100_000_000, 500_000_000, 10_000_000_000]
    synth_events = {
        "latency_upper_ns": uppers,
        "groups": {
            "XSHE.main.csi300": {
                "columns": [f"trade.latency.{i}" for i in range(len(uppers))],
                "values": [[0, 10, 80, 7, 3, 0]],  # 累计 90%@10ms, 97%@100ms, 100%@500ms -> p95=100ms
            }
        },
    }
    synth_res = estimate_ack_lag_ns_from_histogram(synth_events, quantile=0.95)
    assert synth_res["degenerate_zero_clock"] is False
    assert synth_res["raw_events_quantile_ns"] == 100_000_000
    assert synth_res["effective_ack_lag_ns"] == 100_000_000
    assert synth_res["effective_ack_lag_ns"] != int(np.percentile(uppers, 95))

    # 3) ack_lag_ns <= 0 必须硬拒
    with pytest.raises(RelayCausalityError):
        estimate_ack_lag_ns_from_histogram(synth_events, min_ack_lag_ns=0)
    with pytest.raises(RelayCausalityError):
        _basic_three_stock_ledger(ack_lag_ns=0)
    with pytest.raises(RelayCausalityError):
        FillEvent("o1", "buy_first_exit", "600001", "sell", 10, 20, 20, 100, 10.0, 0.59)


def test_03_opus_section3_sell_first_buyback_reserve_and_f5_bankruptcy_prevention() -> None:
    """Opus 第三节核心反例：卖先 A 回款锁定进 reserved_buyback，B 遇 F5 跌停锁死时 A 涨停买回仍 100% 不违约；
    并在孪生分支验证盈利买回余量仅于 t_ack_ns 后才释放给 C。
    """
    ledger = _basic_three_stock_ledger(free_cash=50_000.0, shares_each=10_000, px=10.0)
    d = "2024-06-03"
    t0 = _offset(d) + (9 * 60 + 35) * MINUTE

    # Step 1: 卖先卖出 A (600001) 5,000 股 @ 10.00（涨停 11.00）
    ok, reason = ledger.submit_sell_first_entry(
        order_id="oA_in",
        leg_id="legA",
        code="600001",
        qty=5_000,
        order_limit_px=10.00,
        t_decision_ns=t0,
        t_order_send_ns=t0 + 1_000_000,
    )
    assert ok and reason == "ok"
    fee_a_in = 5_000 * 10.00 * DEFAULT_SELL_FEE_RATE
    t_fill_a = t0 + 10_000_000
    t_ack_a = t_fill_a + DEFAULT_ACK_LAG_NS
    ledger.on_sell_first_entry_fill(
        FillEvent("oA_in", "sell_first_entry", "600001", "sell", t0 + 1_000_000, t_fill_a, t_ack_a, 5_000, 10.00, fee_a_in)
    )
    ledger.on_sell_first_entry_ack("oA_in", t_ack_a)

    expected_reserve = 5_000 * 11.00 * (1.0 + DEFAULT_BUY_FEE_RATE)
    assert abs(ledger.reserved_buyback_cash_rmb - expected_reserve) < 1e-6
    expected_topup = expected_reserve - (5_000 * 10.00 - fee_a_in)
    assert abs(ledger.free_cash_rmb - (50_000.0 - expected_topup)) < 1e-6

    # 企图挪用 A 的卖先回款买入 B 6,000 股 (~60,005 RMB) -> 必须被拒绝！
    ok_steal, reason_steal = ledger.submit_buy_first_entry(
        order_id="oB_steal",
        leg_id="legB_steal",
        code="600002",
        qty=6_000,
        order_limit_px=10.00,
        t_decision_ns=t_ack_a,
        t_order_send_ns=t_ack_a + 1_000_000,
    )
    assert not ok_steal and reason_steal == "insufficient_free_cash"

    # Step 2: 买先 B (600002) 4,000 股耗尽大部分自由现金，并遇 F5 跌停锁死跨夜
    t_b = t_ack_a + SECOND
    ok_b, _ = ledger.submit_buy_first_entry(
        order_id="oB_in",
        leg_id="legB",
        code="600002",
        qty=4_000,
        order_limit_px=10.00,
        t_decision_ns=t_b,
        t_order_send_ns=t_b + 1_000_000,
    )
    assert ok_b
    fee_b_in = 4_000 * 10.00 * DEFAULT_BUY_FEE_RATE
    ledger.on_buy_first_entry_fill(
        FillEvent("oB_in", "buy_first_entry", "600002", "buy", t_b + 1_000_000, t_b + 10_000_000, t_b + 10_000_000 + DEFAULT_ACK_LAG_NS, 4_000, 10.00, fee_b_in)
    )
    ledger.on_buy_first_entry_ack("oB_in", t_b + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert ledger.free_cash_rmb < 5_000.0  # 自由现金不足 5,000 RMB！

    t_bx = t_b + MINUTE
    ledger.submit_buy_first_exit(order_id="oB_out", leg_id="legB", t_order_send_ns=t_bx)
    ledger.on_buy_first_exit_fill(
        FillEvent(
            "oB_out", "buy_first_exit", "600002", "sell", t_bx, t_bx + 10_000_000, t_bx + 10_000_000 + DEFAULT_ACK_LAG_NS,
            0, 0.0, 0.0, True, "2024-06-04", (9 * 60 + 35) * MINUTE, 9.00
        )
    )
    ledger.on_buy_first_exit_ack("oB_out", t_bx + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert ledger.f5_locked_events == 1

    # Step 3: A 飙至涨停 11.00 RMB！仍 100% 用准备金买回不违约
    t_ax = t_bx + MINUTE
    ledger.mark_stock_price("600001", 11.00, t_ax)
    ledger.submit_sell_first_exit(order_id="oA_out", leg_id="legA", t_order_send_ns=t_ax)
    fee_a_out = 5_000 * 11.00 * DEFAULT_BUY_FEE_RATE
    ledger.on_sell_first_exit_fill(
        FillEvent("oA_out", "sell_first_exit", "600001", "buy", t_ax, t_ax + 10_000_000, t_ax + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 11.00, fee_a_out)
    )
    released = ledger.on_sell_first_exit_ack("oA_out", t_ax + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert abs(released) < 1e-6
    assert abs(ledger.reserved_buyback_cash_rmb) < 1e-6
    assert ledger.free_cash_rmb >= 0.0
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB

    # 孪生分支：卖先 A 在 9.50 盈利买回 -> 余量在 fill..ack 间锁定，ack 后释放给 C
    l2 = _basic_three_stock_ledger(free_cash=10_000.0, shares_each=10_000, px=10.0)
    l2.submit_sell_first_entry(
        order_id="s1", leg_id="lg1", code="600001", qty=5_000, order_limit_px=10.00,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
    )
    l2.on_sell_first_entry_fill(
        FillEvent("s1", "sell_first_entry", "600001", "sell", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.00, fee_a_in)
    )
    l2.on_sell_first_entry_ack("s1", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    t_sx = t0 + MINUTE
    l2.submit_sell_first_exit(order_id="s1x", leg_id="lg1", t_order_send_ns=t_sx)
    fee_s1x = 5_000 * 9.50 * DEFAULT_BUY_FEE_RATE
    t_sf = t_sx + 10_000_000
    t_sa = t_sf + DEFAULT_ACK_LAG_NS
    l2.on_sell_first_exit_fill(
        FillEvent("s1x", "sell_first_exit", "600001", "buy", t_sx, t_sf, t_sa, 5_000, 9.50, fee_s1x)
    )
    # 在 ack 前尝试用买回余量买 C (1,000 股 ~10,000 RMB) -> free_cash 仅剩 ~4,965 RMB -> 被拒！
    ok_early, _ = l2.submit_buy_first_entry(
        order_id="c_early", leg_id="lgC0", code="600003", qty=1_000, order_limit_px=10.00,
        t_decision_ns=t_sf + 1_000_000, t_order_send_ns=t_sf + 2_000_000,
    )
    assert not ok_early
    surplus = l2.on_sell_first_exit_ack("s1x", t_sa)
    assert surplus > 7_000.0
    ok_after, _ = l2.submit_buy_first_entry(
        order_id="c_after", leg_id="lgC1", code="600003", qty=1_000, order_limit_px=10.00,
        t_decision_ns=t_sa, t_order_send_ns=t_sa + 1_000_000,
    )
    assert ok_after
    assert l2.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB


def test_04_buy_first_exit_proceeds_ack_lag_cross_stock_relay_and_priority() -> None:
    """买先 A 平仓回款在 t_fill..t_ack 间抢买 B1 被拒，于 t >= t_ack 接力成功且高 net_edge 优先抢占。"""
    ledger = _basic_three_stock_ledger(free_cash=50_000.0, shares_each=10_000, px=10.0, ack_lag_ns=STRESS_ACK_LAG_NS)
    d = "2024-06-03"
    t0 = _offset(d) + (9 * 60 + 35) * MINUTE
    # 买入 A 4,500 股 (~45,004 RMB)，自由现金剩 ~4,996 RMB
    ok, _ = ledger.submit_buy_first_entry(
        order_id="a_in", leg_id="legA", code="600001", qty=4_500, order_limit_px=10.00,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
    )
    assert ok
    ledger.on_buy_first_entry_fill(
        FillEvent("a_in", "buy_first_entry", "600001", "buy", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + STRESS_ACK_LAG_NS, 4_500, 10.00, 4_500 * 10.0 * DEFAULT_BUY_FEE_RATE)
    )
    ledger.on_buy_first_entry_ack("a_in", t0 + 10_000_000 + STRESS_ACK_LAG_NS)

    t_ax = t0 + MINUTE
    ledger.submit_buy_first_exit(order_id="a_out", leg_id="legA", t_order_send_ns=t_ax)
    t_fill = t_ax + 10_000_000
    t_ack = t_fill + STRESS_ACK_LAG_NS
    ledger.on_buy_first_exit_fill(
        FillEvent("a_out", "buy_first_exit", "600001", "sell", t_ax, t_fill, t_ack, 4_500, 10.10, 4_500 * 10.10 * DEFAULT_SELL_FEE_RATE)
    )
    # 严禁在 t_ack 前提前到账
    with pytest.raises(RelayCausalityError):
        ledger.on_buy_first_exit_ack("a_out", t_ack - 1)
    # 在 ack_lag 期间抢买 B1 (3,000 股 ~30,000 RMB) 必被拒
    ok_b1, r_b1 = ledger.submit_buy_first_entry(
        order_id="b1", leg_id="legB1", code="600002", qty=3_000, order_limit_px=10.00,
        t_decision_ns=t_fill + 100_000_000, t_order_send_ns=t_fill + 101_000_000,
    )
    assert not ok_b1 and r_b1 == "insufficient_free_cash"

    # t_ack 后放款
    cash_rel = ledger.on_buy_first_exit_ack("a_out", t_ack)
    assert cash_rel > 45_000.0
    ok_b2, _ = ledger.submit_buy_first_entry(
        order_id="b2", leg_id="legB2", code="600002", qty=3_000, order_limit_px=10.00,
        t_decision_ns=t_ack, t_order_send_ns=t_ack + 1_000_000,
    )
    assert ok_b2
    assert ledger.relay_funded_buys_count == 0  # fill 发生后才记数
    ledger.on_buy_first_entry_fill(
        FillEvent("b2", "buy_first_entry", "600002", "buy", t_ack + 1_000_000, t_ack + 10_000_000, t_ack + 10_000_000 + STRESS_ACK_LAG_NS, 3_000, 10.00, 3_000 * 10.0 * DEFAULT_BUY_FEE_RATE)
    )
    assert ledger.relay_funded_buys_count == 1
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB

    # 验证 run_signal_stream 同刻多买单按 net_edge_lcb_bp 降序抢占有限自由现金
    l_prio = _basic_three_stock_ledger(free_cash=35_000.0, shares_each=10_000, px=10.0)
    dec_ns = (10 * 60) * MINUTE
    s_low = CandidateSignal(
        date="2024-06-03", decision_at_ns=dec_ns, info_available_at_ns=dec_ns - SECOND,
        exit_at_ns=dec_ns + 5 * MINUTE, horizon_tag="5m", code="600001", market="XSHG", board="60",
        pool_slice="CSI300", regime_source="grid18", side="buy", resid_edge_bp=18.0, resid_edge_lcb_bp=14.0,
        beta_h=1.0, beta_20d_mkt=1.0, mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=14.0, exec_mode="taker_immediate", cost_est_bp=4.0, cost_ucb_bp=5.0,
        net_edge_lcb_bp=9.0, prior_20d_3m_turnover_med_rmb=1_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        suggested_order_rmb=30_000.0, ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.05,
        order_limit_px=10.0,
    )
    s_high = CandidateSignal(
        date="2024-06-03", decision_at_ns=dec_ns, info_available_at_ns=dec_ns - SECOND,
        exit_at_ns=dec_ns + 5 * MINUTE, horizon_tag="5m", code="600002", market="XSHG", board="60",
        pool_slice="CSI300", regime_source="grid18", side="buy", resid_edge_bp=35.0, resid_edge_lcb_bp=30.0,
        beta_h=1.0, beta_20d_mkt=1.0, mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0,
        gross_edge_lcb_bp=30.0, exec_mode="taker_immediate", cost_est_bp=4.0, cost_ucb_bp=5.0,
        net_edge_lcb_bp=25.0, prior_20d_3m_turnover_med_rmb=1_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        suggested_order_rmb=30_000.0, ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.10,
        order_limit_px=10.0,
    )
    res_p = l_prio.run_signal_stream(
        trading_dates=["2024-06-03"],
        signals=[s_low, s_high],
        target_ticket_rmb=30_000.0,
        min_notional_mode="sliced_20k_30k",
    )
    # 自由现金 35,000 仅够买 1 笔 30,000 元，应先成交高净边际 600002 (+0.10/股 -> +300 元毛利)
    assert res_p["summary"]["filled_entries"] == 1
    assert res_p["summary"]["total_t0_excess_pnl_rmb"] > 200.0
    assert res_p["summary"]["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_05_futures_adverse_limit_down_variation_margin_and_margin_call_conservation() -> None:
    """期指 -10% 跌停变动保证金缓冲吸收、次日续跌 -8% 从自由现金追保、反抽 +12% 重锚，全程八项守恒。"""
    fut_units = 20_000_000.0 / 5000.0
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=15_000_000.0,
        initial_settled_shares={"600001": 8_000_000},
        initial_marks={"600001": 10.0},
        limit_up_prices={"600001": 11.0},
        limit_down_prices={"600001": 9.0},
        initial_futures_positions=(FuturesOverlayPosition("IC", fut_units, 5000.0, margin_rate=0.15),),
        futures_initial_margin_rmb=3_000_000.0,
        futures_variation_cash_rmb=2_000_000.0,
    )
    # Day 1: -10% 跌停 -> 亏损 2,000,000 RMB，IM 释放 300,000 RMB -> var_cash = 300,000 RMB（缓冲完全吸收，0 追保）
    r1 = ledger.mark_futures_and_settle_variation({"IC": 4500.0}, _offset("2024-06-03") + CLOSE_PM)
    assert abs(r1["delta_mtm_rmb"] - (-2_000_000.0)) < 1e-6
    assert abs(r1["im_delta_rmb"] - (-300_000.0)) < 1e-6
    assert r1["margin_call_rmb"] == 0.0
    assert abs(ledger.futures_variation_cash_rmb - 300_000.0) < 1e-6

    # Day 2: 续跌 -8% (4500 -> 4140) -> 亏 1,440,000，IM 释放 216,000 -> 需从 free_cash 追保 924,000 RMB
    r2 = ledger.mark_futures_and_settle_variation({"IC": 4140.0}, _offset("2024-06-04") + CLOSE_PM)
    assert abs(r2["margin_call_rmb"] - 924_000.0) < 1e-6
    assert abs(ledger.futures_variation_cash_rmb) < 1e-6
    assert abs(ledger.free_cash_rmb - (15_000_000.0 - 924_000.0)) < 1e-6
    assert ledger.margin_call_events == 1

    # Day 3: 反抽 +12% -> var_cash 回正，IM 重锚上升
    r3 = ledger.mark_futures_and_settle_variation({"IC": 4636.8}, _offset("2024-06-05") + CLOSE_PM)
    assert r3["delta_mtm_rmb"] > 1_900_000.0
    assert ledger.futures_variation_cash_rmb > 1_600_000.0
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB


def test_06_t1_inventory_cap_csi2000_small_cap_real_sellable_limit_and_intraday_lock() -> None:
    """中证 2000 分散 2,000 只小票底仓（~4.75 万/股真实 t0_settled_shares），废除 20,000 股硬编码并严守 T+1。"""
    n = 2_000
    weights = {f"00{i+1:04d}": 1.0 / n for i in range(n)}
    prices = {f"00{i+1:04d}": 10.0 + float(i % 40) for i in range(n)}  # 10..49 元
    meta = {c: {"market": "XSHE", "board": "00", "native_pool": "csi2000"} for c in weights}
    tpl = build_portfolio_template(
        slice_name="CSI2000",
        cash_regime="PURE_SPOT_95_5",
        as_of_date="2024-06-03",
        weights=weights,
        prev_close_prices=prices,
        constituent_meta=meta,
    )
    assert 45_000.0 <= tpl.avg_stock_notional_rmb <= 48_500.0
    assert tpl.max_stock_shares < 5_000  # 远低于旧硬编码 20,000 股！
    assert abs(tpl.actual_spot_mv_rmb - tpl.target_spot_rmb) < 2_000.0
    ledger = tpl.make_ledger()

    target_c = "000001"  # ~4,700 股可卖
    real_cap = ledger.t0_settled_shares[target_c]
    assert real_cap < 20_000
    # 尝试按旧硬编码 20,000 股卖先 -> 必被 T+1 拦截
    ok_over, reason_over = ledger.submit_sell_first_entry(
        order_id="over", leg_id="lo", code=target_c, qty=20_000, order_limit_px=9.80,
        t_decision_ns=_offset("2024-06-03") + (9 * 60 + 35) * MINUTE,
        t_order_send_ns=_offset("2024-06-03") + (9 * 60 + 35) * MINUTE + 1_000_000,
    )
    assert not ok_over and reason_over == "insufficient_t1_sellable_shares"

    # 日内卖出 real_cap 后买入等量股，收盘前锁定不可再卖；次日结转后才可再卖
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE
    ok_s, _ = ledger.submit_sell_first_entry(
        order_id="s_all", leg_id="ls", code=target_c, qty=real_cap, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
    )
    assert ok_s
    ledger.on_sell_first_entry_fill(
        FillEvent("s_all", "sell_first_entry", target_c, "sell", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, real_cap, 10.0, real_cap * 10.0 * DEFAULT_SELL_FEE_RATE)
    )
    ledger.on_sell_first_entry_ack("s_all", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)

    t1 = t0 + MINUTE
    ledger.submit_sell_first_exit(order_id="s_back", leg_id="ls", t_order_send_ns=t1)
    ledger.on_sell_first_exit_fill(
        FillEvent("s_back", "sell_first_exit", target_c, "buy", t1, t1 + 10_000_000, t1 + 10_000_000 + DEFAULT_ACK_LAG_NS, real_cap, 9.90, real_cap * 9.90 * DEFAULT_BUY_FEE_RATE)
    )
    ledger.on_sell_first_exit_ack("s_back", t1 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert ledger.intraday_bought_shares[target_c] == real_cap
    assert ledger.uncommitted_sellable_shares(target_c) == 0

    # 当日再卖必被拒
    ok_again, _ = ledger.submit_sell_first_entry(
        order_id="s_again", leg_id="la", code=target_c, qty=100, order_limit_px=9.90,
        t_decision_ns=t1 + MINUTE, t_order_send_ns=t1 + MINUTE + 1_000_000,
    )
    assert not ok_again

    # 次日 T+1 结转解锁
    ledger.end_of_day_rollover("2024-06-04")
    assert ledger.uncommitted_sellable_shares(target_c) == real_cap
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB


def test_07_p6_sliced_sizing_l2_depth_cap_min_notional_and_book_20groups() -> None:
    """P6 0.25*L2深度上限、50-100元整手断崖在 10k 下限下消除 vs 20k 复现、科创 688 规则及 book.json 20 组插值。"""
    # 1) 0.25 * pre_opp_l2_depth_rmb 上限生效
    r_cap = size_sliced_t0_order(
        board="60", side="buy", ref_price=20.0, target_ticket_rmb=100_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=100_000.0,
        inv_cap_rmb=200_000.0, min_notional_mode="auto",
    )
    assert r_cap.binding_cap == "opp_l2_depth_25pct"
    assert abs(r_cap.raw_budget_rmb - 25_000.0) < 1e-6
    assert r_cap.shares == 1_200  # floor(25000/20/100)*100 = 1200

    # 2) 50-100 元区间 [20k, 28.5k) 整手断崖对比：price=95, budget=25,000 -> floor=200股=19,000元
    r_legacy = size_sliced_t0_order(
        board="00", side="buy", ref_price=95.0, target_ticket_rmb=25_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inv_cap_rmb=200_000.0, min_notional_mode="legacy_100k_parity",
    )
    assert r_legacy.shares == 0 and r_legacy.lot_rejected is True
    assert r_legacy.price_bucket == "50-100"

    r_sliced = size_sliced_t0_order(
        board="00", side="buy", ref_price=95.0, target_ticket_rmb=25_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inv_cap_rmb=200_000.0, min_notional_mode="sliced_20k_30k",
    )
    assert r_sliced.shares == 200 and r_sliced.lot_rejected is False
    assert r_sliced.planned_notional_rmb == 19_000.0

    # 3) 科创 688：200 股起 + 1 股递增；卖侧 <200 股一次性全清解锁
    r_star_ok = size_sliced_t0_order(
        board="688", side="buy", ref_price=100.0, target_ticket_rmb=23_500.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inv_cap_rmb=200_000.0, min_notional_mode="sliced_20k_30k",
    )
    assert r_star_ok.shares == 235
    r_star_odd = size_sliced_t0_order(
        board="688", side="sell", ref_price=100.0, target_ticket_rmb=30_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inv_cap_rmb=20_000.0, sellable_shares=150, min_notional_mode="sliced_20k_30k",
    )
    assert r_star_odd.shares == 150 and not r_star_odd.lot_rejected

    # 4) 真实 Stage0 book.json 20 组映射与 sub-50k 单调插值 + 1-tick 地板
    book_doc = json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))
    bm = BookSliceImpactModel(book_doc)
    assert len(bm.groups_available) == 20
    assert map_constituent_to_book_group("XSHE", "300", "csi1000", slice_name="CSI1800") == "XSHE.chinext.csi1000"
    assert map_constituent_to_book_group("XSHG", "60", "other", slice_name="NON_INDEX_LIQUID") == "XSHG.main.other"
    c20 = bm.lookup_impact_bp(market="XSHE", board="300", native_pool="csi1000", clock_ns=(10 * 60) * MINUTE, side="buy", order_rmb=20_000.0, ref_price=20.0)
    c30 = bm.lookup_impact_bp(market="XSHE", board="300", native_pool="csi1000", clock_ns=(10 * 60) * MINUTE, side="buy", order_rmb=30_000.0, ref_price=20.0)
    c50 = bm.lookup_impact_bp(market="XSHE", board="300", native_pool="csi1000", clock_ns=(10 * 60) * MINUTE, side="buy", order_rmb=50_000.0, ref_price=20.0)
    assert 0.0 < c20 <= c30 <= c50
    # 低价股 1-tick 地板: 2.0 元 -> 0.5 * 0.01 / 2.0 * 1e4 = 25 bp
    c_low = bm.lookup_impact_bp(market="XSHG", board="60", native_pool="csi300", clock_ns=(10 * 60) * MINUTE, side="buy", order_rmb=10_000.0, ref_price=2.0)
    assert c_low >= 25.0 - 1e-9


def test_08_f5_cross_night_settlement_adapters_and_sell_first_limit_up_topup() -> None:
    """对齐冻结 _resolve_f5_return_and_release 与 lookup_f5_settlement，并验证卖先跨夜 F5 涨停追补。"""
    # 1) eval_kernel 适配器
    ev = SignalEvent(
        date="2024-07-01", code="600001", side="buy", score=1.0,
        max_feature_available_at_ns=(9 * 60 + 34) * MINUTE,
        decision_at_ns=(9 * 60 + 35) * MINUTE,
        exec_window_start_ns=(9 * 60 + 35) * MINUTE + SECOND,
        exec_window_end_ns=(9 * 60 + 36) * MINUTE,
        exit_decision_at_ns=(14 * 60 + 50) * MINUTE,
        pre_bid1=10.0, pre_ask1=10.01, prior_20d_3m_turnover_median_rmb=1_000_000.0,
        f5_exit_price=9.0, f5_exit_date="2024-07-02", f5_exit_clock_ns=(9 * 60 + 35) * MINUTE,
    )
    sd, sclk, spx = resolve_f5_from_eval_kernel_event(ev, entry_price=10.0)
    assert sd == "2024-07-02" and sclk == (9 * 60 + 35) * MINUTE and abs(spx - 9.0) < 1e-6

    # 2) features_and_models.lookup_f5_settlement 适配器
    dates = ["2024-06-03", "2024-06-04"]
    ckpts = np.array([(9 * 60 + 35) * MINUTE, (14 * 60 + 50) * MINUTE], dtype=np.int64)
    bid1 = np.array([[[10.0], [0.0]], [[9.2], [9.3]]], dtype=np.float64)
    ask1 = np.array([[[10.01], [0.0]], [[9.21], [9.31]]], dtype=np.float64)
    halted = np.zeros((2, 1), dtype=bool)
    cum_adj = np.ones((2, 1), dtype=np.float64)
    term_mark = np.array([[10.0], [9.3]], dtype=np.float64)
    f5_tbl = build_f5_forward_checkpoint_tables(
        days=dates,
        ckpt_times_ns=ckpts,
        ckpt_bid1=bid1,
        ckpt_ask1=ask1,
        ckpt_halted=halted,
        cum_adj=cum_adj,
        terminal_mark_unadj=term_mark,
    )
    sd2, sclk2, spx2 = resolve_f5_from_lookup_table(
        f5_tbl, side="buy", day_idx=0, t_exit_ns=(14 * 60 + 50) * MINUTE,
        code_id=0, ckpt_times_ns=ckpts, cum_adj=cum_adj,
        terminal_mark_unadj=term_mark,
        trading_dates=dates,
    )
    assert sd2 == "2024-06-04" and sclk2 == (9 * 60 + 35) * MINUTE and abs(spx2 - 9.2) < 1e-6

    # 3) 卖先跨夜 F5 涨停后次日涨停价上移，rollover 自动追补 reserved_buyback_cash_rmb
    ledger = _basic_three_stock_ledger(free_cash=50_000.0, shares_each=10_000, px=10.0)
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE
    ledger.submit_sell_first_entry(
        order_id="se1", leg_id="ls1", code="600001", qty=5_000, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000,
    )
    ledger.on_sell_first_entry_fill(
        FillEvent("se1", "sell_first_entry", "600001", "sell", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.0, 5_000 * 10.0 * DEFAULT_SELL_FEE_RATE)
    )
    ledger.on_sell_first_entry_ack("se1", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    tx = t0 + MINUTE
    ledger.submit_sell_first_exit(order_id="sx1", leg_id="ls1", t_order_send_ns=tx)
    ledger.on_sell_first_exit_fill(
        FillEvent("sx1", "sell_first_exit", "600001", "buy", tx, tx + 10_000_000, tx + 10_000_000 + DEFAULT_ACK_LAG_NS, 0, 0.0, 0.0, True, "2024-06-04", (9 * 60 + 35) * MINUTE, 11.50)
    )
    ledger.on_sell_first_exit_ack("sx1", tx + 10_000_000 + DEFAULT_ACK_LAG_NS)
    res_before = ledger.reserved_buyback_cash_rmb
    ro = ledger.end_of_day_rollover(
        "2024-06-04",
        next_marks={"600001": 11.0},
        next_limit_ups={"600001": 12.10},
        next_limit_downs={"600001": 9.90},
    )
    assert ro["reserve_topup_rmb"] > 5_000.0
    assert abs(ledger.reserved_buyback_cash_rmb - (5_000 * 12.10 * (1.0 + DEFAULT_BUY_FEE_RATE))) < 1e-6
    assert ledger.reserved_buyback_cash_rmb > res_before
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB


def test_09_custom_vol_depth_basket_strict_causality() -> None:
    base_rows = [
        {"date": "2024-05-30", "code": "600001", "market": "XSHG", "board": "60", "native_pool": "csi300", "rolling_20d_vol_bp": 100.0, "rolling_20d_l2_depth_rmb": 100_000.0, "close": 10.0},
        {"date": "2024-05-30", "code": "000002", "market": "XSHE", "board": "00", "native_pool": "csi1000", "rolling_20d_vol_bp": 220.0, "rolling_20d_l2_depth_rmb": 200_000.0, "close": 20.0},
        {"date": "2024-05-31", "code": "600001", "market": "XSHG", "board": "60", "native_pool": "csi300", "rolling_20d_vol_bp": 110.0, "rolling_20d_l2_depth_rmb": 90_000.0, "close": 10.2},
        {"date": "2024-05-31", "code": "000002", "market": "XSHE", "board": "00", "native_pool": "csi1000", "rolling_20d_vol_bp": 210.0, "rolling_20d_l2_depth_rmb": 210_000.0, "close": 20.5},
    ]
    pick1 = select_causal_custom_vol_depth_basket(base_rows, "2024-06-03", top_k=1)
    assert list(pick1["weights"].keys()) == ["000002"]

    # 严格模式：含 >= as_of_date 行立即抛 CausalLeakageError
    poison_rows = list(base_rows) + [
        {"date": "2024-06-03", "code": "600001", "market": "XSHG", "board": "60", "native_pool": "csi300", "rolling_20d_vol_bp": 99999.0, "rolling_20d_l2_depth_rmb": 99999999.0, "close": 10.0},
    ]
    with pytest.raises(CausalLeakageError):
        select_causal_custom_vol_depth_basket(poison_rows, "2024-06-03", top_k=1, strict_reject_future=True)

    # 过滤模式：篡改 >= T 行后选篮结果逐位不变
    pick2 = select_causal_custom_vol_depth_basket(poison_rows, "2024-06-03", top_k=1, strict_reject_future=False)
    assert pick1 == pick2


def test_10_track_c_v1_1_26col_parquet_compat_and_7x2_plus_100_0_race(tmp_path: Path) -> None:
    book_doc = json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))
    bm = BookSliceImpactModel(book_doc)
    synth = generate_synthetic_multiday_universe_and_signals(n_days=6, book_model=bm, target_ticket_rmb=30_000.0)
    sigs = synth["signals"]
    assert len(sigs) > 50

    # 将合成信号写出为严格 26 列 Parquet，再经 DevSealedCatalog 回读校验兼容性
    rows_dict = {col: [getattr(s, col) for s in sigs] for col in TRACK_C_SIGNAL_STREAM_V1_1_COLS}
    tbl = pa.table(rows_dict)
    assert tuple(tbl.schema.names) == TRACK_C_SIGNAL_STREAM_V1_1_COLS
    assert len(TRACK_C_SIGNAL_STREAM_V1_1_COLS) == 26
    pq_path = tmp_path / "signals_v1_1_2024-05-27.parquet"
    pq.write_table(tbl, pq_path)

    loaded = load_track_c_signal_stream_sealed(pq_path, catalog=DevSealedCatalog(max_date=DEV_MAX_DATE))
    assert len(loaded) == len(sigs)

    # 缺少任意一列必须报错
    with pytest.raises(ValueError, match="必填列"):
        validate_track_c_signal_table(tbl.drop(["suggested_order_rmb"]))

    # 7 大底仓 × 双现金制度 + PURE_SPOT_100_0 诊断对照 = 21 臂同台赛马
    race = run_fair_portfolio_race(
        dates=synth["dates"],
        universe=synth["universe"],
        slice_weights=synth["slice_weights"],
        signals=sigs,
        daily_close_marks=synth["daily_close_marks"],
        daily_limit_ups=synth["daily_limit_ups"],
        daily_limit_downs=synth["daily_limit_downs"],
        daily_futures_marks=synth["daily_futures_marks"],
        slices=MANDATORY_PORTFOLIO_SLICES,
        include_100_0_diagnostic=True,
        ack_lag_ns=DEFAULT_ACK_LAG_NS,
    )
    assert race["total_arms"] == 21
    assert race["oof_days_touched"] == 0
    assert race["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert set(race["paired_regime_comparisons"].keys()) == set(MANDATORY_PORTFOLIO_SLICES)
    for pb in PRICE_BUCKETS:
        assert isinstance(pb, str)
    assert_zero_security_codes(race)


def test_11_random_10000_event_fuzzing_eight_term_conservation() -> None:
    res = track_d_cli.run_random_conservation_fuzz(n_events=10_000, seed=20261223)
    assert res["passed"] is True
    assert res["actual_events"] >= 10_000
    assert res["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res["fsum_audit_max_diff_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res["min_free_cash_rmb"] >= 0.0
    assert res["filled_entries"] > 500
    assert res["filled_exits"] > 100
    assert res["f5_locked_events"] > 0


def test_12_cli_validate_contracts_speed_gate_and_run_race_end_to_end(tmp_path: Path) -> None:
    out_dir = tmp_path / "cli_out"
    rc1 = track_d_cli.main([
        "validate-contracts",
        "--contracts-json", str(CONTRACTS_PATH),
        "--book-json", str(BOOK_JSON_PATH),
        "--events-json", str(EVENTS_JSON_PATH),
        "--clock-json", str(CLOCK_JSON_PATH),
        "--work-dir", str(out_dir),
    ])
    assert rc1 == 0
    rc2 = track_d_cli.main([
        "benchmark-speed-gate",
        "--out-dir", str(out_dir),
        "--book-json", str(BOOK_JSON_PATH),
        "--events-json", str(EVENTS_JSON_PATH),
        "--clock-json", str(CLOCK_JSON_PATH),
        "--fuzz-events", "1000",
        "--race-days", "4",
    ])
    assert rc2 == 0
    rc3 = track_d_cli.main([
        "run-race",
        "--out-dir", str(out_dir),
        "--book-json", str(BOOK_JSON_PATH),
        "--events-json", str(EVENTS_JSON_PATH),
        "--n-synthetic-days", "4",
        "--include-100-0-diagnostic",
    ])
    assert rc3 == 0
    sums_text = (out_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").strip().splitlines()
    assert len(sums_text) >= 3
    for line in sums_text:
        digest, name = line.split("  ", 1)
        p = out_dir / name
        assert file_sha256(p) == digest
        assert_zero_security_codes(json.loads(p.read_text(encoding="utf-8")))
