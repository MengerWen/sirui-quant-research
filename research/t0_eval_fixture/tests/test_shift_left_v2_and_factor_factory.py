from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd
import pytest

from algobench.ml.baseline_fill_rules import CLOSE_AM, MINUTE, OPEN_AM, SECOND
from research.t0_eval_fixture.eval_kernel import (
    AsymmetricBaselineError,
    BookDepthTable,
    CausalLeakageError,
    CrossSectionalVolMisuseError,
    DilutionParadoxError,
    SignalEvent,
    TrialLedger,
    assert_symmetric_arm_gating,
    compare_dual_anchor_reports,
    compute_clean_label,
    compute_stock_ex_ante_vol_bp,
    evaluate_dual_anchor,
    restore_stock_net_edge_bp,
)
from research.t0_eval_fixture.factor_factory import (
    FactorScreenLedger,
    evaluate_orthogonal_factor_batch,
)


def _oof_days(n: int) -> tuple[str, ...]:
    return tuple(d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-07-01", "2025-09-30")[:n])


def test_dilution_paradox_prevented_by_daily_total_net_bp_and_ledger_guard(tmp_path: Path):
    """复现并根治边际稀释悖论：
    基线在 09:35 仅做 1 笔 +25 bp；全天新方案保留该 +25 bp 并在盘中新增 5 笔各赚 +14 bp 的优质交易（日总净赚由 +25 暴增至 +95 bp）。
    旧单笔均值 daily_net_bp 误判为 -9.17 bp；新 daily_total_net_bp 准确给出 +70.0 bp 净增益，且 TrialLedger 硬拦截单笔均值登记。
    """
    days = _oof_days(20)
    book = BookDepthTable.from_mapping({"300": {"09:35": 1.0, "10:15": 1.0, "11:30": 1.0}})
    t0 = OPEN_AM + 5 * MINUTE

    base_events: list[SignalEvent] = []
    cand_events: list[SignalEvent] = []
    for d in days:
        # 09:35 尖峰单：买一 9.995, 卖一 10.005, 下一 3s 快照 Ask1=10.005 -> 出场 Bid1=10.0408 (~+35.8bp 毛 - 6.8 - 2.0 = +27bp)
        ev_open = SignalEvent(
            date=d,
            code="300001",
            side="buy",
            score=9.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 3 * SECOND,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=9.995,
            pre_ask1=10.005,
            next_snap_avail_ns=t0 + 3 * SECOND,
            next_snap_bid1=9.995,
            next_snap_ask1=10.005,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            entry_1m_vwap=10.025,  # 1m VWAP 已因头 30s 上涨踏空了 +20bp！
            entry_1m_volume=20_000.0,
            exit_1m_vwap=10.041,
            exit_1m_volume=20_000.0,
            exit_bid1=10.041,
            exit_ask1=10.051,
        )
        base_events.append(ev_open)
        cand_events.append(ev_open)

        # 盘中 10:15..10:35 新增 5 笔稳赚 ~+14bp 的好交易
        for k in range(5):
            tk = OPEN_AM + (40 + 5 * k) * MINUTE
            cand_events.append(
                SignalEvent(
                    date=d,
                    code=f"30010{k}",
                    side="buy",
                    score=5.0,
                    max_feature_available_at_ns=tk,
                    decision_at_ns=tk,
                    exec_window_start_ns=tk + 3 * SECOND,
                    exec_window_end_ns=tk + MINUTE,
                    exit_decision_at_ns=CLOSE_AM,
                    pre_bid1=9.995,
                    pre_ask1=10.005,
                    next_snap_avail_ns=tk + 3 * SECOND,
                    next_snap_bid1=9.995,
                    next_snap_ask1=10.005,
                    prior_20d_3m_turnover_median_rmb=5_000_000.0,
                    entry_1m_vwap=10.018,
                    entry_1m_volume=20_000.0,
                    exit_1m_vwap=10.028,
                    exit_1m_volume=20_000.0,
                    exit_bid1=10.028,
                    exit_ask1=10.038,
                )
            )

    r_base = evaluate_dual_anchor(base_events, oof_dates=days, book_depth=book, position_mode="stage2_unit")
    r_cand = evaluate_dual_anchor(cand_events, oof_dates=days, book_depth=book, position_mode="stage2_unit")
    comp = compare_dual_anchor_reports(
        r_base,
        r_cand,
        baseline_gating={"require_positive_edge": True, "min_net_edge_bp": 0.0},
        candidate_gating={"require_positive_edge": True, "min_net_edge_bp": 0.0},
    )

    # 单笔均值因边际稀释为负，但日累计总净收益 (causal_next_snap_taker_total_delta) 显著大幅为正！
    assert comp["causal_next_snap_taker_delta"]["mean_delta_bp"] < 0.0
    assert comp["causal_next_snap_taker_total_delta"]["mean_delta_bp"] > 50.0
    # 同时验证快信号下：t0+3s 快单实收尺显著高于踏空 30s 且重复扣点差的 60s neutral_vwap 尺
    assert r_base.causal_next_snap_taker is not None
    assert r_base.causal_next_snap_taker.daily_hac["mean_bp"] > r_base.neutral_vwap.daily_hac["mean_bp"] + 15.0
    assert r_base.neutral_vwap.vwap_vs_pre_mid_slippage_bp == pytest.approx(25.0)

    # 企图拿单笔均值去写扩覆盖波次 TrialLedger 必须抛 DilutionParadoxError
    ledger = TrialLedger(tmp_path / "ledger.json", market="XSHE")
    with pytest.raises(DilutionParadoxError):
        ledger.record_wave(
            wave_id="w_diluted",
            hypothesis_family="fullday_expand",
            neutral_hac=comp["causal_next_snap_taker_delta"],
            scope_expanded=True,
            metric_aggregation="per_trade_mean",
        )


def test_strawman_asymmetric_baseline_and_next_snap_lookahead_blocked():
    with pytest.raises(AsymmetricBaselineError, match="稻草人基线双标"):
        assert_symmetric_arm_gating(
            {"require_positive_edge": False, "quantile": 0.985},
            {"require_positive_edge": True, "quantile": 0.9985},
            varied_dimension="features",
        )

    days = _oof_days(2)
    book = BookDepthTable.from_mapping({"00": {"09:35": 1.0, "11:30": 1.0}})
    t0 = OPEN_AM + 5 * MINUTE
    bad_ev = [
        SignalEvent(
            date=days[0],
            code="000001",
            side="buy",
            score=1.0,
            max_feature_available_at_ns=t0,
            decision_at_ns=t0,
            exec_window_start_ns=t0 + 1,
            exec_window_end_ns=t0 + MINUTE,
            exit_decision_at_ns=CLOSE_AM,
            pre_bid1=9.99,
            pre_ask1=10.01,
            next_snap_avail_ns=t0,  # 等于决策时点，违反严格晚于 decision_at_ns 因果链
            next_snap_bid1=9.99,
            next_snap_ask1=10.01,
            prior_20d_3m_turnover_median_rmb=5_000_000.0,
            exit_bid1=10.05,
            exit_ask1=10.07,
        )
    ]
    with pytest.raises(CausalLeakageError, match="next_snap_avail_ns"):
        evaluate_dual_anchor(bad_ev, oof_dates=days, book_depth=book)


def test_individual_stock_vol_blocks_cross_sectional_constant_and_prices_hazard():
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-06-03", periods=18)]
    codes_day = ["601398", "601288", "601939", "300750", "300059", "300274"]
    rng = np.random.default_rng(7)
    dates, codes, gross_bp = [], [], []
    for d in days:
        for idx_c, c in enumerate(codes_day):
            dates.append(d)
            codes.append(c)
            # 前 3 只低波大盘股 (~10 bp 波动)，后 3 只高弹性股 (~90 bp 波动)
            scale = 10.0 if idx_c < 3 else 90.0
            gross_bp.append(float(rng.normal(0.0, scale)))

    dates_arr = np.asarray(dates)
    slots_arr = np.full(len(dates), "10:05")
    clean = compute_clean_label(
        dates=dates_arr,
        entry_bid1=np.full(len(dates), 9.99),
        entry_ask1=np.full(len(dates), 10.01),
        exit_bid1=10.0 * (1.0 + np.asarray(gross_bp) * 1e-4) - 0.01,
        exit_ask1=10.0 * (1.0 + np.asarray(gross_bp) * 1e-4) + 0.01,
        slot_keys=slots_arr,
    )
    sec_keys = np.asarray([f"{d}_{s}" for d, s in zip(dates_arr, slots_arr)])

    # 错误做法：拿全截面常数 hist20d_slot_vol_bp 还原单票 bp -> 必须立即抛 CrossSectionalVolMisuseError
    with pytest.raises(CrossSectionalVolMisuseError, match="同一截面内所有股票共享完全相同的波动率常数"):
        restore_stock_net_edge_bp(
            np.full(len(dates), 0.3),
            clean.hist20d_slot_vol_bp,
            sec_keys,
        )

    # 正确做法：使用个股事前波动率 + 锁死尾部风险排雷概率 P(lock)
    stock_vol = compute_stock_ex_ante_vol_bp(
        dates=dates_arr,
        codes=codes,
        gross_clean_bp=clean.gross_clean_bp,
        maturity_dates=clean.maturity_dates,
        slot_keys=slots_arr,
    )
    last_day = dates_arr == days[-1]
    # 高弹性股事前波动率显著高于低波股 (> 3 倍)
    assert float(np.mean(stock_vol[last_day][3:])) > 3.0 * float(np.mean(stock_vol[last_day][:3]))

    lock_prob = np.where(np.arange(len(dates)) % 6 == 5, 0.25, 0.005)
    net_edge = restore_stock_net_edge_bp(
        np.full(len(dates), 0.4),
        stock_vol,
        sec_keys,
        half_spread_bp=5.0,
        lock_prob=lock_prob,
        lock_cond_loss_bp=400.0,  # 一旦涨停锁死次日条件损失 400 bp -> 25% 锁死概率扣减 100 bp 排雷！
    )
    assert net_edge[-1] < 0.0  # 高锁死风险票被 Hazard 惩罚精准拦截出局
    assert net_edge[-2] > 0.0  # 低锁死风险高弹性票正常过槛


def test_parallel_orthogonal_factor_factory_and_separate_fdr_ledger(tmp_path: Path):
    days = _oof_days(25)
    n_stocks = 40
    rng = np.random.default_rng(42)

    dates = np.repeat(days, n_stocks)
    n = len(dates)
    slots = np.full(n, "10:05")
    t_dec = np.full(n, OPEN_AM + 35 * MINUTE, dtype=np.int64)

    base_signal = rng.normal(0.0, 1.0, size=n)
    orth_fast_alpha = rng.normal(0.0, 1.0, size=n)
    pure_noise = rng.normal(0.0, 1.0, size=n)
    hazard_driver = rng.normal(0.0, 1.0, size=n)

    # 3m 短期限收益由 base_signal + 真独立正交快因子 orth_fast_alpha 驱动；30m 长期限快因子已衰减为 0
    y_3m = 12.0 * base_signal + 15.0 * orth_fast_alpha + rng.normal(0.0, 20.0, size=n)
    y_30m = 18.0 * base_signal + 0.5 * orth_fast_alpha + rng.normal(0.0, 45.0, size=n)
    lock_flags = (hazard_driver + rng.normal(0.0, 0.7, size=n)) > 1.6

    rep = evaluate_orthogonal_factor_batch(
        dates=dates,
        slot_keys=slots,
        feature_available_at_ns=t_dec - 3 * SECOND,
        decision_at_ns=t_dec,
        candidate_factors={
            "redundant_clone_of_base": 2.0 * base_signal + rng.normal(0.0, 0.05, size=n),
            "parent_order_sweep_3s": orth_fast_alpha + 0.4 * base_signal,
            "pure_random_noise": pure_noise,
            "limit_chase_hazard_score": hazard_driver,
        },
        clean_residual_bp_by_horizon={"3m": y_3m, "30m": y_30m},
        arrival_half_spread_bp=np.full(n, 6.0),
        prior_liquidity_rmb=rng.uniform(1e6, 5e7, size=n),
        base_factors=base_signal,
        f5_lock_flags=lock_flags,
        oof_dates=days,
    )

    # 1. 与老因子共线的克隆因子虽然原始 IC 极高，但正交化后增量归零，被精准剔除！
    clone_doc = rep["factors"]["redundant_clone_of_base"]
    assert abs(clone_doc["by_horizon"]["3m"]["raw_rank_ic_t"]) > 5.0
    assert "redundant_clone_of_base" not in rep["admitted_orthogonal_factors"]

    # 2. 真独立正交快因子被精准录取，且自动识别为 fast_sub5m + 推荐 causal_next_snap_taker 快单尺！
    sweep_doc = rep["factors"]["parent_order_sweep_3s"]
    assert "parent_order_sweep_3s" in rep["admitted_orthogonal_factors"]
    assert sweep_doc["natural_speed_class"] == "fast_sub5m"
    assert sweep_doc["peak_horizon"] == "3m"
    assert sweep_doc["recommended_anchor"] == "causal_next_snap_taker"
    assert sweep_doc["by_horizon"]["3m"]["waist_80pct_orth_ic_t"] > 3.0

    # 3. 锁死风险因子对涨跌停锁死事件具备高 ROC-AUC (>0.80) 与头部浓缩倍数
    haz_doc = rep["factors"]["limit_chase_hazard_score"]
    assert haz_doc["lock_hazard_auc_mean"] > 0.80
    assert haz_doc["lock_top_decile_lift"] > 2.5

    # 4. 独立因子海选台账持久化与跨批次全局 BH-FDR 校验
    f_ledger = FactorScreenLedger(tmp_path / "factor_screen_ledger.json", market="XSHE")
    saved = f_ledger.record_batch("batch_l2_parent_order_v1", rep)
    assert saved["total_factors_screened"] == 4
    assert "parent_order_sweep_3s" in saved["global_fdr_admitted_factors"]
    assert "redundant_clone_of_base" not in saved["global_fdr_admitted_factors"]
    assert "pure_random_noise" not in saved["global_fdr_admitted_factors"]
