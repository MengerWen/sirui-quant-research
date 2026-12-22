from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.ml.baseline_fill_rules import CLOSE_AM, CLOSE_PM, MINUTE, OPEN_AM, OPEN_PM, SECOND
from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import (
    BookDepthTable,
    CausalLeakageError,
    SignalEvent,
    StagnationCircuitBreakerError,
    T1StockInventory,
    TrialLedger,
    assert_causal_invariance,
    assert_three_timestamp_causality,
    compare_dual_anchor_reports,
    compute_clean_label,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    paired_daily_hac,
    size_compromise_100k_order,
)
from research.t0_eval_fixture.execution import FEE_BP, Quote


def _business_oof_days(count: int) -> tuple[str, ...]:
    bdays = pd.bdate_range("2024-07-01", "2025-09-30")
    return tuple(d.strftime("%Y-%m-%d") for d in bdays[:count])


def test_three_timestamp_causality_hard_assertions():
    t0 = OPEN_AM + 5 * MINUTE
    assert_three_timestamp_causality(
        max_feature_available_at_ns=t0,
        decision_at_ns=t0,
        exec_window_start_ns=t0 + 1,
        exec_window_end_ns=t0 + MINUTE,
        exit_decision_at_ns=CLOSE_AM,
    )

    # 1) max_feature_available_at_ns > decision_at_ns (晚 1 纳秒必挂)
    with pytest.raises(CausalLeakageError, match="特征可用时戳晚于决策时点"):
        assert_three_timestamp_causality(t0 + 1, t0, t0 + 1, t0 + MINUTE, CLOSE_AM)

    # 2) exec_window_start_ns == decision_at_ns (窗口起点等于决策时点，同窗均价前视必挂)
    with pytest.raises(CausalLeakageError, match="执行窗口起点未严格晚于决策时点"):
        assert_three_timestamp_causality(t0, t0, t0, t0 + MINUTE, CLOSE_AM)

    # 3) exec_window_start_ns > exec_window_end_ns
    with pytest.raises(CausalLeakageError, match="执行窗口起止时间倒置"):
        assert_three_timestamp_causality(t0, t0, t0 + MINUTE, t0 + 10 * SECOND, CLOSE_AM)

    # 4) exec_window_end_ns >= exit_decision_at_ns
    with pytest.raises(CausalLeakageError, match="退出决策时点未严格晚于建仓执行窗口终点"):
        assert_three_timestamp_causality(t0, t0, t0 + 1, CLOSE_AM, CLOSE_AM)

    # 5) 浮点时间戳拒绝静默截断
    with pytest.raises(CausalLeakageError):
        assert_three_timestamp_causality(float(t0), t0, t0 + 1, t0 + MINUTE, CLOSE_AM)


def test_causal_invariance_truncation_and_1tick_poison_negative_control():
    t_decision = OPEN_AM + 5 * MINUTE
    market_df = pd.DataFrame({
        "available_at_ns": np.array(
            [
                t_decision - 6 * SECOND,
                t_decision - 3 * SECOND,
                t_decision,
                t_decision,
                t_decision + 1,  # 严格晚 1 tick (1 ns) 的未来行情
                t_decision + 3 * SECOND,
            ],
            dtype=np.int64,
        ),
        "stock_idx": np.array([0, 1, 0, 1, 0, 1], dtype=np.int64),
        "mid_px": np.array([10.00, 20.00, 10.04, 19.96, 10.80, 18.50], dtype=np.float64),
        "imbalance": np.array([0.10, -0.20, 0.35, -0.40, 0.99, -0.95], dtype=np.float64),
    })

    def clean_causal_predictor(df: pd.DataFrame, cut_ns: int) -> np.ndarray:
        sub = df.loc[df["available_at_ns"] <= cut_ns]
        out = np.zeros(2, dtype=np.float64)
        for s_id in (0, 1):
            rows = sub.loc[sub["stock_idx"] == s_id]
            out[s_id] = float(rows["imbalance"].iloc[-1] * 100.0 + (rows["mid_px"].iloc[-1] - rows["mid_px"].iloc[0]))
        return out

    receipt = assert_causal_invariance(clean_causal_predictor, market_df, t_decision)
    assert receipt["passed"] is True
    assert receipt["max_abs_diff_truncation"] == 0.0
    assert receipt["max_abs_diff_perturbation"] == 0.0
    assert receipt["poison_1tick_negative_control_caught"] is True
    assert receipt["kernel_sha256"] == eval_kernel_sha256()

    # 故意注入 1 tick (t_decision + 1 ns) 未来信息的泄漏预测器必须直接抛 CausalLeakageError
    def leaky_1tick_predictor(df: pd.DataFrame, cut_ns: int) -> np.ndarray:
        sub = df.loc[df["available_at_ns"] <= cut_ns + 1]
        out = np.zeros(2, dtype=np.float64)
        for s_id in (0, 1):
            rows = sub.loc[sub["stock_idx"] == s_id]
            out[s_id] = float(rows["mid_px"].iloc[-1])
        return out

    with pytest.raises(CausalLeakageError):
        assert_causal_invariance(leaky_1tick_predictor, market_df, t_decision)

    # 无未来样本的空截断输入必须拒绝假通过
    only_past = market_df.loc[market_df["available_at_ns"] <= t_decision].reset_index(drop=True)
    with pytest.raises(CausalLeakageError, match="未来样本"):
        assert_causal_invariance(clean_causal_predictor, only_past, t_decision)


def test_compute_clean_label_zero_spread_contamination_f5_and_prior20d_vol():
    days = [f"2024-06-{d:02d}" for d in (3, 4, 5, 6, 7, 11)]
    n_per_day = 12
    dates = np.repeat(days, n_per_day)
    n = len(dates)
    rng = np.random.default_rng(123)

    mid_in = np.full(n, 10.0)
    mid_out = 10.0 * (1.0 + rng.normal(0.0, 0.008, size=n))
    ind = np.tile(["IND_A", "IND_A", "IND_A", "IND_B", "IND_B", "IND_B"] * 2, len(days))
    log_mcap = np.tile(np.linspace(9.0, 11.0, n_per_day), len(days))

    # 窄价差 (2 bp) vs 宽价差 (120 bp)，中间价完全相同
    res_narrow = compute_clean_label(
        dates=dates,
        entry_bid1=mid_in - 0.001,
        entry_ask1=mid_in + 0.001,
        exit_bid1=mid_out - 0.001,
        exit_ask1=mid_out + 0.001,
        industry_codes=ind,
        log_mcap=log_mcap,
        slot_keys=np.full(n, "09:35"),
    )
    res_wide = compute_clean_label(
        dates=dates,
        entry_bid1=mid_in - 0.06,
        entry_ask1=mid_in + 0.06,
        exit_bid1=mid_out - 0.06,
        exit_ask1=mid_out + 0.06,
        industry_codes=ind,
        log_mcap=log_mcap,
        slot_keys=np.full(n, "09:35"),
    )
    np.testing.assert_allclose(res_narrow.standardized_label, res_wide.standardized_label, rtol=0, atol=1e-12)
    assert np.isfinite(res_narrow.standardized_label).all()

    # 传入价差或税费参数必须硬拒绝
    with pytest.raises(ValueError, match="严禁把盘口价差"):
        compute_clean_label(
            dates=dates,
            entry_bid1=mid_in - 0.01,
            entry_ask1=mid_in + 0.01,
            exit_bid1=mid_out - 0.01,
            exit_ask1=mid_out + 0.01,
            spread_bp=5.0,
        )

    # 验证退出跌停锁死走 F5 跨日顺延清算（零 NaN 幸存者偏差）且未成熟 F5 样本不污染次日事前波动率分母
    exit_b_ok = np.ones(n, dtype=bool)
    f5_px = np.full(n, np.nan)
    f5_mat = np.asarray(dates.copy(), dtype=object)
    # 第 0 日第 0 只股票在退出时刻跌停锁死，顺延至 2024-06-07 才在 8.50 元开板成交
    exit_b_ok[0] = False
    f5_px[0] = 8.50
    f5_mat[0] = "2024-06-07"

    res_f5 = compute_clean_label(
        dates=dates,
        entry_bid1=mid_in - 0.01,
        entry_ask1=mid_in + 0.01,
        exit_bid1=mid_out - 0.01,
        exit_ask1=mid_out + 0.01,
        exit_bid_ok=exit_b_ok,
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        slot_keys=np.full(n, "09:35"),
    )
    assert res_f5.f5_deferred[0] and res_f5.maturity_dates[0] == "2024-06-07"
    assert res_f5.gross_clean_bp[0] == pytest.approx(-1500.0)
    assert np.isfinite(res_f5.standardized_label).all()

    # 篡改尚未在 2024-06-04 成熟的样本 0 的未来开板价 (8.50 -> 5.00)，2024-06-04 当日的事前波动率分母不受任何影响
    f5_px_alt = f5_px.copy()
    f5_px_alt[0] = 5.00
    res_f5_alt = compute_clean_label(
        dates=dates,
        entry_bid1=mid_in - 0.01,
        entry_ask1=mid_in + 0.01,
        exit_bid1=mid_out - 0.01,
        exit_ask1=mid_out + 0.01,
        exit_bid_ok=exit_b_ok,
        f5_settlement_prices=f5_px_alt,
        f5_maturity_dates=f5_mat,
        slot_keys=np.full(n, "09:35"),
    )
    day2_mask = dates == "2024-06-04"
    np.testing.assert_array_equal(
        res_f5.hist20d_slot_vol_bp[day2_mask],
        res_f5_alt.hist20d_slot_vol_bp[day2_mask],
    )


def test_star_688_200_plus_1_lot_rounding_odd_lot_unlock_and_20k_skip():
    # 1) 科创板 688：200 股起 + 1 股递增（非 100 整数倍精确保留）
    inv_star = T1StockInventory(sellable_shares=5000, buy_quota_rmb=100_000.0)
    shares, notional, reason = size_compromise_100k_order(
        board="688",
        side="buy",
        ref_price=37.0,
        prior_20d_3m_turnover_median_rmb=2_000_000.0,  # 10% = 200,000 > 100,000
        inventory=inv_star,
    )
    assert shares == 2702 and reason == "ok"
    assert notional == pytest.approx(2702 * 37.0)

    # 2) 科创板买侧不足 200 股（高价股 600 元/股，10 万元仅够 166 股 < 200 股）严格跳过
    sh_low, not_low, r_low = size_compromise_100k_order(
        board="688",
        side="buy",
        ref_price=600.0,
        prior_20d_3m_turnover_median_rmb=5_000_000.0,
        inventory=inv_star,
    )
    assert sh_low == 0 and not_low == 0.0 and r_low == "below_star_200_min_lot"

    # 3) 科创板卖侧零股一次性解锁：底仓仅剩 150 股 (<200)，股价 160 元 (24,000 >= 20,000) -> 允许一次性全卖 150 股
    inv_star_odd = T1StockInventory(sellable_shares=150, buy_quota_rmb=100_000.0)
    sh_odd, not_odd, r_odd = size_compromise_100k_order(
        board="688",
        side="sell",
        ref_price=160.0,
        prior_20d_3m_turnover_median_rmb=5_000_000.0,
        inventory=inv_star_odd,
    )
    assert sh_odd == 150 and not_odd == pytest.approx(24_000.0) and r_odd == "ok"

    # 4) 主板/创业板买侧 100 股整手取整：2702 股裁剪为 2700 股
    sh_main, _, r_main = size_compromise_100k_order(
        board="60",
        side="buy",
        ref_price=37.0,
        prior_20d_3m_turnover_median_rmb=2_000_000.0,
        inventory=T1StockInventory(sellable_shares=5000, buy_quota_rmb=100_000.0),
    )
    assert sh_main == 2700 and r_main == "ok"

    # 5) 主板/创业板卖侧零股解锁 vs 部分卖出整手裁剪
    # 5a) 剩余老股 537 股可一次性全清 -> 解锁全部 537 股
    sh_m_odd, _, _ = size_compromise_100k_order(
        board="300",
        side="sell",
        ref_price=50.0,
        prior_20d_3m_turnover_median_rmb=5_000_000.0,
        inventory=T1StockInventory(sellable_shares=537, buy_quota_rmb=100_000.0),
    )
    assert sh_m_odd == 537
    # 5b) 剩余老股 3037 股，但 10 万元上限仅够 2000 股（非全清）-> 必须按 100 股整手取 2000 股
    sh_m_part, _, _ = size_compromise_100k_order(
        board="300",
        side="sell",
        ref_price=49.0,  # 100,000 / 49 = 2040.8 -> 2000 股
        prior_20d_3m_turnover_median_rmb=5_000_000.0,
        inventory=T1StockInventory(sellable_shares=3037, buy_quota_rmb=100_000.0),
    )
    assert sh_m_part == 2000

    # 6) 裁剪前 >= 20,000 元（事前流动性上限 21,000 元），但按 100 股整手取整后仅 15,000 元 (< 20,000 元) -> 必须跳过
    sh_skip, not_skip, r_skip = size_compromise_100k_order(
        board="00",
        side="buy",
        ref_price=150.0,
        prior_20d_3m_turnover_median_rmb=210_000.0,  # 10% = 21,000 -> 140股 -> 整手100股 = 15,000 < 20,000
        inventory=T1StockInventory(sellable_shares=1000, buy_quota_rmb=100_000.0),
    )
    assert sh_skip == 0 and not_skip == 0.0 and r_skip == "below_20k_after_lot_rounding"


def test_dual_anchor_no_volume_entry_lock_zero_fill_f5_mutex_and_stage0_book():
    oof_days = ("2024-07-01", "2024-07-02", "2024-07-03")
    # 构造原生 Stage0 book.json 结构（含 scale=1e6 充分统计量）
    stage0_book = {
        "cutoffs": ["09:35", "10:00", "11:30", "13:30", "14:57"],
        "q_yuan": [50_000, 100_000, 200_000, 500_000, 1_000_000],
        "scale": 1_000_000,
        "groups": {
            f"{mkt_b}.csi500": {
                "columns": [
                    "book.valid",
                    "book.half_spread",
                    "buy.count.1",
                    "buy.cost.1",
                    "sell.count.1",
                    "sell.cost.1",
                ],
                # half_spread = 5.0 bp, 100k impact from mid = 7.5 bp -> 相对一档附加深度垫 c_book_100k = 2.5 bp/腿
                "values": [[100, 500_000_000, 100, 750_000_000, 100, 750_000_000]] * 5,
            }
            for mkt_b in ("XSHG.main", "XSHG.star", "XSHE.main", "XSHE.chinext")
        },
    }
    book_depth = BookDepthTable.from_stage0_book_json(stage0_book)
    assert book_depth.lookup_bp("00", OPEN_AM + 5 * MINUTE, "buy") == pytest.approx(2.5)

    t0 = OPEN_AM + 5 * MINUTE
    t1 = OPEN_AM + 10 * MINUTE
    t_pm = OPEN_PM + 30 * MINUTE

    events = [
        # Case A: 入场一字涨停锁死 (ask1 == 0) -> 双锚严格记 0 仓位 0 盈亏，禁中价白嫖，且不占互斥锁
        SignalEvent(
            date="2024-07-01",
            code="000001",
            side="buy",
            score=9.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=11.00,
            pre_ask1=0.0,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=11.00,
            entry_1m_volume=1000.0,
            exit_1m_vwap=11.50,
            exit_1m_volume=1000.0,
            exit_bid1=11.50,
            exit_ask1=11.52,
        ),
        # Case B: 事前盘口存在但下一 1 分钟真实成交量 == 0 -> neutral_vwap 严格记 0 仓位 0 盈亏
        SignalEvent(
            date="2024-07-01",
            code="688001",
            side="buy",
            score=8.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=49.95,
            pre_ask1=50.05,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=0.0,
            entry_1m_volume=0.0,
            exit_1m_vwap=51.00,
            exit_1m_volume=5000.0,
            exit_bid1=50.95,
            exit_ask1=51.05,
        ),
        # Case C: 300001 在 Day1 09:35 正常建仓，但 11:30 退出时跌停锁死 (exit_bid1==0, exit_1m_volume==0)，
        # 走 F5 跨日顺延至 Day3 (2024-07-03 10:00) 以 9.20 平仓
        SignalEvent(
            date="2024-07-01",
            code="300001",
            side="buy",
            score=7.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=9.99,
            pre_ask1=10.01,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=10.00,
            entry_1m_volume=20_000.0,
            exit_1m_vwap=0.0,
            exit_1m_volume=0.0,
            exit_1m_locked=True,
            exit_bid1=0.0,
            exit_ask1=9.00,
            f5_exit_price=9.20,
            f5_exit_date="2024-07-03",
            f5_exit_clock_ns=OPEN_AM + 30 * MINUTE,
        ),
        # Case D1: 300001 在同日 09:40 重复触发 -> 因 [t_entry, t_actual_exit] 在途互斥锁被拦截
        SignalEvent(
            date="2024-07-01",
            code="300001",
            side="buy",
            score=6.5,
            max_feature_available_at_ns=t1,
            decision_at_ns=t1,
            exec_window_start_ns=t1 + 1,
            exec_window_end_ns=t1 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=9.99,
            pre_ask1=10.01,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=10.00,
            entry_1m_volume=20_000.0,
            exit_1m_vwap=10.20,
            exit_1m_volume=20_000.0,
            exit_bid1=10.19,
            exit_ask1=10.21,
        ),
        # Case D2: 300001 在次日 Day2 (2024-07-02 09:35) 再次触发 -> 因 F5 跨日顺延尚未在 Day3 10:00 平仓，继续被互斥锁拦截！
        SignalEvent(
            date="2024-07-02",
            code="300001",
            side="buy",
            score=6.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=9.10,
            pre_ask1=9.12,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=9.11,
            entry_1m_volume=20_000.0,
            exit_1m_vwap=9.30,
            exit_1m_volume=20_000.0,
            exit_bid1=9.29,
            exit_ask1=9.31,
        ),
        # Case E: 300001 在 Day3 下午 13:30 (> Day3 10:00 F5 实际平仓时刻) 触发 -> 互斥锁已释放，正常开仓！
        SignalEvent(
            date="2024-07-03",
            code="300001",
            side="buy",
            score=6.0,
            max_feature_available_at_ns=t_pm,
            decision_at_ns=t_pm,
            exec_window_start_ns=t_pm + 1,
            exec_window_end_ns=t_pm + MINUTE,
            exit_decision_at_ns=CLOSE_PM - 2 * MINUTE,
            pre_bid1=9.99,
            pre_ask1=10.01,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=10.00,
            entry_1m_volume=20_000.0,
            exit_1m_vwap=10.30,
            exit_1m_volume=20_000.0,
            exit_bid1=10.29,
            exit_ask1=10.31,
        ),
    ]

    rep_unit = evaluate_dual_anchor(
        events,
        oof_dates=oof_days,
        book_depth=book_depth,
        position_mode="stage2_unit",
    )
    doc_unit = rep_unit.to_dict()
    assert doc_unit["kernel_sha256"] == eval_kernel_sha256()
    assert doc_unit["database_queries"] == 0
    assert_zero_security_codes(doc_unit)

    nv = rep_unit.neutral_vwap
    assert nv.blocked_entry_lock_count == 1  # 000001 ask1==0
    assert nv.blocked_no_volume_count == 1   # 688001 volume==0
    assert nv.blocked_overlap_count == 2     # 300001 Day1 09:40 & Day2 09:35
    assert nv.f5_deferred_count == 1         # 300001 Day1->Day3 F5
    assert nv.filled_trades == 2             # 300001 Day1 09:35 + Day3 13:30
    assert set(nv.by_board) == {"60", "688", "00", "300"}
    assert set(nv.by_side) == {"buy", "sell"}
    assert nv.waist_80pct is not None
    # Day 3 唯一成交：VWAP 10.00 -> 10.30 (+300 bp) - 6.8 bp - 0.5*(20 bp 全价差) = 283.2 bp
    assert nv.daily_net_bp[2] == pytest.approx(300.0 - FEE_BP - 10.0)
    assert nv.besm is not None

    pt = rep_unit.pessimistic_touch
    assert pt.blocked_entry_lock_count == 1
    assert pt.blocked_overlap_count == 2
    assert pt.f5_deferred_count == 1
    # Day 3 300001 悲观锚点：Ask1=10.01 买 -> Bid1=10.29 卖，扣 6.8bp 再扣进出双腿 c_book_100k (2.5 + 2.5 = 5.0bp)
    expected_pt_d3 = (10.29 / 10.01 - 1.0) * 1e4 - FEE_BP - 5.0
    assert pt.daily_net_bp[2] == pytest.approx(expected_pt_d3)

    # 同步测试 stage3_100k_compromise 模式下的 T+1 老股底仓不因日内买入而虚增可卖余额
    t1_inv = {("2024-07-03", "600000"): T1StockInventory(sellable_shares=0, buy_quota_rmb=100_000.0)}
    t1_events = [
        SignalEvent(
            date="2024-07-03",
            code="600000",
            side="buy",
            score=5.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=OPEN_AM + 20 * MINUTE,
            pre_bid1=9.99,
            pre_ask1=10.00,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=10.00,
            entry_1m_volume=50_000.0,
            exit_1m_vwap=10.10,
            exit_1m_volume=50_000.0,
            exit_bid1=10.09,
            exit_ask1=10.11,
        ),
        # 下午企图卖出今日刚买的仓位（初始老股底仓为 0）-> 必须因 T+1 无可卖老股而记 0 成交！
        SignalEvent(
            date="2024-07-03",
            code="600000",
            side="sell",
            score=5.0,
            max_feature_available_at_ns=t_pm,
            decision_at_ns=t_pm,
            exec_window_start_ns=t_pm + 1,
            exec_window_end_ns=t_pm + MINUTE,
            exit_decision_at_ns=CLOSE_PM - 2 * MINUTE,
            pre_bid1=10.10,
            pre_ask1=10.12,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=10.10,
            entry_1m_volume=50_000.0,
            exit_1m_vwap=10.00,
            exit_1m_volume=50_000.0,
            exit_bid1=9.99,
            exit_ask1=10.01,
        ),
    ]
    rep_100k = evaluate_dual_anchor(
        t1_events,
        oof_dates=oof_days,
        book_depth=book_depth,
        position_mode="stage3_100k_compromise",
        initial_inventories=t1_inv,
    )
    assert rep_100k.neutral_vwap.by_side["buy"]["filled_trades"] == 1
    assert rep_100k.neutral_vwap.by_side["sell"]["filled_trades"] == 0
    assert rep_100k.neutral_vwap.total_notional_rmb == pytest.approx(100_000.0)


def test_n308_daily_clustered_hac_blocks_trade_pooling_and_trial_ledger_circuit_breaker(tmp_path: Path):
    oof_308 = _business_oof_days(308)
    assert len(oof_308) == 308

    rng = np.random.default_rng(20261222)
    base_308 = rng.normal(0.0, 4.0, size=308)
    cand_308 = base_308 + 2.5 + rng.normal(0.0, 1.5, size=308)
    hac_ok = paired_daily_hac(oof_308, base_308, cand_308, lag=5)
    assert hac_ok["n_days"] == 308 and hac_ok["lag"] == 5
    assert hac_ok["ci95_low_bp"] > 0.0 and hac_ok["ci95_crosses_zero"] is False

    # 严禁笔数直池化：传入含重复交易日的多笔交易数组必抛 ValueError
    pooled_dates = np.repeat(oof_308[:50], 10)
    with pytest.raises(ValueError, match="严禁将多笔日内交易直接池化"):
        paired_daily_hac(pooled_dates, np.zeros(500), np.ones(500))

    # 严禁非 OOF 预热日 (< 2024-07-01) 或 > 308 日混入
    with pytest.raises(ValueError, match="非折外预热交易日"):
        paired_daily_hac(("2024-06-28", "2024-07-01"), [0.0, 0.0], [1.0, 1.0])

    # 验证深市 trial_ledger.json 诚实继承 initial_inherited_trials == 3 (初始 trial_count == 3)
    with pytest.raises(ValueError, match="至少 3 次"):
        TrialLedger(tmp_path / "bad_xshe.json", market="XSHE", initial_inherited_trials=2)

    ledger_path = tmp_path / "trial_ledger.json"
    ledger = TrialLedger(ledger_path, market="XSHE")
    assert ledger.initial_inherited_trials == 3
    assert ledger.trial_count == 3
    assert ledger.stagnation_circuit_breaker is False

    # 同假说族第 1 波 95% 区间下限 <= 0：streak=1，尚未熔断，trial_count=4
    no_gain_1 = paired_daily_hac(oof_308, base_308, base_308 + rng.normal(0.05, 3.0, size=308))
    assert no_gain_1["ci95_low_bp"] <= 0.0
    e1 = ledger.record_wave(wave_id="wave1_a", hypothesis_family="fam_sell_3s", neutral_hac=no_gain_1)
    assert ledger.trial_count == 4
    assert e1["family_consecutive_nonpositive_waves"] == 1
    assert ledger.stagnation_circuit_breaker is False

    # 同假说族第 2 波 95% 区间下限仍 <= 0：streak=2，自动置位 stagnation_circuit_breaker == True，trial_count=5
    no_gain_2 = paired_daily_hac(oof_308, base_308, base_308 + rng.normal(-0.10, 3.0, size=308))
    assert no_gain_2["ci95_low_bp"] <= 0.0
    e2 = ledger.record_wave(wave_id="wave1_b", hypothesis_family="fam_sell_3s", neutral_hac=no_gain_2)
    assert ledger.trial_count == 5
    assert e2["family_consecutive_nonpositive_waves"] == 2
    assert ledger.stagnation_circuit_breaker is True
    assert "fam_sell_3s" in ledger.tripped_families

    # 已熔断假说族试图继续提交第 3 波微调 -> 立即抛 StagnationCircuitBreakerError
    with pytest.raises(StagnationCircuitBreakerError):
        ledger.record_wave(wave_id="wave1_c", hypothesis_family="fam_sell_3s", neutral_hac=hac_ok)

    # 重新从磁盘加载持久化 trial_ledger.json 验证状态无损且零证券代码
    reloaded = TrialLedger(ledger_path, market="XSHE")
    assert reloaded.trial_count == 5
    assert reloaded.stagnation_circuit_breaker is True
    raw_doc = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert_zero_security_codes(raw_doc)


def test_f5_quote_tape_integration_and_paired_report_comparison():
    oof_days = ("2024-07-01", "2024-07-02")
    book_depth = BookDepthTable.from_mapping({"00": {"09:35": 1.5, "11:30": 1.5}})
    t0 = OPEN_AM + 5 * MINUTE
    # 构造真实 Quote 序列：11:30 跌停无买盘 (bid=0)，午后 13:00 开板于 bid=9.40, ask=9.42 (整 60 秒成交完)
    quotes = {
        "000002": [
            Quote("2024-07-01", CLOSE_AM - SECOND, CLOSE_AM - SECOND, 0.0, 9.00, 0.0, 1000.0, 9.00),
            Quote("2024-07-01", OPEN_PM, OPEN_PM, 9.40, 9.42, 5000.0, 5000.0, 9.41),
        ]
    }
    ev_base = [
        SignalEvent(
            date="2024-07-01",
            code="000002",
            side="buy",
            score=1.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM - SECOND,
            pre_bid1=9.99,
            pre_ask1=10.01,
            prior_20d_3m_turnover_median_rmb=3_000_000.0,
            entry_1m_vwap=10.00,
            entry_1m_volume=10_000.0,
            exit_1m_vwap=0.0,
            exit_1m_volume=0.0,
            exit_1m_locked=True,
            exit_bid1=0.0,
            exit_ask1=9.00,
        )
    ]
    r_base = evaluate_dual_anchor(ev_base, oof_dates=oof_days, book_depth=book_depth, f5_quotes_by_code=quotes)
    r_cand = evaluate_dual_anchor([], oof_dates=oof_days, book_depth=book_depth)
    assert r_base.neutral_vwap.f5_deferred_count == 1
    assert r_base.neutral_vwap.daily_net_bp[0] == pytest.approx(-600.0 - FEE_BP - 10.0)
    comp = compare_dual_anchor_reports(r_base, r_cand)
    assert comp["neutral_vwap_delta"]["mean_delta_bp"] > 0.0
