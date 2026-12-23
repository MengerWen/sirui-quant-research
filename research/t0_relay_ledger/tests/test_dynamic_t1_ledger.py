"""波次 3 轨 D（1 亿元 T+1 动态现金接力与 7 底仓 × 双现金制度账簿）严苛物理守恒与极端反例单元测试。"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR), str(ALGOBENCH_SRC)):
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
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, SignalEvent, paired_daily_hac
from research.t0_eval_fixture.execution import _offset
from research.t0_relay_ledger import (
    BookSliceImpactModel,
    CURVE_A_DEFAULT_F_FUT_GRID,
    CURVE_B_DEFAULT_CREDIT_GRID_RMB,
    CandidateSignal,
    CapitalStructureConfig,
    CashDeficitError,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_DYNAMIC_HEDGE_FEE_RATE,
    DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP,
    DEFAULT_OVERNIGHT_BORROW_APR,
    DEFAULT_SELL_FEE_RATE,
    DEFAULT_SEND_LAG_NS,
    DIAGNOSTIC_FLOOR_ARM_NAME,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FORMAL_OOF_ARCHETYPES,
    FillEvent,
    FuturesOverlayPosition,
    INITIAL_EQUITY_RMB,
    MANDATORY_PORTFOLIO_SLICES,
    PRICE_BUCKETS,
    PRIMARY_SELECTION_HORIZON,
    RelayCausalityError,
    SELL_FIRST_MODE_LOCKED_NO_RELAY,
    SELL_FIRST_MODE_STRICT,
    STRESS_ACK_LAG_NS,
    T1InventoryViolationError,
    TRACK_C_SIGNAL_STREAM_V1_1_COLS,
    WAVE2_LEGACY_ARM_NAME,
    build_portfolio_template,
    compute_limit_prices,
    compute_price_cage_limit,
    estimate_ack_lag_ns_from_histogram,
    generate_synthetic_multiday_universe_and_signals,
    load_track_c_signal_stream_sealed,
    map_constituent_to_book_group,
    record_wave3_joint_oof_trial_ledgers,
    resolve_f5_from_eval_kernel_event,
    resolve_f5_from_lookup_table,
    run_fair_portfolio_race,
    run_formal_oof_evaluation_matrix,
    scan_warmup_capital_curves,
    select_causal_custom_vol_depth_basket,
    size_sliced_t0_order,
    validate_track_c_signal_table,
    verify_inherited_trial_ledgers,
)
from research.t0_wave1_xshg.features_and_models import build_f5_forward_checkpoint_tables
import run_t0_relay_ledger as track_d_cli

RUNTIME_ROOT = Path(os.environ.get("SIRUI_T0_RUNTIME_ROOT", "E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222"))
CONTRACTS_PATH = RUNTIME_ROOT / "wave3_specs" / "wave3_four_track_contracts.json"
BOOK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"
EVENTS_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "events.json"
CLOCK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "clock.json"
XSHE_TRIAL_LEDGER_PATH = RUNTIME_ROOT / "wave2-wenjie-synthesis" / "trial_ledger_xshe_wave2.json"
XSHG_TRIAL_LEDGER_PATH = RUNTIME_ROOT / "track-b-wenjie-dual" / "trial_ledger_xshg.json"


def _require_runtime_paths(*paths: Path) -> None:
    missing = [str(p) for p in paths if not p.is_file()]
    if missing and os.name == "posix":
        pytest.skip(f"POSIX runtime fixture missing (set SIRUI_T0_RUNTIME_ROOT): {missing[0]}")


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
    _require_runtime_paths(CONTRACTS_PATH, BOOK_JSON_PATH, EVENTS_JSON_PATH, CLOCK_JSON_PATH)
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
    _require_runtime_paths(EVENTS_JSON_PATH, CLOCK_JSON_PATH)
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
    _require_runtime_paths(BOOK_JSON_PATH)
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
    _require_runtime_paths(BOOK_JSON_PATH)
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
    assert race["max_side_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert set(race["paired_regime_comparisons"].keys()) == set(MANDATORY_PORTFOLIO_SLICES)
    diag_100 = race["pure_spot_100_0_diagnostics"]
    assert set(diag_100.keys()) == set(MANDATORY_PORTFOLIO_SLICES)
    for s_name, d_info in diag_100.items():
        assert d_info["sell_first_mode"] == SELL_FIRST_MODE_LOCKED_NO_RELAY
        assert d_info["sell_first_filled_entries"] > 0, f"{s_name} 缺少纯卖先成交"
        assert d_info["buy_first_filled_entries"] == 0
        assert d_info["relay_funded_buys_count"] == 0
        assert d_info["relay_cash_inflows_rmb"] == 0.0
        assert d_info["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    for arm_key, arm in race["arms"].items():
        bs = arm["by_side"]
        assert set(bs.keys()) == {"buy_first", "sell_first", "futures_leg", "d1_summary"}
        for side_k in ("buy_first", "sell_first"):
            for fld in (
                "filled_entries", "filled_exits", "entry_notional_rmb", "exit_notional_rmb",
                "notional_rmb", "gross_pnl_rmb", "fees_rmb", "slippage_rmb",
                "estimated_impact_cost_rmb", "net_pnl_rmb", "f5_locked_count",
                "f5_gross_pnl_rmb", "f5_fees_rmb", "f5_net_pnl_rmb",
            ):
                assert fld in bs[side_k], f"{arm_key}.by_side.{side_k} 缺失 {fld}"
        assert bs["d1_summary"]["side_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
        if arm["cash_regime"] in ("PURE_SPOT_95_5", "FUTURES_CASH_CUSHION_80_20"):
            assert arm["sell_first_mode"] == SELL_FIRST_MODE_STRICT
        else:
            assert arm["sell_first_mode"] == SELL_FIRST_MODE_LOCKED_NO_RELAY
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
    _require_runtime_paths(CONTRACTS_PATH, BOOK_JSON_PATH, EVENTS_JSON_PATH, CLOCK_JSON_PATH)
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


def test_13_d1_overnight_consecutive_limit_up_deficit_safe_degradation_and_conservation() -> None:
    """D-1 反例闭环：连续涨停 F5 追保不足 -> 缺口硬禁新开卖先 -> 高价买回不崩溃转显式欠配 -> 九项守恒 <1e-6 RMB。"""
    # 自由现金仅略大于首日涨停补足款（5000*(11*(1+bf)-10*(1-sf)) ≈ 5344.5 元），后续连板必然出现缺口
    ledger = _basic_three_stock_ledger(free_cash=6_000.0, shares_each=10_000, px=10.0)
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE
    ok, reason = ledger.submit_sell_first_entry(
        order_id="d1_se", leg_id="d1_leg", code="600001", qty=5_000, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    assert ok and reason == "ok"
    fee_in = 5_000 * 10.0 * DEFAULT_SELL_FEE_RATE
    ledger.on_sell_first_entry_fill(
        FillEvent("d1_se", "sell_first_entry", "600001", "sell", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.0, fee_in)
    )
    ledger.on_sell_first_entry_ack("d1_se", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)

    # Day 1 尾盘 F5 涨停锁死
    tx = t0 + MINUTE
    ledger.submit_sell_first_exit(order_id="d1_sx1", leg_id="d1_leg", t_order_send_ns=tx, ref_px=11.0)
    ledger.on_sell_first_exit_fill(
        FillEvent("d1_sx1", "sell_first_exit", "600001", "buy", tx, tx + 10_000_000, tx + 10_000_000 + DEFAULT_ACK_LAG_NS, 0, 0.0, 0.0, True, "2024-06-04", (9 * 60 + 35) * MINUTE, 12.10)
    )
    ledger.on_sell_first_exit_ack("d1_sx1", tx + 10_000_000 + DEFAULT_ACK_LAG_NS)

    # Day 2 连板涨停至 12.10 -> 追保不足产生显式缺口
    ro1 = ledger.end_of_day_rollover(
        "2024-06-04",
        next_marks={"600001": 11.0},
        next_limit_ups={"600001": 12.10},
        next_limit_downs={"600001": 9.90},
    )
    assert ro1["total_reserve_deficit_rmb"] > 4_000.0
    assert ledger.total_reserve_deficit_rmb > 4_000.0
    assert ledger._open_legs["d1_leg"].reserve_deficit_rmb > 4_000.0
    assert ledger.reserve_topup_shortfall_events == 1

    # 存在跨夜缺口时硬禁止新开卖先仓位
    t_d2 = _offset("2024-06-04") + (9 * 60 + 35) * MINUTE
    ok_blk, reason_blk = ledger.submit_sell_first_entry(
        order_id="d1_blk", leg_id="d1_blk_l", code="600002", qty=1_000, order_limit_px=10.0,
        t_decision_ns=t_d2, t_order_send_ns=t_d2 + 1_000_000, ref_px=10.0,
    )
    assert not ok_blk and reason_blk == "overnight_reserve_deficit_blocks_new_sell_first"

    # Day 2 再 F5 涨停，Day 3 高价买回 13.31（outlay=66,556 >> reserved+free_cash≈55,660）-> 不崩溃转欠配
    ledger.submit_sell_first_exit(order_id="d1_sx2", leg_id="d1_leg", t_order_send_ns=t_d2 + MINUTE, ref_px=12.10)
    ledger.on_sell_first_exit_fill(
        FillEvent("d1_sx2", "sell_first_exit", "600001", "buy", t_d2 + MINUTE, t_d2 + MINUTE + 10_000_000, t_d2 + MINUTE + 10_000_000 + DEFAULT_ACK_LAG_NS, 0, 0.0, 0.0, True, "2024-06-05", (9 * 60 + 35) * MINUTE, 13.31)
    )
    ledger.on_sell_first_exit_ack("d1_sx2", t_d2 + MINUTE + 10_000_000 + DEFAULT_ACK_LAG_NS)
    ro2 = ledger.end_of_day_rollover(
        "2024-06-05",
        next_marks={"600001": 12.10},
        next_limit_ups={"600001": 13.31},
        next_limit_downs={"600001": 10.89},
    )
    assert ro2["total_reserve_deficit_rmb"] > 10_000.0
    t_d3 = _offset("2024-06-05") + (9 * 60 + 35) * MINUTE
    ledger.mark_stock_price("600001", 13.31, t_d3)
    ledger.submit_sell_first_exit(order_id="d1_sx3", leg_id="d1_leg", t_order_send_ns=t_d3, ref_px=13.31)
    ledger.on_sell_first_exit_fill(
        FillEvent("d1_sx3", "sell_first_exit", "600001", "buy", t_d3, t_d3 + 10_000_000, t_d3 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 13.31, 5_000 * 13.31 * DEFAULT_BUY_FEE_RATE)
    )
    ledger.on_sell_first_exit_ack("d1_sx3", t_d3 + 10_000_000 + DEFAULT_ACK_LAG_NS)

    uw_q = ledger.base_underweight_shares.get("600001", 0)
    assert uw_q > 0 and uw_q % 100 == 0
    assert ledger.forced_underweight_events == 1
    assert ledger.underweight_recovery_cash_rmb > 0.0
    assert abs(ledger.underweight_recovery_cash_by_code["600001"] - ledger.underweight_recovery_cash_rmb) < 1e-9
    assert ledger.total_reserve_deficit_rmb == 0.0
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB

    # 次日欠配股涨至 14.00 逐日盯市更新 base_underweight_mv_rmb 与 cum_underweight_mtm_pnl_rmb
    uw_mtm_before = ledger.cum_underweight_mtm_pnl_rmb
    ledger.end_of_day_rollover("2024-06-06", next_marks={"600001": 14.00})
    assert abs(ledger.base_underweight_mv_rmb - uw_q * 14.00) < 1e-6
    assert abs((ledger.cum_underweight_mtm_pnl_rmb - uw_mtm_before) - (-uw_q * (14.00 - 13.31))) < 1e-6
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB

    # 科创 688 欠配不足 200 股退化为 0 股安全转移
    ld_s, lu_s = compute_limit_prices(100.0, "688")
    l_star = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=20_000.0,
        initial_free_cash_rmb=0.0,
        initial_settled_shares={"688001": 200},
        initial_marks={"688001": 100.0},
        limit_up_prices={"688001": lu_s},
        limit_down_prices={"688001": ld_s},
        sell_first_mode=SELL_FIRST_MODE_LOCKED_NO_RELAY,
        code_boards={"688001": "688"},
    )
    ts = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE
    ok_st, _ = l_star.submit_sell_first_entry(
        order_id="st_e", leg_id="st_l", code="688001", qty=200, order_limit_px=100.0,
        t_decision_ns=ts, t_order_send_ns=ts + 1_000_000, ref_px=100.0,
    )
    assert ok_st
    l_star.on_sell_first_entry_fill(
        FillEvent("st_e", "sell_first_entry", "688001", "sell", ts + 1_000_000, ts + 10_000_000, ts + 10_000_000 + DEFAULT_ACK_LAG_NS, 200, 100.0, 200 * 100.0 * DEFAULT_SELL_FEE_RATE)
    )
    l_star.on_sell_first_entry_ack("st_e", ts + 10_000_000 + DEFAULT_ACK_LAG_NS)
    l_star.mark_stock_price("688001", 105.0, ts + MINUTE)
    l_star.submit_sell_first_exit(order_id="st_x", leg_id="st_l", t_order_send_ns=ts + MINUTE, ref_px=105.0)
    l_star.on_sell_first_exit_fill(
        FillEvent("st_x", "sell_first_exit", "688001", "buy", ts + MINUTE, ts + MINUTE + 10_000_000, ts + MINUTE + 10_000_000 + DEFAULT_ACK_LAG_NS, 200, 105.0, 200 * 105.0 * DEFAULT_BUY_FEE_RATE)
    )
    l_star.on_sell_first_exit_ack("st_x", ts + MINUTE + 10_000_000 + DEFAULT_ACK_LAG_NS)
    # 19,988.20 元在 105 元只能买 190 股 < 科创 200 股最小手 -> 退化为 0 股成交、200 股全部转入欠配
    assert l_star.base_underweight_shares["688001"] == 200
    assert l_star.underweight_recovery_cash_rmb > 19_900.0
    assert l_star.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB

    # 正常对照：自由现金经买先平仓回笼自动补齐跨夜缺口后，恢复允许新开卖先
    l_ctrl = _basic_three_stock_ledger(free_cash=35_000.0, shares_each=10_000, px=10.0)
    # 先买先 600003 耗尽至仅剩 ~5,000 RMB 自由现金
    l_ctrl.submit_buy_first_entry(
        order_id="cb_in", leg_id="cb_l", code="600003", qty=2_900, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    l_ctrl.on_buy_first_entry_fill(
        FillEvent("cb_in", "buy_first_entry", "600003", "buy", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 2_900, 10.0, 2_900 * 10.0 * DEFAULT_BUY_FEE_RATE)
    )
    l_ctrl.on_buy_first_entry_ack("cb_in", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    # 再卖先 600001 并跨夜涨停制造缺口
    l_ctrl.submit_sell_first_entry(
        order_id="cs_in", leg_id="cs_l", code="600001", qty=5_000, order_limit_px=10.0,
        t_decision_ns=t0 + SECOND, t_order_send_ns=t0 + SECOND + 1_000_000, ref_px=10.0,
    )
    l_ctrl.on_sell_first_entry_fill(
        FillEvent("cs_in", "sell_first_entry", "600001", "sell", t0 + SECOND + 1_000_000, t0 + SECOND + 10_000_000, t0 + SECOND + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.0, 5_000 * 10.0 * DEFAULT_SELL_FEE_RATE)
    )
    l_ctrl.on_sell_first_entry_ack("cs_in", t0 + SECOND + 10_000_000 + DEFAULT_ACK_LAG_NS)
    l_ctrl.end_of_day_rollover("2024-06-04", next_marks={"600001": 11.0}, next_limit_ups={"600001": 12.10}, next_limit_downs={"600001": 9.90})
    assert l_ctrl.total_reserve_deficit_rmb > 0.0
    # 平仓 600003 释放现金 -> 自动补齐缺口 -> 新开卖先恢复放行
    t_c2 = _offset("2024-06-04") + (9 * 60 + 35) * MINUTE
    l_ctrl.submit_buy_first_exit(order_id="cb_out", leg_id="cb_l", t_order_send_ns=t_c2, ref_px=10.0)
    l_ctrl.on_buy_first_exit_fill(
        FillEvent("cb_out", "buy_first_exit", "600003", "sell", t_c2, t_c2 + 10_000_000, t_c2 + 10_000_000 + DEFAULT_ACK_LAG_NS, 2_900, 10.0, 2_900 * 10.0 * DEFAULT_SELL_FEE_RATE)
    )
    l_ctrl.on_buy_first_exit_ack("cb_out", t_c2 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert l_ctrl.total_reserve_deficit_rmb == 0.0
    ok_resumed, reason_resumed = l_ctrl.submit_sell_first_entry(
        order_id="cs_new", leg_id="cs_new_l", code="600002", qty=1_000, order_limit_px=10.0,
        t_decision_ns=t_c2 + SECOND, t_order_send_ns=t_c2 + SECOND + 1_000_000, ref_px=10.0,
    )
    assert ok_resumed and reason_resumed == "ok"
    assert l_ctrl.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB


def test_14_pure_spot_100_0_locked_proceeds_no_relay_and_underweight_tracking() -> None:
    """PURE_SPOT_100_0 专属 locked_proceeds_no_relay：零自由现金可卖先、100% 锁本腿、零跨票挪用、显式欠配与回补。"""
    weights = {"600001": 0.5, "600002": 0.5}
    prices = {"600001": 10.0, "600002": 10.0}
    meta = {
        "600001": {"market": "XSHG", "board": "60", "native_pool": "csi300"},
        "600002": {"market": "XSHG", "board": "60", "native_pool": "csi300"},
    }
    tpl_95 = build_portfolio_template(
        slice_name="CSI300", cash_regime="PURE_SPOT_95_5", as_of_date="2024-06-03",
        weights=weights, prev_close_prices=prices, constituent_meta=meta,
    )
    tpl_80 = build_portfolio_template(
        slice_name="CSI300", cash_regime="FUTURES_CASH_CUSHION_80_20", as_of_date="2024-06-03",
        weights=weights, prev_close_prices=prices, constituent_meta=meta,
    )
    tpl_100 = build_portfolio_template(
        slice_name="CSI300", cash_regime="PURE_SPOT_100_0", as_of_date="2024-06-03",
        weights=weights, prev_close_prices=prices, constituent_meta=meta, exact_zero_cash_diagnostic=True,
    )
    assert tpl_95.sell_first_mode == SELL_FIRST_MODE_STRICT
    assert tpl_80.sell_first_mode == SELL_FIRST_MODE_STRICT
    assert tpl_100.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY
    assert tpl_100.free_cash_rmb == 0.0

    ledger = tpl_100.make_ledger()
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE

    # 1) 买先必被硬拒绝
    ok_b, r_b = ledger.submit_buy_first_entry(
        order_id="lp_b0", leg_id="lp_lb0", code="600002", qty=1_000, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    assert not ok_b and r_b == "locked_proceeds_no_relay_forbids_buy_first"

    # 2) 零自由现金下卖先 600001 (5,000 股) -> 100% 实收净回款锁入 reserved_buyback_cash_rmb
    ok_s1, r_s1 = ledger.submit_sell_first_entry(
        order_id="lp_s1", leg_id="lp_ls1", code="600001", qty=5_000, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    assert ok_s1 and r_s1 == "ok"
    fee_s1 = 5_000 * 10.0 * DEFAULT_SELL_FEE_RATE
    ledger.on_sell_first_entry_fill(
        FillEvent("lp_s1", "sell_first_entry", "600001", "sell", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.0, fee_s1)
    )
    locked = ledger.on_sell_first_entry_ack("lp_s1", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert abs(locked - (50_000.0 - fee_s1)) < 1e-6
    assert ledger.free_cash_rmb == 0.0
    assert abs(ledger.reserved_buyback_cash_rmb - locked) < 1e-6

    # 3) 上涨至 10.10 平仓 -> 产生 >1 手欠配，余钱继续冻结
    tx1 = t0 + MINUTE
    ledger.mark_stock_price("600001", 10.10, tx1)
    ledger.submit_sell_first_exit(order_id="lp_x1", leg_id="lp_ls1", t_order_send_ns=tx1, ref_px=10.10)
    ledger.on_sell_first_exit_fill(
        FillEvent("lp_x1", "sell_first_exit", "600001", "buy", tx1, tx1 + 10_000_000, tx1 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.10, 5_000 * 10.10 * DEFAULT_BUY_FEE_RATE)
    )
    rel1 = ledger.on_sell_first_exit_ack("lp_x1", tx1 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert rel1 == 0.0
    assert ledger.base_underweight_shares["600001"] == 100
    assert ledger.underweight_recovery_cash_rmb > 400.0
    assert ledger.free_cash_rmb == 0.0

    # 4) 次笔 600002 大幅上涨 10% -> 产生 >1 手欠配 (underweight_gt_1_lot_events >= 1)
    t2 = tx1 + MINUTE
    ledger.submit_sell_first_entry(
        order_id="lp_s2", leg_id="lp_ls2", code="600002", qty=5_000, order_limit_px=10.0,
        t_decision_ns=t2, t_order_send_ns=t2 + 1_000_000, ref_px=10.0,
    )
    ledger.on_sell_first_entry_fill(
        FillEvent("lp_s2", "sell_first_entry", "600002", "sell", t2 + 1_000_000, t2 + 10_000_000, t2 + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.0, fee_s1)
    )
    ledger.on_sell_first_entry_ack("lp_s2", t2 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    ledger.mark_stock_price("600002", 11.00, t2 + MINUTE)
    ledger.submit_sell_first_exit(order_id="lp_x2", leg_id="lp_ls2", t_order_send_ns=t2 + MINUTE, ref_px=11.00)
    ledger.on_sell_first_exit_fill(
        FillEvent("lp_x2", "sell_first_exit", "600002", "buy", t2 + MINUTE, t2 + MINUTE + 10_000_000, t2 + MINUTE + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 11.00, 5_000 * 11.00 * DEFAULT_BUY_FEE_RATE)
    )
    ledger.on_sell_first_exit_ack("lp_x2", t2 + MINUTE + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert ledger.base_underweight_shares["600002"] > 100
    assert ledger.underweight_gt_1_lot_events >= 1

    # 5) 600001 回落至 4.50 时用冻结零头回补全部 100 股欠配，零头退回 free_cash，但仍禁止买先跨票接力
    t3 = t2 + 2 * MINUTE
    ledger.mark_stock_price("600001", 4.50, t3)
    rec = ledger.recover_underweight_shares("600001", 4.50, t3, use_free_cash=False)
    assert rec == 100
    assert "600001" not in ledger.base_underweight_shares
    assert ledger.free_cash_rmb > 0.0
    ok_b_after, r_b_after = ledger.submit_buy_first_entry(
        order_id="lp_b_after", leg_id="lp_lb_after", code="600002", qty=100, order_limit_px=11.0,
        t_decision_ns=t3 + SECOND, t_order_send_ns=t3 + SECOND + 1_000_000, ref_px=11.0,
    )
    assert not ok_b_after and r_b_after == "locked_proceeds_no_relay_forbids_buy_first"
    assert ledger.relay_funded_buys_count == 0
    assert ledger.relay_cash_inflows_rmb == 0.0
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB


def test_15_wave2_d1_by_side_decomposition_and_reconciliation() -> None:
    """波次 2 D1 分侧拆账：核验 buy_first/sell_first/futures_leg/d1_summary 完整性、对账 <1e-6 与连续 F5 不重复计费。"""
    fut_units = 20_000_000.0 / 5000.0
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=15_000_000.0,
        initial_settled_shares={"600001": 4_000_000, "600002": 4_000_000},
        initial_marks={"600001": 10.0, "600002": 10.0},
        limit_up_prices={"600001": 11.0, "600002": 11.0},
        limit_down_prices={"600001": 9.0, "600002": 9.0},
        initial_futures_positions=(FuturesOverlayPosition("IC", fut_units, 5000.0, 0.15),),
        futures_initial_margin_rmb=3_000_000.0,
        futures_variation_cash_rmb=2_000_000.0,
    )
    sigs = [
        # 买先正常（带滑点）
        CandidateSignal(
            date="2024-06-03", decision_at_ns=9 * 60 * MINUTE + 35 * MINUTE,
            info_available_at_ns=9 * 60 * MINUTE + 35 * MINUTE - SECOND,
            exit_at_ns=9 * 60 * MINUTE + 50 * MINUTE, horizon_tag="15m",
            code="600001", market="XSHG", board="60", pool_slice="CSI300", regime_source="grid18",
            side="buy", resid_edge_bp=20.0, resid_edge_lcb_bp=15.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=15.0,
            exec_mode="taker_immediate", cost_est_bp=10.0, cost_ucb_bp=12.0, net_edge_lcb_bp=3.0,
            prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
            suggested_order_rmb=30_000.0, ref_price=10.0, entry_exec_px=10.01,
            exit_ref_price=10.12, exit_exec_px=10.11, order_limit_px=10.20,
        ),
        # 卖先 F5 跨夜锁死
        CandidateSignal(
            date="2024-06-03", decision_at_ns=14 * 60 * MINUTE + 35 * MINUTE,
            info_available_at_ns=14 * 60 * MINUTE + 35 * MINUTE - SECOND,
            exit_at_ns=14 * 60 * MINUTE + 50 * MINUTE, horizon_tag="15m",
            code="600002", market="XSHG", board="60", pool_slice="CSI300", regime_source="grid18",
            side="sell", resid_edge_bp=20.0, resid_edge_lcb_bp=15.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=15.0,
            exec_mode="taker_immediate", cost_est_bp=10.0, cost_ucb_bp=12.0, net_edge_lcb_bp=3.0,
            prior_20d_3m_turnover_med_rmb=2_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
            suggested_order_rmb=30_000.0, ref_price=10.0, entry_exec_px=9.99,
            exit_ref_price=10.40, exit_exec_px=10.40, order_limit_px=9.80,
            is_exit_f5_locked=True, f5_settle_date="2024-06-04",
            f5_settle_clock_ns=(9 * 60 + 35) * MINUTE, f5_settle_px=10.50,
        ),
    ]
    res = ledger.run_signal_stream(
        trading_dates=["2024-06-03", "2024-06-04"],
        signals=sigs,
        daily_close_marks={"2024-06-03": {"600001": 10.1, "600002": 10.2}, "2024-06-04": {"600001": 10.0, "600002": 10.4}},
        daily_futures_marks={"2024-06-03": {"IC": 5050.0}, "2024-06-04": {"IC": 5100.0}},
    )
    bs = res["summary"]["by_side"]
    assert bs["buy_first"]["filled_entries"] == 1
    assert bs["buy_first"]["slippage_rmb"] > 0.0
    assert bs["buy_first"]["estimated_impact_cost_rmb"] > 0.0
    assert bs["sell_first"]["filled_entries"] == 1
    assert bs["sell_first"]["f5_locked_count"] == 1
    assert bs["sell_first"]["f5_gross_pnl_rmb"] < 0.0
    assert bs["sell_first"]["f5_fees_rmb"] > 0.0
    assert abs(bs["futures_leg"]["net_pnl_rmb"] - 400_000.0) < 1e-6
    assert bs["futures_leg"]["pnl_by_instrument_rmb"]["IC"] == pytest.approx(400_000.0)
    assert bs["d1_summary"]["side_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert abs((bs["buy_first"]["fees_rmb"] + bs["sell_first"]["fees_rmb"]) - ledger.cum_fees_rmb) < EQUITY_CONSERVATION_TOL_RMB

    # 验证同一条买先腿连续两次 F5 锁死：f5_locked_count == 2，但 entry_fee_rmb 仅计一次
    l_dup = _basic_three_stock_ledger(free_cash=50_000.0, shares_each=10_000, px=10.0)
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE
    l_dup.submit_buy_first_entry(
        order_id="df_in", leg_id="df_l", code="600001", qty=1_000, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    df_entry_fee = 1_000 * 10.0 * DEFAULT_BUY_FEE_RATE
    l_dup.on_buy_first_entry_fill(
        FillEvent("df_in", "buy_first_entry", "600001", "buy", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 1_000, 10.0, df_entry_fee)
    )
    l_dup.on_buy_first_entry_ack("df_in", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    for k, dt_s in enumerate((1, 2)):
        tx = t0 + dt_s * MINUTE
        oid_x = f"df_x{k}"
        l_dup.submit_buy_first_exit(order_id=oid_x, leg_id="df_l", t_order_send_ns=tx, ref_px=9.0)
        l_dup.on_buy_first_exit_fill(
            FillEvent(oid_x, "buy_first_exit", "600001", "sell", tx, tx + 10_000_000, tx + 10_000_000 + DEFAULT_ACK_LAG_NS, 0, 0.0, 0.0, True, "2024-06-04", (9 * 60 + 35) * MINUTE, 9.0)
        )
        l_dup.on_buy_first_exit_ack(oid_x, tx + 10_000_000 + DEFAULT_ACK_LAG_NS)
    bs_dup = l_dup.get_by_side_breakdown()
    assert bs_dup["buy_first"]["f5_locked_count"] == 2
    assert abs(bs_dup["buy_first"]["f5_fees_rmb"] - df_entry_fee) < 1e-12


def test_16_random_10000_event_fuzzing_locked_no_relay_and_d1_stress() -> None:
    """双重 >=10,000 事件随机压力 fuzz：locked_proceeds_no_relay 零买先/欠配 + D-1 紧现金连板追保不足安全降级。"""
    res_locked = track_d_cli.run_random_conservation_fuzz(
        n_events=10_000, seed=20261224, sell_first_mode=SELL_FIRST_MODE_LOCKED_NO_RELAY,
    )
    assert res_locked["passed"] is True
    assert res_locked["actual_events"] >= 10_000
    assert res_locked["blocked_buy_first_count"] > 0
    assert res_locked["relay_funded_buys_count"] == 0
    assert res_locked["forced_underweight_events"] > 0
    assert res_locked["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res_locked["fsum_audit_max_diff_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res_locked["by_side_fee_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res_locked["min_free_cash_rmb"] >= 0.0

    res_d1 = track_d_cli.run_random_conservation_fuzz(
        n_events=10_000, seed=20261225, sell_first_mode=SELL_FIRST_MODE_STRICT, tight_cash_d1_stress=True,
    )
    assert res_d1["passed"] is True
    assert res_d1["actual_events"] >= 10_000
    assert res_d1["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res_d1["fsum_audit_max_diff_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res_d1["by_side_fee_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res_d1["min_free_cash_rmb"] >= 0.0


def test_17_capital_structure_config_and_special_case_factories() -> None:
    """P10-1 连续参数化配置 CapitalStructureConfig 校验与三大特例工厂逐位等价。"""
    weights = {"600001": 0.5, "600002": 0.5}
    prices = {"600001": 10.0, "600002": 20.0}
    meta = {
        "600001": {"market": "XSHG", "board": "60", "native_pool": "csi300"},
        "600002": {"market": "XSHG", "board": "60", "native_pool": "csi300"},
    }
    for regime, factory in (
        ("PURE_SPOT_95_5", CapitalStructureConfig.pure_spot_95_5),
        ("FUTURES_CASH_CUSHION_80_20", CapitalStructureConfig.futures_cash_cushion_80_20),
        ("PURE_SPOT_100_0", CapitalStructureConfig.pure_spot_100_0),
    ):
        tpl_old = build_portfolio_template(
            slice_name="CSI300", cash_regime=regime, as_of_date="2024-06-03",
            weights=weights, prev_close_prices=prices, constituent_meta=meta,
            exact_zero_cash_diagnostic=(regime == "PURE_SPOT_100_0"),
        )
        cfg = factory()
        assert len(cfg.as_tuple()) == 8
        tpl_new = build_portfolio_template(
            slice_name="CSI300", cash_regime=cfg.name, as_of_date="2024-06-03",
            weights=weights, prev_close_prices=prices, constituent_meta=meta,
            exact_zero_cash_diagnostic=(regime == "PURE_SPOT_100_0"),
            capital_config=cfg,
        )
        assert tpl_old.actual_spot_mv_rmb == tpl_new.actual_spot_mv_rmb
        assert tpl_old.free_cash_rmb == tpl_new.free_cash_rmb
        assert tpl_old.futures_initial_margin_rmb == tpl_new.futures_initial_margin_rmb
        assert tpl_old.futures_variation_cash_rmb == tpl_new.futures_variation_cash_rmb
        assert tpl_old.settled_shares == tpl_new.settled_shares
        assert tpl_old.sell_first_mode == tpl_new.sell_first_mode

    # 非法参数必须拦截
    with pytest.raises(ValueError, match="资金占用超 100%"):
        CapitalStructureConfig(spot_ratio=0.90, futures_ratio=0.50, margin_rate=0.15, var_buffer_ratio=0.10)
    with pytest.raises(ValueError, match="intraday_margin_credit_rmb"):
        CapitalStructureConfig(spot_ratio=0.95, intraday_margin_credit_rmb=-1.0)
    with pytest.raises(ValueError, match="overnight_borrow_apr"):
        CapitalStructureConfig(spot_ratio=0.95, overnight_borrow_apr=-0.01)


def test_18_margin_intraday_zero_interest_vs_f5_overnight_6_5pct_ten_term_conservation() -> None:
    """两融信用账户：日内借还精确 0 过夜息 vs F5 跌停跨夜按 6.5%/365*自然日 计息与十项守恒。"""
    ld, lu = compute_limit_prices(10.0, "60")
    # 分支 A：日内融资买先 4,000 股（约 40,004 元 > 自由现金 5,000 元），当日平仓归还 -> 0 息
    l_day = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=105_000.0,
        initial_free_cash_rmb=5_000.0,
        initial_settled_shares={"600001": 10_000},
        initial_marks={"600001": 10.0},
        limit_up_prices={"600001": lu},
        limit_down_prices={"600001": ld},
        intraday_margin_credit_rmb=30_000_000.0,
        overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
    )
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE
    ok, reason = l_day.submit_buy_first_entry(
        order_id="mb1", leg_id="ml1", code="600001", qty=4_000, order_limit_px=10.0,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    assert ok and reason == "ok"
    assert l_day.margin_borrowed_principal_rmb > 35_000.0
    fee_in = 4_000 * 10.0 * DEFAULT_BUY_FEE_RATE
    l_day.on_buy_first_entry_fill(
        FillEvent("mb1", "buy_first_entry", "600001", "buy", t0 + 1_000_000, t0 + 10_000_000, t0 + 10_000_000 + DEFAULT_ACK_LAG_NS, 4_000, 10.0, fee_in)
    )
    l_day.on_buy_first_entry_ack("mb1", t0 + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert l_day.margin_funded_buys_count == 1
    tx = t0 + 5 * MINUTE
    l_day.submit_buy_first_exit(order_id="mx1", leg_id="ml1", t_order_send_ns=tx, ref_px=10.05)
    l_day.on_buy_first_exit_fill(
        FillEvent("mx1", "buy_first_exit", "600001", "sell", tx, tx + 10_000_000, tx + 10_000_000 + DEFAULT_ACK_LAG_NS, 4_000, 10.05, 4_000 * 10.05 * DEFAULT_SELL_FEE_RATE)
    )
    l_day.on_buy_first_exit_ack("mx1", tx + 10_000_000 + DEFAULT_ACK_LAG_NS)
    ro_day = l_day.end_of_day_rollover("2024-06-04")
    assert ro_day["borrowed_overnight_rmb"] == 0.0
    assert ro_day["overnight_margin_interest_rmb"] == 0.0
    assert l_day.cum_margin_interest_rmb == 0.0
    assert l_day.margin_borrowed_principal_rmb == 0.0
    assert l_day.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert l_day.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB

    # 分支 B1：周五 (2024-05-31) -> 周一 (2024-06-03) 3 个自然日 F5 跌停跨夜，精确按 6.5%/365*3 计息
    l_ov = DynamicT1RelayLedger(
        current_date="2024-05-31",
        initial_equity_rmb=100_000.0,
        initial_free_cash_rmb=0.0,
        initial_settled_shares={"600001": 10_000},
        initial_marks={"600001": 10.0},
        limit_up_prices={"600001": lu},
        limit_down_prices={"600001": ld},
        intraday_margin_credit_rmb=30_000_000.0,
        overnight_borrow_apr=0.065,
    )
    tf = _offset("2024-05-31") + (14 * 60 + 35) * MINUTE
    assert l_ov.submit_buy_first_entry(
        order_id="ob1", leg_id="ol1", code="600001", qty=5_000, order_limit_px=10.0,
        t_decision_ns=tf, t_order_send_ns=tf + 1_000_000, ref_px=10.0,
    )[0]
    fee_ov = 5_000 * 10.0 * DEFAULT_BUY_FEE_RATE
    l_ov.on_buy_first_entry_fill(
        FillEvent("ob1", "buy_first_entry", "600001", "buy", tf + 1_000_000, tf + 10_000_000, tf + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.0, fee_ov)
    )
    l_ov.on_buy_first_entry_ack("ob1", tf + 10_000_000 + DEFAULT_ACK_LAG_NS)
    tfx = tf + MINUTE
    l_ov.submit_buy_first_exit(order_id="ox1", leg_id="ol1", t_order_send_ns=tfx, ref_px=9.0)
    l_ov.on_buy_first_exit_fill(
        FillEvent("ox1", "buy_first_exit", "600001", "sell", tfx, tfx + 10_000_000, tfx + 10_000_000 + DEFAULT_ACK_LAG_NS, 0, 0.0, 0.0, True, "2024-06-03", (9 * 60 + 35) * MINUTE, 9.5)
    )
    l_ov.on_buy_first_exit_ack("ox1", tfx + 10_000_000 + DEFAULT_ACK_LAG_NS)
    borrowed_before = 5_000 * 10.0 + fee_ov
    assert abs(l_ov.margin_borrowed_principal_rmb - borrowed_before) < 1e-9

    ro_wknd = l_ov.end_of_day_rollover("2024-06-03")
    expected_int_3d = borrowed_before * 0.065 / 365.0 * 3.0
    assert ro_wknd["calendar_days"] == 3
    assert ro_wknd["borrowed_overnight_rmb"] == pytest.approx(borrowed_before, abs=1e-9)
    assert l_ov.cum_margin_interest_rmb == pytest.approx(expected_int_3d, abs=1e-9)
    assert l_ov.overnight_margin_carry_events == 1
    assert l_ov.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert l_ov.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB

    # 分支 B2：次日工作日 (2024-06-03 -> 2024-06-04) 再跨 1 个自然日，再解锁平仓还本
    borrowed_after_wknd = borrowed_before + expected_int_3d
    ro_1d = l_ov.end_of_day_rollover("2024-06-04")
    # 注意 open_buy_f5_cost_cap == borrowed_before，利息资本化部分不重复计复利或按本金上限计提
    expected_int_1d = borrowed_before * 0.065 / 365.0 * 1.0
    assert ro_1d["calendar_days"] == 1
    assert ro_1d["overnight_margin_interest_rmb"] == pytest.approx(expected_int_1d, abs=1e-9)
    assert l_ov.cum_margin_interest_rmb == pytest.approx(expected_int_3d + expected_int_1d, abs=1e-9)
    assert l_ov.margin_borrowed_principal_rmb == pytest.approx(borrowed_after_wknd + expected_int_1d, abs=1e-9)

    tm = _offset("2024-06-04") + (9 * 60 + 35) * MINUTE
    l_ov.submit_buy_first_exit(order_id="ox2", leg_id="ol1", t_order_send_ns=tm, ref_px=10.10)
    l_ov.on_buy_first_exit_fill(
        FillEvent("ox2", "buy_first_exit", "600001", "sell", tm, tm + 10_000_000, tm + 10_000_000 + DEFAULT_ACK_LAG_NS, 5_000, 10.10, 5_000 * 10.10 * DEFAULT_SELL_FEE_RATE)
    )
    l_ov.on_buy_first_exit_ack("ox2", tm + 10_000_000 + DEFAULT_ACK_LAG_NS)
    assert l_ov.margin_borrowed_principal_rmb == 0.0
    assert l_ov.free_cash_rmb > 0.0
    assert l_ov.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
    assert l_ov.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB


def test_19_four_column_pnl_decomposition_separates_futures_basis_from_pure_t0() -> None:
    """四分列对账：现货不动而期指贴水收敛 +500 bp -> 100万红利全入 futures_overlay_basis，绝不污染 pure_t0_net。"""
    fut_units = 20_000_000.0 / 5000.0
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=15_000_000.0,
        initial_settled_shares={"600001": 8_000_000},
        initial_marks={"600001": 10.0},
        limit_up_prices={"600001": 11.0},
        limit_down_prices={"600001": 9.0},
        initial_futures_positions=(FuturesOverlayPosition("IC", fut_units, 5000.0, 0.15),),
        futures_initial_margin_rmb=3_000_000.0,
        futures_variation_cash_rmb=2_000_000.0,
    )
    dec_ns = (10 * 60) * MINUTE
    sig = CandidateSignal(
        date="2024-06-03", decision_at_ns=dec_ns, info_available_at_ns=dec_ns - SECOND,
        exit_at_ns=dec_ns + 15 * MINUTE, horizon_tag="15m", code="600001", market="XSHG",
        board="60", pool_slice="CSI500", regime_source="grid18", side="buy",
        resid_edge_bp=20.0, resid_edge_lcb_bp=15.0, beta_h=1.0, beta_20d_mkt=1.0,
        mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=15.0,
        exec_mode="taker_immediate", cost_est_bp=5.0, cost_ucb_bp=7.0, net_edge_lcb_bp=8.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=1_000_000.0,
        suggested_order_rmb=30_000.0, ref_price=10.0, entry_exec_px=10.0, exit_exec_px=10.10,
        exit_ref_price=10.10, order_limit_px=10.10,
    )
    res = ledger.run_signal_stream(
        trading_dates=["2024-06-03", "2024-06-04"],
        signals=[sig],
        daily_close_marks={"2024-06-03": {"600001": 10.0}, "2024-06-04": {"600001": 10.0}},
        daily_futures_marks={"2024-06-03": {"IC": 5000.0}, "2024-06-04": {"IC": 5250.0}},
        daily_spot_index_marks={"2024-06-03": {"IC": 5000.0}, "2024-06-04": {"IC": 5000.0}},
        initial_spot_index_marks={"IC": 5000.0},
        target_ticket_rmb=30_000.0,
    )
    sm = res["summary"]
    expected_pure_t0 = 3_000.0 * (10.10 - 10.00) - (30_000.0 * DEFAULT_BUY_FEE_RATE + 30_300.0 * DEFAULT_SELL_FEE_RATE)
    assert sm["futures_overlay_basis_pnl_rmb"] == pytest.approx(1_000_000.0, abs=1e-6)
    assert sm["pure_t0_net_pnl_rmb"] == pytest.approx(expected_pure_t0, abs=1e-6)
    assert sm["dynamic_hedge_net_pnl_rmb"] == 0.0
    assert sm["cum_margin_interest_rmb"] == 0.0
    assert sm["four_column_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert sm["account_total_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert sm["by_side"]["d1_summary"]["side_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert sm["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_20_dynamic_intraday_futures_hedge_rescues_async_wakeup_and_cuts_short_f5() -> None:
    """动态期指对冲：Wave 2 Legacy U4 饿死异步唤醒 (0笔) vs ARCH4 全额救活并对冲急跌净 Beta。"""
    weights = {"600001": 0.5, "600002": 0.5}
    prices = {"600001": 10.0, "600002": 20.0}
    meta = {
        "600001": {"market": "XSHG", "board": "60", "native_pool": "csi500"},
        "600002": {"market": "XSHG", "board": "60", "native_pool": "csi500"},
    }
    dates = ["2024-06-03", "2024-06-04"]
    wk1 = (10 * 60 + 2) * MINUTE + 17 * SECOND
    wk2 = (13 * 60 + 22) * MINUTE + 31 * SECOND
    # 两条不同时刻的异步单边买先 confirmed_wakeup 脉冲（同刻无相反卖单）
    sigs = [
        CandidateSignal(
            date="2024-06-03", decision_at_ns=wk1, info_available_at_ns=wk1 - SECOND,
            exit_at_ns=wk1 + 30 * MINUTE, horizon_tag="30m", code="600001", market="XSHG",
            board="60", pool_slice="CSI500", regime_source="confirmed_wakeup", side="buy",
            resid_edge_bp=30.0, resid_edge_lcb_bp=25.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=25.0,
            exec_mode="taker_immediate", cost_est_bp=6.0, cost_ucb_bp=8.0, net_edge_lcb_bp=17.0,
            prior_20d_3m_turnover_med_rmb=10_000_000.0, pre_opp_l2_depth_rmb=2_000_000.0,
            suggested_order_rmb=50_000.0, ref_price=10.0, entry_exec_px=10.0, exit_exec_px=9.50,
            exit_ref_price=9.50, order_limit_px=10.10, entry_snap_ns=wk1 + 10_000_000,
        ),
        CandidateSignal(
            date="2024-06-03", decision_at_ns=wk2, info_available_at_ns=wk2 - SECOND,
            exit_at_ns=wk2 + 30 * MINUTE, horizon_tag="30m", code="600002", market="XSHG",
            board="60", pool_slice="CSI500", regime_source="confirmed_wakeup", side="buy",
            resid_edge_bp=30.0, resid_edge_lcb_bp=25.0, beta_h=1.0, beta_20d_mkt=1.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=0.0, mkt_drift_ucb_bp=0.0, gross_edge_lcb_bp=25.0,
            exec_mode="taker_immediate", cost_est_bp=6.0, cost_ucb_bp=8.0, net_edge_lcb_bp=17.0,
            prior_20d_3m_turnover_med_rmb=10_000_000.0, pre_opp_l2_depth_rmb=2_000_000.0,
            suggested_order_rmb=50_000.0, ref_price=20.0, entry_exec_px=20.0, exit_exec_px=19.00,
            exit_ref_price=19.00, order_limit_px=20.20, entry_snap_ns=wk2 + 10_000_000,
        ),
    ]
    # 盘中急跌 -5%（wk1+15m / wk2+15m IC 跌 5%，做空 IC 对冲应显著盈利！）
    intraday_fut = {
        ("2024-06-03", wk1): {"IC": 5000.0},
        ("2024-06-03", wk1 + 30 * MINUTE): {"IC": 4750.0},
        ("2024-06-03", wk2): {"IC": 4750.0},
        ("2024-06-03", wk2 + 30 * MINUTE): {"IC": 4512.5},
    }
    daily_close = {"2024-06-03": {"600001": 10.0, "600002": 20.0}, "2024-06-04": {"600001": 10.0, "600002": 20.0}}
    daily_fut = {"2024-06-03": {"IC": 4512.5}, "2024-06-04": {"IC": 4512.5}}
    lu_map = {d: {"600001": 11.0, "600002": 22.0} for d in dates}
    ld_map = {d: {"600001": 9.0, "600002": 18.0} for d in dates}

    # 1) Legacy U4 同刻个股配对臂 -> 异步唤醒饿死 0 成交
    tpl_leg = build_portfolio_template(
        slice_name="CSI500", cash_regime="PURE_SPOT_95_5", as_of_date=dates[0],
        weights=weights, prev_close_prices=prices, constituent_meta=meta,
        futures_marks={"IC": 5000.0},
    )
    res_leg = tpl_leg.make_ledger().run_signal_stream(
        trading_dates=dates, signals=sigs, daily_close_marks=daily_close,
        daily_limit_ups=lu_map, daily_limit_downs=ld_map, daily_futures_marks=daily_fut,
        target_ticket_rmb=100_000.0, min_notional_mode="legacy_100k_parity",
        u4_same_timestamp_beta_pair=True,
    )
    assert res_leg["summary"]["confirmed_wakeup_filled_entries"] == 0
    assert res_leg["summary"]["reject_counts"].get("u4_unpaired_rejected", 0) == 2

    # 2) ARCH4 动态期指对冲 -> 全部救活并盈利对冲掉 -5% 急跌
    cfg_h = CapitalStructureConfig.dynamic_futures_etf_hedge(
        spot_ratio=0.95,
        dynamic_hedge_fee_rate=DEFAULT_DYNAMIC_HEDGE_FEE_RATE,
        dynamic_hedge_slippage_bp=DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP,
    )
    tpl_h = build_portfolio_template(
        slice_name="CSI500", cash_regime=cfg_h.name, as_of_date=dates[0],
        weights=weights, prev_close_prices=prices, constituent_meta=meta,
        futures_marks={"IC": 5000.0}, capital_config=cfg_h,
    )
    res_h = tpl_h.make_ledger().run_signal_stream(
        trading_dates=dates, signals=sigs, daily_close_marks=daily_close,
        daily_limit_ups=lu_map, daily_limit_downs=ld_map, daily_futures_marks=daily_fut,
        intraday_futures_marks=intraday_fut, target_ticket_rmb=50_000.0,
        min_notional_mode="sliced_20k_30k",
    )
    sm_h = res_h["summary"]
    assert sm_h["confirmed_wakeup_filled_entries"] == 2
    assert sm_h["unilateral_signal_filled_entries"] == 2
    assert sm_h["dynamic_hedge_trades_count"] >= 4
    assert sm_h["dynamic_hedge_fees_rmb"] > 0.0
    assert sm_h["dynamic_hedge_slippage_rmb"] > 0.0
    assert sm_h["dynamic_hedge_net_pnl_rmb"] > 4_000.0  # 做空 IC 对冲两笔 5万买单的 -5% 系统下行
    assert sm_h["peak_post_hedge_residual_beta_notional_rmb"] < 1e-2
    assert sm_h["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert sm_h["four_column_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert sm_h["account_total_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB


def test_21_warmup_capital_curves_scanner_and_oof_firewall() -> None:
    """P10-2 两条预热期物理诊断拐点曲线扫描器与 <=2024-06-28 OOF 硬防火墙。"""
    _require_runtime_paths(BOOK_JSON_PATH)
    book_doc = json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))
    bm = BookSliceImpactModel(book_doc)
    synth = generate_synthetic_multiday_universe_and_signals(n_days=6, book_model=bm, target_ticket_rmb=30_000.0)

    # 负控 1：dates 含 OOF 日期立即拦截
    with pytest.raises(CausalLeakageError, match="防火墙"):
        scan_warmup_capital_curves(
            dates=list(synth["dates"]) + ["2024-07-01"],
            universe=synth["universe"], slice_weights=synth["slice_weights"],
            signals=synth["signals"], daily_close_marks=synth["daily_close_marks"],
            daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
            daily_futures_marks=synth["daily_futures_marks"],
            daily_spot_index_marks=synth["daily_spot_index_marks"],
        )

    # 负控 2：signals 含 OOF 日期立即拦截
    bad_sig = CandidateSignal(**{**synth["signals"][0].__dict__, "date": "2024-07-01"})
    with pytest.raises(CausalLeakageError, match="防火墙"):
        scan_warmup_capital_curves(
            dates=synth["dates"],
            universe=synth["universe"], slice_weights=synth["slice_weights"],
            signals=list(synth["signals"]) + [bad_sig],
            daily_close_marks=synth["daily_close_marks"],
            daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
            daily_futures_marks=synth["daily_futures_marks"],
            daily_spot_index_marks=synth["daily_spot_index_marks"],
        )

    res = scan_warmup_capital_curves(
        dates=synth["dates"],
        universe=synth["universe"], slice_weights=synth["slice_weights"],
        signals=synth["signals"], daily_close_marks=synth["daily_close_marks"],
        daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
        daily_futures_marks=synth["daily_futures_marks"],
        daily_spot_index_marks=synth["daily_spot_index_marks"],
        slices=MANDATORY_PORTFOLIO_SLICES,
    )
    assert res["passed"] is True
    assert res["max_date"] <= "2024-06-28"
    assert res["oof_days_touched"] == 0
    assert res["trial_budget_consumed"] == 0
    assert res["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert res["max_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert len(res["warmup_dates_sha256"]) == 64
    for s_name in MANDATORY_PORTFOLIO_SLICES:
        ca = res["curve_a_futures_substitution"][s_name]
        cb = res["curve_b_margin_intraday_credit"][s_name]
        assert len(ca["points"]) == len(CURVE_A_DEFAULT_F_FUT_GRID)
        assert len(cb["points"]) == len(CURVE_B_DEFAULT_CREDIT_GRID_RMB)
        assert ca["f_fut_star"] in CURVE_A_DEFAULT_F_FUT_GRID
        assert cb["credit_star_rmb"] in CURVE_B_DEFAULT_CREDIT_GRID_RMB
        assert 0.0 <= ca["sellable_inventory_insufficiency_rate_at_star"] <= 1.0
        assert res["locked_oof_knees_by_slice"][s_name]["f_fut_star"] == ca["f_fut_star"]
        assert res["locked_oof_knees_by_slice"][s_name]["credit_star_rmb"] == cb["credit_star_rmb"]
    assert_zero_security_codes(res)


def test_22_formal_oof_7x4_plus_legacy_matrix_hac_bhfdr_and_trial_ledger_7to8_2to3(tmp_path: Path) -> None:
    """P10-3 + Opus (3)②：7×4+Legacy+100/0 矩阵、60m 主期限锁死与 TrialLedger 只读校验/副本 7->8 & 2->3。"""
    _require_runtime_paths(BOOK_JSON_PATH, XSHE_TRIAL_LEDGER_PATH, XSHG_TRIAL_LEDGER_PATH)
    book_doc = json.loads(BOOK_JSON_PATH.read_text(encoding="utf-8"))
    bm = BookSliceImpactModel(book_doc)
    synth = generate_synthetic_multiday_universe_and_signals(n_days=5, book_model=bm, target_ticket_rmb=30_000.0)

    # 非 60m 主期限与缺短期限必须硬拒
    with pytest.raises(ValueError, match="60m"):
        run_formal_oof_evaluation_matrix(
            dates=synth["dates"], universe=synth["universe"], slice_weights=synth["slice_weights"],
            signals=synth["signals"], daily_close_marks=synth["daily_close_marks"],
            daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
            primary_horizon="5m",
        )
    with pytest.raises(ValueError, match="短期限"):
        run_formal_oof_evaluation_matrix(
            dates=synth["dates"], universe=synth["universe"], slice_weights=synth["slice_weights"],
            signals=synth["signals"], daily_close_marks=synth["daily_close_marks"],
            daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
            horizons_evaluated=("60m",),
        )

    curves = scan_warmup_capital_curves(
        dates=synth["dates"], universe=synth["universe"], slice_weights=synth["slice_weights"],
        signals=synth["signals"], daily_close_marks=synth["daily_close_marks"],
        daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
        daily_futures_marks=synth["daily_futures_marks"],
        daily_spot_index_marks=synth["daily_spot_index_marks"],
    )
    matrix = run_formal_oof_evaluation_matrix(
        dates=synth["dates"], universe=synth["universe"], slice_weights=synth["slice_weights"],
        signals=synth["signals"], daily_close_marks=synth["daily_close_marks"],
        daily_limit_ups=synth["daily_limit_ups"], daily_limit_downs=synth["daily_limit_downs"],
        daily_futures_marks=synth["daily_futures_marks"],
        daily_spot_index_marks=synth["daily_spot_index_marks"],
        intraday_futures_marks=synth["intraday_futures_marks"],
        warmup_curves_receipt=curves,
        include_100_0_diagnostic=True,
        book_model=bm,
    )
    assert matrix["total_arms"] == 42  # 7 * (4 现实架构 + Legacy + 100/0)
    assert matrix["primary_selection_horizon"] == PRIMARY_SELECTION_HORIZON
    assert matrix["oof_days_touched"] == 0
    assert matrix["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert matrix["max_side_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    assert matrix["max_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
    stats = matrix["statistics"]
    assert stats["multiple_testing_family_size"] == 28
    assert stats["is_oof_verdict"] is False
    for k, st in stats["per_arm_stats"].items():
        assert 0.0 <= st["bh_fdr_q_value"] <= 1.0
        assert "hlz_z_ge_3" in st["pure_t0_hac"]
        assert st["delta_vs_legacy_pure_t0_hac"] is not None, f"{k} 缺失 vs Legacy 配对 HAC"
    assert sum(v["legacy_confirmed_wakeup_filled"] for v in stats["d3_wakeup_rescue_summary"].values()) == 0
    assert sum(v["arch4_confirmed_wakeup_filled"] for v in stats["d3_wakeup_rescue_summary"].values()) > 0
    assert sum(v["legacy_unilateral_filled"] for v in stats["d3_wakeup_rescue_summary"].values()) == 0
    assert sum(v["arch4_unilateral_filled"] for v in stats["d3_wakeup_rescue_summary"].values()) > 0
    assert_zero_security_codes(matrix)

    # 只读核验真实生产 TrialLedger 底数 == 7/2
    pre = verify_inherited_trial_ledgers(XSHE_TRIAL_LEDGER_PATH, XSHG_TRIAL_LEDGER_PATH, expected_xshe=7, expected_xshg=2)
    assert pre["xshe_pre_trial_count"] == 7
    assert pre["xshg_pre_trial_count"] == 2
    with pytest.raises(ValueError, match="底数不符"):
        verify_inherited_trial_ledgers(XSHE_TRIAL_LEDGER_PATH, XSHG_TRIAL_LEDGER_PATH, expected_xshe=6, expected_xshg=2)

    # 仅在 tmp_path 副本上验证唯一一次 7->8 / 2->3 递增，绝不碰生产文件
    cp_sz = tmp_path / "trial_ledger_xshe_copy.json"
    cp_sh = tmp_path / "trial_ledger_xshg_copy.json"
    shutil.copy2(XSHE_TRIAL_LEDGER_PATH, cp_sz)
    shutil.copy2(XSHG_TRIAL_LEDGER_PATH, cp_sh)
    sim_oof_dates = ["2024-07-01", "2024-07-02", "2024-07-03", "2024-07-04", "2024-07-05"]
    hac_sz = paired_daily_hac(sim_oof_dates, [0.0] * 5, [1.2, 0.8, 1.5, 0.9, 1.1], lag=2)
    hac_sh = paired_daily_hac(sim_oof_dates, [0.0] * 5, [0.4, 0.2, 0.6, 0.3, 0.5], lag=2)
    with pytest.raises(ValueError, match="60m"):
        record_wave3_joint_oof_trial_ledgers(
            xshe_ledger_path=cp_sz, xshg_ledger_path=cp_sh,
            wave_id="w3_test", hypothesis_family="w3_joint_oof_test",
            oof_dates=sim_oof_dates, xshe_neutral_hac=hac_sz, xshg_neutral_hac=hac_sh,
            primary_horizon="5m", dry_run=True,
        )
    dry = record_wave3_joint_oof_trial_ledgers(
        xshe_ledger_path=cp_sz, xshg_ledger_path=cp_sh,
        wave_id="w3_test", hypothesis_family="w3_joint_oof_test",
        oof_dates=sim_oof_dates, xshe_neutral_hac=hac_sz, xshg_neutral_hac=hac_sh,
        dry_run=True,
    )
    assert dry["would_increment_to"] == {"XSHE": 8, "XSHG": 3}
    assert json.loads(cp_sz.read_text(encoding="utf-8"))["trial_count"] == 7
    live = record_wave3_joint_oof_trial_ledgers(
        xshe_ledger_path=cp_sz, xshg_ledger_path=cp_sh,
        wave_id="w3_test", hypothesis_family="w3_joint_oof_test",
        oof_dates=sim_oof_dates, xshe_neutral_hac=hac_sz, xshg_neutral_hac=hac_sh,
        dry_run=False,
    )
    assert live["post_trial_counts"] == {"XSHE": 8, "XSHG": 3}
    assert json.loads(cp_sz.read_text(encoding="utf-8"))["trial_count"] == 8
    assert json.loads(cp_sh.read_text(encoding="utf-8"))["trial_count"] == 3


def test_23_four_mode_10000_event_ten_term_conservation_fuzzing() -> None:
    """四种核心模式各 >= 10,000 事件十项权益守恒与三桶 MTM/费用对账 fuzzing。"""
    r_strict = track_d_cli.run_random_conservation_fuzz(n_events=10_000, seed=20261223)
    r_locked = track_d_cli.run_random_conservation_fuzz(
        n_events=10_000, seed=20261224, sell_first_mode=SELL_FIRST_MODE_LOCKED_NO_RELAY,
    )
    r_margin = track_d_cli.run_random_conservation_fuzz(
        n_events=10_000, seed=20261226, sell_first_mode=SELL_FIRST_MODE_STRICT,
        intraday_margin_credit_rmb=30_000_000.0, overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
    )
    r_hedge = track_d_cli.run_random_conservation_fuzz(
        n_events=10_000, seed=20261227, sell_first_mode=SELL_FIRST_MODE_STRICT,
        allow_intraday_futures_hedge=True,
    )
    for label, r in (
        ("strict", r_strict),
        ("locked", r_locked),
        ("margin", r_margin),
        ("hedge", r_hedge),
    ):
        assert r["passed"] is True, f"{label} fuzz 未通过: {r}"
        assert r["actual_events"] >= 10_000
        assert r["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
        assert r["fsum_audit_max_diff_rmb"] < EQUITY_CONSERVATION_TOL_RMB
        assert r["by_side_fee_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
        assert r["mtm_bucket_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
        assert r["min_free_cash_rmb"] >= 0.0

    assert r_margin["margin_funded_buys_count"] > 0
    assert r_margin["overnight_margin_carry_events"] > 0
    assert r_margin["cum_margin_interest_rmb"] > 0.0
    assert r_hedge["dynamic_hedge_trades_count"] > 0
    assert r_hedge["dynamic_hedge_fees_rmb"] > 0.0
    assert r_hedge["dynamic_hedge_slippage_rmb"] > 0.0


def test_24_cli_scan_warmup_curves_and_formal_matrix_end_to_end(tmp_path: Path) -> None:
    _require_runtime_paths(CONTRACTS_PATH, BOOK_JSON_PATH, EVENTS_JSON_PATH, CLOCK_JSON_PATH, XSHE_TRIAL_LEDGER_PATH, XSHG_TRIAL_LEDGER_PATH)
    out_dir = tmp_path / "cli_v3_out"
    assert track_d_cli.main([
        "validate-contracts",
        "--contracts-json", str(CONTRACTS_PATH),
        "--book-json", str(BOOK_JSON_PATH),
        "--events-json", str(EVENTS_JSON_PATH),
        "--clock-json", str(CLOCK_JSON_PATH),
        "--xshe-trial-ledger", str(XSHE_TRIAL_LEDGER_PATH),
        "--xshg-trial-ledger", str(XSHG_TRIAL_LEDGER_PATH),
        "--work-dir", str(out_dir),
    ]) == 0
    assert track_d_cli.main([
        "scan-warmup-curves",
        "--out-dir", str(out_dir),
        "--book-json", str(BOOK_JSON_PATH),
        "--events-json", str(EVENTS_JSON_PATH),
        "--clock-json", str(CLOCK_JSON_PATH),
        "--n-synthetic-days", "4",
    ]) == 0
    assert track_d_cli.main([
        "run-formal-matrix",
        "--out-dir", str(out_dir),
        "--book-json", str(BOOK_JSON_PATH),
        "--events-json", str(EVENTS_JSON_PATH),
        "--clock-json", str(CLOCK_JSON_PATH),
        "--warmup-curves-json", str(out_dir / "warmup_capital_curves_receipt.json"),
        "--n-synthetic-days", "4",
        "--include-100-0-diagnostic",
    ]) == 0
    sums_text = (out_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").strip().splitlines()
    assert len(sums_text) == 3
    for line in sums_text:
        digest, name = line.split("  ", 1)
        p = out_dir / name
        assert file_sha256(p) == digest
        assert_zero_security_codes(json.loads(p.read_text(encoding="utf-8")))
